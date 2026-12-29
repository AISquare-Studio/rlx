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
- **A note, result or decision to nobody or to the person that names them** ("the owner", or
  the kept name, but not inside a path, a handle or a mail address) is not a question, and it
  is not lost: it stands in the group ``not_sure`` until the person says ``mine`` (then it
  waits in ``now``) or ``close``. A note to a seat or to the manager is talk between agents.
  Notes from before :data:`OLDER_AFTER` ahead of the first look are only counted
  (:attr:`PendingRead.earlier`); those that ask something stand first in the group.
- **Nothing ends by age.** A question asked more than :data:`OLDER_AFTER` before the first
  look (:data:`FIRST_OPEN_KEY`) stands in ``older``; it waits there until it is closed.
- **A look writes nothing**, except a person's first look in a terminal, outside an agent's
  session (``first_look=True``): only that one stores when it was. Until then everything
  counts from now. The rail, ``--json`` and an agent never store it.
- **Only an explicit link ends a line**: a mark (``close`` or ``mine``) is one more note on the
  line's own board whose ``meta`` names the line (``reply_to``); or a newer line of the same
  writer that replaces it (its ``meta.replaces`` names the line). Nothing is deleted.
- **A failed read keeps the last good dialogs** (in this process's memory, never in the
  store) and says so (``stale``).
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from aisquare.core import program as prog
from aisquare.core.store import AmbiguousIdError, ContextStore, store_session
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

CLOSED_KEY = "pending.closed:"
"""``team_meta``: one key per closed line, written in the close's own transaction, so that two
closes of one line at the same moment write one mark."""

MINE_KEY = "pending.mine:"
"""``team_meta``: one key per note the person took (``mine``), written with its mark."""

REPLACES = "replaces"
"""The ``meta`` key of a line that replaces an older one: the older one waits no more."""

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
    earlier: int = 0
    """How many notes name the person from before :attr:`older_before`: counted, not listed."""
    first_look_kept: bool = False
    """Whether a person's first look is stored; ``False``: everything counts from now."""

    @property
    def older_before(self) -> datetime:
        """A question asked before this stands in ``older``."""
        return self.first_open - OLDER_AFTER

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
    """What the list reads besides the store: the dialogs. The caller hands them in: the
    command (``cli.pending``) the live scan of the panes, a test its fake. With none, a read
    reads no pane (the rail, and any other caller)."""

    dialogs: Callable[[datetime], Sequence[Dialog]]


OWNER_ROLES = frozenset({"owner", "you", "user", "human", "person", "me"})
"""What a line may be addressed to (``to_role``) when it is for the person."""

TEAM_ROLES = frozenset({"team", "all", "everyone", "anyone"})
"""What a line may be addressed to when it is for the whole team."""

_THE_OWNER = re.compile(r"\bthe (owner|user)\b", re.IGNORECASE)
"""How agents name the person in a note today, with no name kept: "the owner", "the user"."""

SURE_WORDS = ("the owner", "the user")
"""The words that name the person on any laptop, beside the kept name."""

NO_AGENT = "you"
"""The asker of a line that no session wrote: the person, as the board calls them."""

SUMMARY_LETTERS = 80


def _names(person: str | None) -> list[str]:
    """The kept name, and its parts after commas: "Mira, Mira K." names Mira twice."""
    return [part.strip() for part in (person or "").split(",") if len(part.strip()) >= 2]


def _as_a_word(name: str) -> re.Pattern[str]:
    """``name`` as a word of a sentence: any case, not inside a longer word, a path, a folder,
    a handle or a mail address (``docs/mira/``, ``@mira``, ``mira.k@…``, ``mira-laptop``):
    a login is often a first name."""
    return re.compile(rf"(?<![\w/\\@.\-]){re.escape(name)}(?![\w/\\@\-]|\.\w)", re.IGNORECASE)


def names_a_person(
    text: str, person: str | None = None, people: Collection[str] = ()
) -> str | None:
    """Whom ``text`` names: ``"the owner"`` or ``"the user"``; the person's kept name
    ``person`` (each part after a comma: "Mira, Mira K."); or one of the known ``people``.
    ``None``: nobody.

    The one rule for every part of rlx that asks "does this name a person?" (the list, the
    rail, the writer's "must this person act?"). A name counts as a word of the sentence,
    in any case: "Mira" never matches "Miranda", and "MIRA" and "Mira's" match. A name
    inside a path, a folder, a handle or a mail address is no name. Only names that are
    given count, so "Plan B is ready" names nobody however its words look."""
    said = _THE_OWNER.search(text)
    if said:
        return said.group(0).lower()
    for name in (*_names(person), *(p.strip() for p in people if len(p.strip()) >= 2)):
        if _as_a_word(name).search(text):
            return name
    return None


def _names_the_person(text: str, names: Collection[str]) -> bool:
    return names_a_person(text, ", ".join(names)) is not None


_ASKS = re.compile(
    r"\?|\b(must|should|decides?|waits? for|ask|asks|yes or no|needs? your|your call|"
    r"please)\b",
    re.IGNORECASE,
)
"""A word of asking: a note with one stands first in its group. It sorts; it never hides."""


def asks(item: WaitingItem) -> bool:
    """Whether the item's text asks something (:data:`_ASKS`)."""
    return bool(_ASKS.search(item.text))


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


def _replaced(event: TeamEvent) -> str | None:
    """The id of the line ``event`` says it replaces (its ``meta.replaces``), if any."""
    ref = (event.meta or {}).get(REPLACES)
    return ref if isinstance(ref, str) and ref else None


def _replaces(newer: TeamEvent, older: TeamEvent) -> bool:
    """Whether ``newer`` replaces ``older``: it names it, and it has the same writer (the same
    session; a line with no session, only one with no session and the same kind of writer: an
    agent's line with no session never replaces the person's). Another agent's copied id ends
    nothing."""
    if _replaced(newer) != older.id or newer.session_id != older.session_id:
        return False
    return newer.session_id is not None or (newer.actor == "agent") == (older.actor == "agent")


def newest_replacement(store: ContextStore, event: TeamEvent) -> TeamEvent | None:
    """What waits in ``event``'s place: the newest line that replaces it by :func:`_replaces`,
    to the end of a chain of replaces. ``None`` when nothing replaces it."""
    newest = None
    current = event
    while True:
        newer = store.lines_after(current.seq, LINE_KINDS, meta_like=f'%"{REPLACES}"%')
        found = [line for line in newer if _replaces(line, current)]
        if not found:
            return newest
        current = newest = max(found, key=lambda line: line.seq)


def ends_its_question(newer: TeamEvent, older: TeamEvent) -> bool:
    """Whether an allowed answer ends its question: status ok, and its writer may answer it."""
    meta = newer.meta or {}
    if newer.kind != "answer" or meta.get("reply_to") != older.id or meta.get("status") != "ok":
        return False
    if newer.session_id is None and newer.actor != "agent":
        return True
    older_meta = older.meta or {}
    return older_meta.get("agent_may") is True and older_meta.get("only_you") is not True


def _first_open(store: ContextStore, now: datetime, *, first_look: bool) -> tuple[datetime, bool]:
    """When the person first looked, and whether it is stored. Only ``first_look`` (a person's
    look in a terminal) stores it, once; without it, everything counts from ``now``."""
    if first_look:
        store.set_meta_once(FIRST_OPEN_KEY, now.astimezone(UTC).isoformat())
    stored = store.get_meta(FIRST_OPEN_KEY)
    try:
        return (datetime.fromisoformat(stored), True) if stored else (now, False)
    except ValueError:
        return now, False


def in_a_terminal() -> bool:
    """Whether this process reads from a terminal and writes to one (stdin and stdout): output
    sent to a file or a pipe is no terminal."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def in_agent_session() -> bool:
    """Whether an agent runs this process (its pane is a terminal too): rlx's own sign of it,
    ``prompt_origin.origin_sender``: the fleet's variable, each agent's mark in the processes
    it starts (Claude Code's ``CLAUDECODE``, Codex's ``CODEX_THREAD_ID``), rlx's launch marks."""
    from aisquare.core import prompt_origin

    return prompt_origin.origin_sender() != prompt_origin.HUMAN


def a_person_runs_this() -> bool:
    """Whether a person runs this command: a terminal both ways, and no agent's mark. The one
    rule for every act that only a person may do: ``rlx pending close``, ``mine`` and
    ``iam``, and an answer that only a person may give. Who WROTE a line is
    :func:`a_persons_line`'s, which asks less."""
    return in_a_terminal() and not in_agent_session()


def reads_a_terminal() -> bool:
    """Whether this command reads its input from a terminal (stdin): the one seam for the
    input side of who wrote a line (:func:`a_persons_line`). The strict test of an act reads
    the terminal on its own (:func:`in_a_terminal`)."""
    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):  # a closed or detached stdin
        return False


def a_persons_line() -> bool:
    """Whether a line that this command writes is the person's (the owner's pick): its command
    reads from a terminal and carries no agent's mark, whatever happens to its output. The
    kind of writer of a line only; the acts keep :func:`a_person_runs_this`."""
    return reads_a_terminal() and not in_agent_session()


KEPT_AS_AN_AGENTS = (
    "kept as an agent's line: the input of this command came from a pipe, a file or a "
    "script, not from a terminal. To keep a line as yours, run the command with nothing sent "
    "into it."
)
"""What the person reads on the error stream when a write is kept as an agent's line only
because its command read from no terminal (:func:`no_terminal_made_it_an_agents`)."""


def no_terminal_made_it_an_agents() -> bool:
    """Whether a line that this command writes is an agent's only because of its input side:
    no terminal there, and no agent's mark (a mark is the agent's own, and says nothing)."""
    return not reads_a_terminal() and not in_agent_session()


NO_NAME = "an agent"
"""Who asked, when the seat has no name: never the role word, which names many seats."""


def asker_name(store: ContextStore, session_id: str | None) -> str | None:
    """The name ``rlx note --to`` reaches this session's seat by: its fleet row's label, else
    the session's own label. ``None``: no session, or a seat with no name (then the way to
    answer is its terminal). The one rule for the list and the rail."""
    if not session_id:
        return None
    label = store.fleet_labels_for_sessions((session_id,)).get(session_id)
    if label:
        return label
    session = store.get_session(session_id)
    return session.label if session is not None and session.label else None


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
        self._seats: dict[str, str] = {}

    def project(self, project_id: str) -> str:
        return self.projects.get(project_id) or project_id

    def know(self, session_ids: Collection[str]) -> None:
        """Read the seats' names of these sessions at once: what ``rlx note --to`` knows them
        by (their fleet row's label, as the board names them)."""
        wanted = {sid for sid in session_ids if sid and sid not in self._seats}
        if wanted:
            self._seats.update(self._store.fleet_labels_for_sessions(wanted))

    def asker(self, session_id: str | None, actor: str | None = None) -> str:
        """Who asked, by the name ``rlx note --to`` takes: the seat's label; else the session's
        own label or role; for a line no session wrote, :data:`NO_NAME` when an agent wrote it
        (its ``actor``), else :data:`NO_AGENT`, the person."""
        if not session_id:
            return NO_NAME if actor == "agent" else NO_AGENT
        if session_id not in self._sessions:
            self.know((session_id,))
            name = self._seats.get(session_id) or asker_name(self._store, session_id)
            self._sessions[session_id] = name or NO_NAME
        return self._sessions[session_id]


def _item(
    event: TeamEvent,
    names: _Names,
    person: Collection[str],
    *,
    first_open: datetime,
    mined: bool,
) -> WaitingItem | None:
    """The waiting item ``event`` is, or ``None``: an agent's line, or one that names nobody.
    A note from before the line of ``older`` comes back with the group ``older``: the caller
    counts it (:attr:`PendingRead.earlier`) and does not list it."""
    group: Group
    if event.kind in QUESTION_KINDS:
        audience = _audience(event.to_role, person)
        if audience is None:
            return None
        group = "older" if event.created_at < first_open - OLDER_AFTER else "now"
    elif event.kind in NOTE_KINDS:
        if _audience(event.to_role, person) != "me":
            return None  # a note to a seat, the manager or the team: talk between agents
        if not (event.to_role or _names_the_person(event.text, person)):
            return None
        audience = "me"
        if mined:
            group = "now"
        elif event.created_at < first_open - OLDER_AFTER:
            group = "older"
        else:
            group = "not_sure"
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
        asker=names.asker(event.session_id, event.actor),
        task_id=event.task_id,
        created=event.created_at,
        replaces=_replaced(event),
        words_version=_words_version(event),
    )


def _words_version(event: TeamEvent) -> int:
    """The version of the question's words that an answer names (``rr answer --to-version``)."""
    version = (event.meta or {}).get("version", 1)
    return version if isinstance(version, int) and not isinstance(version, bool) else 1


_LAST_DIALOGS: dict[int, list[Dialog]] = {}
"""The last dialogs each source read well, in this process: the rail keeps them across its
reads; a short command has none and says that it could not read them."""


DIALOG_WAIT = 1.0
"""How long a look waits for the dialogs, in seconds, beside its read of the boards. A scan
that takes longer (many live agents) leaves the last good dialogs, marked as stale; ``rlx ui``
shows them live."""


class _DialogRead:
    """The dialogs, read in a thread of their own while the boards are read."""

    def __init__(self, sources: PendingSources, now: datetime) -> None:
        self._key = id(sources.dialogs)
        self._found: list[Dialog] | None = None
        self._thread = threading.Thread(
            target=self._read_the_dialogs, args=(sources, now), name="pending-dialogs", daemon=True
        )
        self._thread.start()

    def _read_the_dialogs(self, sources: PendingSources, now: datetime) -> None:
        try:
            found = list(sources.dialogs(now))
        except Exception as exc:  # a failed read keeps the last good list; it never empties it
            log.warning("pending: the dialogs could not be read: %s", exc)
            return
        _LAST_DIALOGS[self._key] = found
        self._found = found

    def result(self, wait: float) -> tuple[list[Dialog], bool]:
        """The dialogs, and whether they are stale (the last good ones, or none)."""
        self._thread.join(wait)
        if self._found is not None:
            return self._found, False
        return list(_LAST_DIALOGS.get(self._key, [])), True


def dialog_number(dialog_id: str) -> str:
    """A dialog's number: ``d`` and four letters of its id's hash. It stays while the dialog
    stays, so ``close d3f2a`` can never hit another dialog after the first one ends."""
    return "d" + hashlib.sha1(dialog_id.encode()).hexdigest()[:4]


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
            detail={"number": dialog_number(dialog.id)},
        )
        for dialog in ordered
    ]


def _ordered(items: Sequence[WaitingItem]) -> tuple[WaitingItem, ...]:
    """By group as a person reads them; in the notes, those that ask first; then newest."""
    rank = {group: index for index, group in enumerate(GROUPS)}
    return tuple(
        sorted(
            items,
            key=lambda i: (
                rank[i.group],
                i.group == "not_sure" and not asks(i),
                -i.created.timestamp(),
                i.number,
            ),
        )
    )


def _candidate_lines(
    store: ContextStore, since: int, upto: int, names: Collection[str], *, notes: bool
) -> list[TeamEvent]:
    """The lines after ``since`` that can wait for the person, cut in the store's query so that
    a store of 40,000 lines between agents is not read whole: the questions to nobody, the
    person or the team; with ``notes``, the notes to nobody or the person that hold a sure
    word or a kept name, and the notes addressed to the person; always the marks of this
    list. :func:`_item` still decides each one."""
    to_me = (*OWNER_ROLES, *names)
    reads = [
        store.lines_after(since, QUESTION_KINDS, upto=upto, to_roles=(*to_me, *TEAM_ROLES)),
        store.lines_after(since, ("note",), upto=upto, meta_like=f'%"{MARK}"%'),
        store.lines_after(since, LINE_KINDS, upto=upto, meta_like=f'%"{REPLACES}"%'),
        store.lines_after(since, ("answer",), upto=upto, meta_like='%"reply_to"%'),
    ]
    if notes:
        reads.append(
            store.lines_after(
                since, NOTE_KINDS, upto=upto, to_roles=to_me, contains=(*SURE_WORDS, *names)
            )
        )
        reads.append(store.lines_after(since, NOTE_KINDS, upto=upto, to_roles=to_me, nobody=False))
    found = {line.seq: line for read in reads for line in read}
    return [found[seq] for seq in sorted(found)]


def list_local_waiting(
    person: str | None = None,
    *,
    sources: PendingSources | None = None,
    now: datetime | None = None,
    since: int | None = None,
    first_look: bool = False,
    notes: bool = False,
    with_earlier: bool = False,
) -> PendingRead:
    """Everything that waits for the person on this laptop (``since=None``), or what came,
    changed or ended after the line ``since``: the new items, the notes that moved to
    ``now``, and in :attr:`PendingRead.ended` the ids that no longer wait. The dialogs come
    whole on every read; they have no line. ``person`` names the person for this read; the
    kept name (:data:`PERSON_KEY`) otherwise. A read writes nothing, except with
    ``first_look`` (a person's look in a terminal, ``cli.pending``): that one stores when the
    first look was, once.

    The notes that name the person are read only with ``notes`` (``rlx pending --notes``): on
    a real laptop almost none of them waits for the person, so the default look reads none
    and counts none. A note the person took (``mine``) waits in ``now`` in any case.
    ``with_earlier`` (implies ``notes``) lists the notes from before the line of ``older`` in
    ``not_sure`` instead of counting them."""
    notes = notes or with_earlier
    now = now or datetime.now(UTC)
    dialog_read = _DialogRead(sources, now) if sources is not None else None
    with store_session() as store:
        first_open, kept_look = _first_open(store, now, first_look=first_look)
        kept = store.get_meta(PERSON_KEY)
        name = person if person is not None else (kept or None)
        names_of_person = _names(name)
        newest = store.newest_event_seq()
        lines = _candidate_lines(store, since or 0, newest, names_of_person, notes=notes)
        closed: set[str] = set()
        mined: set[str] = set()
        for line in lines:
            mark = _mark(line)
            if mark is not None:
                (closed if mark[0] == "close" else mined).add(mark[1])
        by_id = {line.id: line for line in lines}
        replaced: set[str] = set()
        for line in lines:
            ref = _replaced(line)
            older = None if ref is None else by_id.get(ref) or store.get_event(ref)
            if older is not None and _replaces(line, older):
                replaced.add(older.id)
        closed |= replaced  # its writer replaced it: it waits no more
        answered: set[str] = set()
        for line in lines:
            if line.kind != "answer":
                continue
            answer_ref = (line.meta or {}).get("reply_to")
            older = by_id.get(answer_ref) if isinstance(answer_ref, str) else None
            if older is None and isinstance(answer_ref, str):
                older = store.get_event(answer_ref)
            if older is not None and ends_its_question(line, older):
                answered.add(older.id)
        closed |= answered
        candidates = [line for line in lines if _mark(line) is None]
        have = {line.id for line in candidates}
        for ref in sorted(mined - closed - have):  # a note taken: in now, read or not
            event = store.get_event(ref)
            if event is not None:
                candidates.append(event)
        names = _Names(store)
        names.know({line.session_id for line in candidates if line.session_id})
        items: list[WaitingItem] = []
        earlier = 0
        for line in candidates:
            if line.id in closed:
                continue
            item = _item(
                line, names, names_of_person, first_open=first_open, mined=line.id in mined
            )
            if item is None:
                continue
            if item.kind in NOTE_KINDS and item.group == "older":
                earlier += 1
                if with_earlier:
                    items.append(replace(item, group="not_sure"))
            else:
                items.append(item)
    dialogs, stale = dialog_read.result(DIALOG_WAIT) if dialog_read is not None else ([], False)
    items.extend(_dialog_items(dialogs))
    ended = tuple(sorted(closed)) if since else ()
    seq = max(newest, since or 0)
    return PendingRead(
        items=_ordered(items),
        ended=ended,
        seq=seq,
        first_open=first_open,
        person=name,
        stale=("dialogs",) if stale else (),
        earlier=earlier,
        first_look_kept=kept_look,
    )


def _see_the_numbers() -> str:
    """The way to the numbers, for a shell; in the app, nothing (``prog.shell_advice``)."""
    return prog.shell_advice(f": see the numbers in {prog.word()} pending")


def _see_the_newer(newest: TeamEvent) -> str:
    """The way to the line that waits in a replaced one's place, for a shell; in the app,
    nothing (``prog.shell_advice``)."""
    return prog.shell_advice(f": {prog.word()} pending show {newest.seq}")


def _in_the_app() -> str:
    """Where a dialog is answered, for a shell; in the app, nothing: it is on the screen."""
    return prog.shell_advice(f" ({prog.word()} ui)")


class NotWaiting(LookupError):
    """The number names nothing that waits, or a line that is closed already: a sentence."""


def find_waiting(
    ref: str, *, sources: PendingSources | None = None, now: datetime | None = None
) -> WaitingItem:
    """The waiting item ``ref`` names: its number (``seq``), its ``evt_…`` id (or the start of
    it), or ``d…`` for a dialog. :class:`NotWaiting` with a sentence otherwise. A line's
    number reads that one line, never the list or the panes: a close is quick on any store."""
    wanted = ref.strip().lstrip("#")
    now = now or datetime.now(UTC)
    if wanted.startswith("d") and not wanted.startswith("evt_"):
        read = list_local_waiting(sources=sources, now=now)
        for item in read.items:
            if item.number == wanted:
                return item
        raise NotWaiting(f"no dialog waits as {ref}" + _see_the_numbers())
    with store_session() as store:
        try:
            event = (
                store.get_event_by_seq(int(wanted))
                if wanted.isdigit()
                else store.find_event_by_id(wanted)
                if wanted.startswith("evt_")
                else None
            )
        except AmbiguousIdError:
            raise NotWaiting(f"{ref} names more than one line: give more of the id") from None
        if event is None or _mark(event) is not None:
            raise NotWaiting(f"nothing waits for you as {ref}" + _see_the_numbers())
        if store.get_meta(CLOSED_KEY + event.id) is not None:
            raise NotWaiting(f"{wanted} is closed already")
        newest = newest_replacement(store, event)
        if newest is not None:
            raise NotWaiting(
                f"{wanted} waits no more: a newer question replaces it" + _see_the_newer(newest)
            )
        answers = store.lines_after(event.seq, ("answer",), meta_like='%"reply_to"%')
        if any(ends_its_question(line, event) for line in answers):
            raise NotWaiting(f"{wanted} is answered already")
        first_open, _ = _first_open(store, now, first_look=False)
        person = _names(store.get_meta(PERSON_KEY) or None)
        mined = store.get_meta(MINE_KEY + event.id) is not None
        line = _item(event, _Names(store), person, first_open=first_open, mined=mined)
    if line is None:
        raise NotWaiting(f"{ref} does not wait for you (it is not a question for you)")
    if line.kind in NOTE_KINDS and line.group == "older":
        return replace(line, group="not_sure")  # an earlier note, as --earlier lists it
    return line


def _write_mark(item: WaitingItem, kind: str, text: str, why: str = "") -> bool:
    """One mark on the line's own board, addressed to the agent that asked, so that it hears
    it; ids and the person's reason only, never the line's words. ``False``: the line was
    closed already (a second close, also at the same moment, writes nothing)."""
    from aisquare.services import team

    meta: dict[str, object] = {"reply_to": item.id, MARK: kind}
    if why:
        meta["why"] = why
    with store_session() as store, store.transaction():
        if store.get_meta(CLOSED_KEY + item.id) is not None:
            return False
        if kind == "close" and not store.set_meta_once(CLOSED_KEY + item.id, why or "-"):
            return False
        if kind == "mine" and not store.set_meta_once(MINE_KEY + item.id, "-"):
            return False
        event = store.get_event(item.id)
        to = asker_name(store, event.session_id) if event else None
        team._emit(store, item.project, "note", text, to_role=to, actor="user", meta=meta)
    return True


def close_waiting(
    ref: str,
    reason: str = "",
    *,
    now: datetime | None = None,
    sources: PendingSources | None = None,
) -> WaitingItem:
    """End the waiting line ``ref`` by hand: one mark on its own board, which names it and
    keeps ``reason``. The line stays; nothing is deleted. A dialog is not closed here: it
    ends when it is answered in its agent's terminal."""
    return _close(find_waiting(ref, now=now, sources=sources), ref, reason, now=now)


def _close(item: WaitingItem, ref: str, reason: str, *, now: datetime | None) -> WaitingItem:
    if item.source.type == "dialog":
        raise NotWaiting(
            f"{item.number} is a dialog in {item.asker}'s terminal: answer it there" + _in_the_app()
        )
    text = f"Closed by hand on this laptop: #{item.seq} no longer waits."
    if reason:
        text = f"{text} Why: {reason}"
    if not _write_mark(item, "close", text, reason):
        raise NotWaiting(f"{ref.strip().lstrip('#')} is closed already")
    return replace(item, stopped={"why": reason, "at": (now or datetime.now(UTC)).isoformat()})


def take_note(
    ref: str, *, now: datetime | None = None, sources: PendingSources | None = None
) -> WaitingItem:
    """Say that the note ``ref`` waits for the person: one mark on its board; it moves to
    ``now``."""
    item = find_waiting(ref, now=now, sources=sources)
    if item.group != "not_sure":
        raise NotWaiting(f"{item.number} waits for you already")
    if not _write_mark(
        item, "mine", f"Taken by the person on this laptop: #{item.seq} waits for them."
    ):
        raise NotWaiting(f"{item.number} is closed already")
    return replace(item, group="now")


def close_many(
    refs: Sequence[str],
    reason: str = "",
    *,
    now: datetime | None = None,
    sources: PendingSources | None = None,
) -> list[WaitingItem]:
    """Close several lines at once. Every number is checked first: if one does not wait, none
    is closed (:class:`NotWaiting` names it)."""
    items = [(find_waiting(ref, now=now, sources=sources), ref) for ref in refs]
    for item, _ in items:
        if item.source.type == "dialog":
            raise NotWaiting(
                f"{item.number} is a dialog in {item.asker}'s terminal: answer it there"
                + _in_the_app()
            )
    return [_close(item, ref, reason, now=now) for item, ref in items]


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
