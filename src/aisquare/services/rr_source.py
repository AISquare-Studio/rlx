"""What the rail reads, as four calls: the seam between ``rlx rr`` and where its answers live.

The rail (``cli.ui.rr``) shows a person's projects as studios, what waits for them, and the
posts of the studio that is open. It asks a :class:`RailSource` for all of it and for nothing
else. Today the one source is this laptop's store (``services.rr_local``); a service that holds
the studios of a team can answer the same four calls later, and the screen does not change.

Every value here is a plain tuple: a read on a worker thread hands it to the screen's thread as
it is, and nothing the screen holds changes under it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, NamedTuple, Protocol

ME: Literal["me"] = "me"
"""A need for the person at this screen: a question to nobody, or to the owner of the laptop."""

TEAM: Literal["team"] = "team"
"""A need for whoever of the team takes it: a question to all of them."""

Audience = Literal["me", "team"]


class Counts(NamedTuple):
    """How many questions wait in one studio: for me, for the team, and how many of those are
    older (asked more than a day before the waiting list was first opened; counted apart, never
    in ``me`` or ``team``)."""

    me: int
    team: int
    older: int


class Studio(NamedTuple):
    """One studio: on this laptop, one project."""

    id: str
    name: str
    counts: Counts
    last_activity_at: datetime | None
    seq: int
    """The position of its newest line: a studio whose ``seq`` moved past the one last seen has
    news."""
    folder: str = ""
    """Its folder on this laptop: the rail opens on the studio of the folder it starts in."""


class Need(NamedTuple):
    """One question that waits for a person."""

    comment_id: str
    studio_id: str
    post_id: str | None
    """The post it was asked in; ``None`` for a question that names no post."""
    group: Audience
    line: str
    """The question in one line, as it shows in a list."""
    words: str
    """All of it."""
    by: str
    """Who asked: the agent's label, or ``you`` for the person's own line."""
    at: datetime
    ends_with: str
    """What ends the wait: ``answer``."""
    version: int
    older: bool
    seq: int
    to: str | None = None
    """The asker's own name, as ``rlx note --to`` knows it (a seat's label); ``None`` when it
    has none: then the answer goes in its terminal."""
    pane: bool = True
    """Whether the asker has a pane or a terminal at all: ``False`` for a question that no
    session wrote (an agent's mark with no session), which rlx knows no place of: it is
    answered from a shell."""


class Post(NamedTuple):
    """One post: on this laptop, one task of a board with the lines that belong to it."""

    id: str
    title: str
    last_activity_at: datetime
    last: str
    """Its newest line, ``by: words``; empty for a post that has no line yet."""
    comments: int
    seq: int


class Posts(NamedTuple):
    """The posts of one studio, newest first, and the lines that stand in no post."""

    posts: list[Post]
    unplaced: int
    last_unplaced: str
    last_unplaced_at: datetime | None
    ready: bool = True
    """``False`` while the source has not read this studio yet (``posts(wait=False)``)."""


class Changes(NamedTuple):
    """What changed in one studio after a position: what came in since the screen let its list
    in. ``snapshot`` is true when the source could not read from that position and answered
    with all of it."""

    store: str
    seq: int
    snapshot: bool
    lines: int
    """How many lines came in after the position."""
    posts: list[Post]
    needs: list[Need]
    removed: list[str]
    """The questions that no longer wait, by ``comment_id``."""
    unplaced: int


class RailSource(Protocol):
    """The four calls the rail makes. Each may raise ``OSError`` or a store error: the screen
    keeps what it showed, and says since when."""

    def studios(self) -> list[Studio]: ...

    def needs(self) -> list[Need]: ...

    def posts(self, studio_id: str, limit: int = 200, *, wait: bool = True) -> Posts:
        """The posts of ``studio_id``; with ``wait=False`` a studio not read yet answers at once,
        ``ready=False``, and is read soon after."""
        ...

    def changes(self, studio_id: str, since: tuple[str, int] | None) -> Changes: ...
