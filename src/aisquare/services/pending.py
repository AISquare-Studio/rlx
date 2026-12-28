"""What waits for the person on this laptop: one list over every board and every dialog.

``rlx pending`` (``cli.pending``) prints it; the rail reads it with :func:`list_local_waiting`.
It needs no sign-in, no service, no daemon, no model and no network: it reads the local store
and, for the dialogs that agents hold open in their terminals, the same scan the phone's
needs feed makes (``remote_needs.scan_needs_you``), of which it takes the dialogs only.

The rules, each one a test (``tests/test_pending_local.py``):

- **A line's id is its own** (``TeamEvent.id``), never its board and seq: two laptops that
  share a folder keep both lines. Its number on screen is its ``seq``, unique over every
  board, so a line that arrives later cannot make ``close 4`` close another question.
- **A question that names nobody is the person's**, on a laptop with no team. One to
  ``owner``, ``you`` or the person's kept name is the person's too; one to ``team`` is the
  team's; one to any other role is an agent's, and is not in the list.
- **A note, result or decision that names the person** ("the owner", or the kept name) is not
  a question, and it is not lost: it stands in the group ``not_sure`` until the person says
  ``mine`` (then it waits in ``now``) or ``close``.
- **Nothing ends by age.** A question asked more than :data:`OLDER_AFTER` before the first
  look (:data:`FIRST_OPEN_KEY`) stands in ``older``; it waits there until it is closed.
- **Only an explicit link ends a line**: a mark (``close`` or ``mine``) is one more note on the
  line's own board whose ``meta`` names the line (``reply_to``). Nothing is deleted.
- **A failed read keeps the last good dialogs** and says so (``stale``).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

Group = Literal["now", "not_sure", "older"]
"""Where a waiting item stands: it waits ``now``; a note names the person and may wait for
them (``not_sure``); a question was asked a day or more before the first look (``older``)."""

GROUPS: tuple[Group, ...] = ("now", "not_sure", "older")
"""The groups in the order a person reads them."""

Audience = Literal["me", "team", "other"]
"""For whom: the person on this laptop, the whole team, or another person by name (who is
never in this person's list; the value is there for the rail)."""

OLDER_AFTER = timedelta(hours=24)
"""A question asked more than this before the first look stands in ``older``."""

FIRST_OPEN_KEY = "pending.first_open"
"""``team_meta``: when this laptop first looked at its list, stored once."""

PERSON_KEY = "pending.person"
"""``team_meta``: the name the person gave to "Who are you on this laptop?"; ``""`` when they
skipped the question, so it is asked once."""

DIALOGS_KEY = "pending.dialogs"
"""``team_meta``: the last dialogs read well, kept for a read that fails."""

MARK = "pending"
"""The ``meta`` key of a mark line: ``close`` or ``mine``."""

QUESTION_KINDS = ("question",)
NOTE_KINDS = ("note", "result", "decision")
LINE_KINDS = (*QUESTION_KINDS, *NOTE_KINDS)
"""The board kinds the list reads."""

DIALOG_KINDS = ("permission", "question", "plan")
"""The kinds of the needs scan that are a dialog in an agent's terminal."""


@dataclass(frozen=True)
class Source:
    """Where an item comes from: a board line (``key`` = its ``evt_…`` id) or a dialog."""

    type: Literal["board", "dialog"]
    key: str


@dataclass(frozen=True)
class WaitingItem:
    """One thing that waits for the person."""

    id: str
    seq: int | None
    source: Source
    project: str
    project_name: str
    group: Group
    audience: Audience
    kind: str
    text: str
    summary: str
    asker: str
    task_id: str | None
    created: datetime
    ends_with: str = "answer"
    replaces: str | None = None
    words_version: int = 1
    stopped: dict[str, str] | None = None
    local_write_id: str | None = None
    detail: dict[str, object] = field(default_factory=dict)

    @property
    def number(self) -> str:
        """What a person types to name it: the line's ``seq``, or ``d1`` for a dialog."""
        return str(self.seq) if self.seq is not None else self.id

    def as_json(self) -> dict[str, object]:
        """The item as ``rlx pending --json`` prints it: every field, the text whole."""
        raise NotImplementedError


@dataclass(frozen=True)
class PendingRead:
    """One read: what waits, what no longer waits since ``since``, and where it read up to."""

    items: tuple[WaitingItem, ...]
    ended: tuple[str, ...]
    seq: int
    first_open: datetime
    person: str | None
    stale: tuple[str, ...] = ()

    def counts(self) -> dict[Group, int]:
        """How many items stand in each group, counted from :attr:`items`."""
        return {group: sum(1 for item in self.items if item.group == group) for group in GROUPS}


@dataclass(frozen=True)
class Dialog:
    """A dialog an agent holds open in its terminal, as the needs scan saw it."""

    id: str
    project: str
    project_name: str
    agent: str
    text: str
    since: datetime
    kind: str


@dataclass(frozen=True)
class PendingSources:
    """What the list reads besides the store: the dialogs. A test's fake, or the live scan."""

    dialogs: Callable[[datetime], Sequence[Dialog]]


def live_sources() -> PendingSources:
    """The dialogs of the live fleet, through the phone's needs scan."""
    raise NotImplementedError


def list_local_waiting(
    person: str | None = None,
    *,
    sources: PendingSources | None = None,
    now: datetime | None = None,
    since: int | None = None,
) -> PendingRead:
    """Everything that waits for the person on this laptop (``since=None``), or what came,
    changed or ended after the line ``since``."""
    raise NotImplementedError


class NotWaiting(LookupError):
    """The number names nothing that waits, or a line that is closed already: a sentence."""


def find(
    ref: str, *, sources: PendingSources | None = None, now: datetime | None = None
) -> WaitingItem:
    """The waiting item ``ref`` names: its number (``seq``), its ``evt_…`` id, or ``d1``."""
    raise NotImplementedError


def close(ref: str, reason: str = "", *, now: datetime | None = None) -> WaitingItem:
    """End the waiting line ``ref`` by hand: one mark on its own board; nothing is deleted."""
    raise NotImplementedError


def mine(ref: str, *, now: datetime | None = None) -> WaitingItem:
    """Say that the note ``ref`` waits for the person: it moves to ``now``."""
    raise NotImplementedError


def get_person() -> str | None:
    """The kept name; ``""`` when the person skipped the question, ``None`` when never asked."""
    raise NotImplementedError


def set_person(name: str) -> str:
    """Keep the person's name (``""``: they skipped the question, which is then not asked
    again)."""
    raise NotImplementedError
