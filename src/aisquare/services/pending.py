"""What waits for the person on this laptop: one list over every board and every dialog.

``rlx pending`` (``cli.pending``) prints it; a later screen (the rail) reads it with
:func:`list_local_waiting`.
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

import json
import logging
import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from aisquare.core.store import ContextStore, store_session
from aisquare.models import TeamEvent

log = logging.getLogger(__name__)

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
        if self.seq is not None:
            return str(self.seq)
        return str(self.detail.get("number") or self.id)

    def as_json(self) -> dict[str, object]:
        """The item as ``rlx pending --json`` prints it: every field, the text whole."""
        return {
            "id": self.id,
            "number": self.number,
            "seq": self.seq,
            "source": {"type": self.source.type, "key": self.source.key},
            "project": self.project,
            "project_name": self.project_name,
            "group": self.group,
            "audience": self.audience,
            "kind": self.kind,
            "text": self.text,
            "summary": self.summary,
            "asker": self.asker,
            "task_id": self.task_id,
            "created": self.created.isoformat(),
            "ends_with": self.ends_with,
            "replaces": self.replaces,
            "words_version": self.words_version,
            "stopped": self.stopped,
            "local_write_id": self.local_write_id,
            "detail": self.detail,
        }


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
    """The dialogs of the live fleet, through the phone's needs scan (its dialogs only)."""

    def dialogs(now: datetime) -> Sequence[Dialog]:
        from aisquare.services import remote_needs

        found = remote_needs.scan_needs_you(
            remote_needs.live_needs_sources(), now=now, dismissed=()
        )
        return [
            Dialog(
                id=item.id,
                project=item.project_id,
                project_name=item.project_name,
                agent=item.agent or "an agent",
                text=item.excerpt or item.reason,
                since=item.since,
                kind=item.kind,
            )
            for item in found
            if item.kind in DIALOG_KINDS
        ]

    return PendingSources(dialogs=dialogs)


OWNER_ROLES = frozenset({"owner", "you", "user", "human", "person", "me"})
"""What a line may be addressed to (``to_role``) when it is for the person."""

TEAM_ROLES = frozenset({"team", "all", "everyone", "anyone"})
"""What a line may be addressed to when it is for the whole team."""

_THE_OWNER = re.compile(r"\bthe owner\b", re.IGNORECASE)
"""How agents name the person in a note today, with no name kept."""

NO_AGENT = "you"
"""The asker of a line that no session wrote: the person, as the board calls them."""

SUMMARY_LETTERS = 80


def _names(person: str | None) -> list[str]:
    """The kept name, and its parts after commas: "Mira, Mira K." names Mira twice."""
    return [part.strip() for part in (person or "").split(",") if len(part.strip()) >= 2]


def _names_the_person(text: str, names: Collection[str]) -> bool:
    if _THE_OWNER.search(text):
        return True
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE) for name in names)


def _audience(to_role: str | None, names: Collection[str]) -> Audience | None:
    """For whom a question is: the person, the team, or ``None``: an agent's, not theirs."""
    to = (to_role or "").strip().lower()
    if not to or to in OWNER_ROLES or to in {name.lower() for name in names}:
        return "me"
    if to in TEAM_ROLES:
        return "team"
    return None


def _summary(text: str) -> str:
    words = " ".join(text.split())
    if len(words) <= SUMMARY_LETTERS:
        return words
    return words[: SUMMARY_LETTERS - 1].rstrip() + "…"


def _mark(event: TeamEvent) -> tuple[str, str] | None:
    """``(kind, the line it names)`` for a mark of this list, else ``None``."""
    meta = event.meta or {}
    kind, ref = meta.get(MARK), meta.get("reply_to")
    if kind in ("close", "mine") and isinstance(ref, str):
        return str(kind), ref
    return None


def _first_open(store: ContextStore, now: datetime) -> datetime:
    store.set_meta_once(FIRST_OPEN_KEY, now.astimezone(UTC).isoformat())
    stored = store.get_meta(FIRST_OPEN_KEY)
    try:
        return datetime.fromisoformat(stored) if stored else now
    except ValueError:
        return now


class _Names:
    """Who asked, and the project's name, each read once per read."""

    def __init__(self, store: ContextStore) -> None:
        from aisquare.services import project as project_service

        self._store = store
        self.projects = {
            project.id: project_service.display_name(project)
            for project in store.list_projects(all=True, include_forgotten=True)
        }
        self._sessions: dict[str, str] = {}

    def project(self, project_id: str) -> str:
        return self.projects.get(project_id) or project_id

    def asker(self, session_id: str | None) -> str:
        if not session_id:
            return NO_AGENT
        if session_id not in self._sessions:
            session = self._store.get_session(session_id)
            self._sessions[session_id] = (
                (session.label or session.role) if session is not None else session_id[:8]
            )
        return self._sessions[session_id]


def _item(
    event: TeamEvent,
    names: _Names,
    person: Collection[str],
    *,
    first_open: datetime,
    mined: bool,
) -> WaitingItem | None:
    """The waiting item ``event`` is, or ``None``: an agent's line, or one that names nobody."""
    group: Group
    if event.kind in QUESTION_KINDS:
        audience = _audience(event.to_role, person)
        if audience is None:
            return None
        group = "older" if event.created_at < first_open - OLDER_AFTER else "now"
    elif event.kind in NOTE_KINDS:
        to = (event.to_role or "").strip().lower()
        addressed = bool(to) and (to in OWNER_ROLES or to in {n.lower() for n in person})
        if not (addressed or _names_the_person(event.text, person)):
            return None
        audience, group = "me", "now" if mined else "not_sure"
    else:
        return None
    return WaitingItem(
        id=event.id,
        seq=event.seq,
        source=Source("board", event.id),
        project=event.project_id,
        project_name=names.project(event.project_id),
        group=group,
        audience=audience,
        kind=event.kind,
        text=event.text,
        summary=_summary(event.text),
        asker=names.asker(event.session_id),
        task_id=event.task_id,
        created=event.created_at,
    )


def _dialogs(
    store: ContextStore, sources: PendingSources, now: datetime
) -> tuple[list[Dialog], bool]:
    """The open dialogs, or when the read fails the last good ones and ``True`` (stale)."""
    try:
        found = list(sources.dialogs(now))
    except Exception as exc:  # a failed read keeps the last good list; it never empties it
        log.warning("pending: the dialogs could not be read: %s", exc)
        return _kept_dialogs(store), True
    kept = json.dumps(
        [
            {**d.__dict__, "since": d.since.astimezone(UTC).isoformat()}
            for d in sorted(found, key=lambda d: d.id)
        ],
        sort_keys=True,
    )
    if store.get_meta(DIALOGS_KEY) != kept:
        store.set_meta(DIALOGS_KEY, kept)
    return found, False


def _kept_dialogs(store: ContextStore) -> list[Dialog]:
    try:
        rows = json.loads(store.get_meta(DIALOGS_KEY) or "[]")
        return [Dialog(**{**row, "since": datetime.fromisoformat(row["since"])}) for row in rows]
    except (ValueError, TypeError, KeyError):
        return []


def _dialog_items(dialogs: Sequence[Dialog]) -> list[WaitingItem]:
    ordered = sorted(dialogs, key=lambda d: (d.since, d.id))
    return [
        WaitingItem(
            id=dialog.id,
            seq=None,
            source=Source("dialog", dialog.id),
            project=dialog.project,
            project_name=dialog.project_name,
            group="now",
            audience="me",
            kind=dialog.kind,
            text=dialog.text,
            summary=_summary(dialog.text),
            asker=dialog.agent,
            task_id=None,
            created=dialog.since,
            detail={"number": f"d{index}"},
        )
        for index, dialog in enumerate(ordered, start=1)
    ]


def _ordered(items: Sequence[WaitingItem]) -> tuple[WaitingItem, ...]:
    """By group as a person reads them, the newest first in each."""
    rank = {group: index for index, group in enumerate(GROUPS)}
    return tuple(sorted(items, key=lambda i: (rank[i.group], -i.created.timestamp(), i.number)))


def list_local_waiting(
    person: str | None = None,
    *,
    sources: PendingSources | None = None,
    now: datetime | None = None,
    since: int | None = None,
) -> PendingRead:
    """Everything that waits for the person on this laptop (``since=None``), or what came,
    changed or ended after the line ``since``: the new items, the notes that moved to
    ``now``, and in :attr:`PendingRead.ended` the ids that no longer wait. The dialogs come
    whole on every read; they have no line. ``person`` names the person for this read; the
    kept name (:data:`PERSON_KEY`) otherwise."""
    now = now or datetime.now(UTC)
    sources = sources or live_sources()
    with store_session() as store:
        first_open = _first_open(store, now)
        kept = store.get_meta(PERSON_KEY)
        name = person if person is not None else (kept or None)
        names_of_person = _names(name)
        lines = store.lines_after(since or 0, LINE_KINDS)
        closed: set[str] = set()
        mined: set[str] = set()
        for line in lines:
            mark = _mark(line)
            if mark is not None:
                (closed if mark[0] == "close" else mined).add(mark[1])
        candidates = [line for line in lines if _mark(line) is None]
        if since:
            have = {line.id for line in candidates}
            for ref in sorted(mined - closed - have):
                event = store.get_event(ref)
                if event is not None:
                    candidates.append(event)
        names = _Names(store)
        items: list[WaitingItem] = []
        for line in candidates:
            if line.id in closed:
                continue
            item = _item(
                line, names, names_of_person, first_open=first_open, mined=line.id in mined
            )
            if item is not None:
                items.append(item)
        dialogs, stale = _dialogs(store, sources, now)
        items.extend(_dialog_items(dialogs))
        ended = tuple(sorted(closed)) if since else ()
        seq = max((line.seq for line in lines), default=since or 0)
    return PendingRead(
        items=_ordered(items),
        ended=ended,
        seq=seq,
        first_open=first_open,
        person=name,
        stale=("dialogs",) if stale else (),
    )


class NotWaiting(LookupError):
    """The number names nothing that waits, or a line that is closed already: a sentence."""


def find(
    ref: str, *, sources: PendingSources | None = None, now: datetime | None = None
) -> WaitingItem:
    """The waiting item ``ref`` names: its number (``seq``), its ``evt_…`` id (or the start of
    it), or ``d1`` for a dialog. :class:`NotWaiting` with a sentence otherwise."""
    wanted = ref.strip().lstrip("#")
    read = list_local_waiting(sources=sources, now=now)
    exact = [item for item in read.items if wanted in (item.number, item.id)]
    if exact:
        return exact[0]
    started = [
        item for item in read.items if wanted.startswith("evt_") and item.id.startswith(wanted)
    ]
    if len(started) == 1:
        return started[0]
    if len(started) > 1:
        raise NotWaiting(f"{ref} names {len(started)} lines: give more of the id")
    raise NotWaiting(_why_not_waiting(wanted, ref))


def _why_not_waiting(wanted: str, ref: str) -> str:
    with store_session() as store:
        event = None
        if wanted.isdigit():
            event = store.get_event_by_seq(int(wanted))
        elif wanted.startswith("evt_"):
            event = store.get_event(wanted)
    if event is None:
        return f"nothing waits for you as {ref}: see the numbers in rlx pending"
    return f"{ref} does not wait for you (it is closed, or it is not a question for you)"


def _write_mark(item: WaitingItem, kind: str, text: str, why: str = "") -> None:
    from aisquare.services import team

    meta: dict[str, object] = {"reply_to": item.id, MARK: kind}
    if why:
        meta["why"] = why
    with store_session() as store:
        team._emit(store, item.project, "note", text, actor="user", meta=meta)


def close(ref: str, reason: str = "", *, now: datetime | None = None) -> WaitingItem:
    """End the waiting line ``ref`` by hand: one mark on its own board, which names it and
    keeps ``reason``. The line stays; nothing is deleted. A dialog is not closed here: it
    ends when it is answered in its agent's terminal."""
    item = find(ref, now=now)
    if item.source.type == "dialog":
        raise NotWaiting(
            f"{item.number} is a dialog in {item.asker}'s terminal: answer it there (rlx ui)"
        )
    text = f"rlx pending: #{item.seq} no longer waits, closed by hand."
    if reason:
        text = f"{text} Why: {reason}"
    _write_mark(item, "close", text, reason)
    return replace(item, stopped={"why": reason, "at": (now or datetime.now(UTC)).isoformat()})


def mine(ref: str, *, now: datetime | None = None) -> WaitingItem:
    """Say that the note ``ref`` waits for the person: one mark on its board; it moves to
    ``now``."""
    item = find(ref, now=now)
    if item.group != "not_sure":
        raise NotWaiting(f"{item.number} waits for you already")
    _write_mark(item, "mine", f"rlx pending: #{item.seq} waits for the person on this laptop.")
    return replace(item, group="now")


def get_person() -> str | None:
    """The kept name; ``""`` when the person skipped the question, ``None`` when never asked."""
    with store_session() as store:
        return store.get_meta(PERSON_KEY)


def set_person(name: str) -> str:
    """Keep the person's name (``""``: they skipped the question, which is then not asked
    again). Returns what is kept."""
    kept = " ".join(name.split())
    with store_session() as store:
        store.set_meta(PERSON_KEY, kept)
    return kept
