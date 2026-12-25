"""Feeds: every place that has something for a person, read as one kind of thing.

A **feed** gives **items**: one line each, with who it is for, its state and where it opens.
rlx is the view. A page, a command and any agent read the same two functions:

- :func:`items`: the present items of a :class:`Filter`, or "unchanged" for the same cursor;
- :func:`feeds`: the feeds there are, each with its health, for a picker.

Both only read. They never write to the store, wake no agent and put nothing in an agent's
prompt, and both may be called from a worker thread.

Two feeds need no connection to anything outside this machine:

- ``asks``: the questions on this board, and on other boards when the filter names them;
- ``dialogs``: the agents that wait for the person in their pane, in every project.

**An empty list is a claim**, so each answer carries its feeds' health (:class:`Feed`): one that
could not be read says so (``error`` and why), keeps the rows of its last good read, and never
stops another feed from answering. A feed nobody has, or that is switched off, is ``off``.

**An item holds no message text.** Its fields are fixed, and :func:`check` refuses a line with
any other by the field's name, so a feed of an outside service cannot carry a person's words
into rlx. A title is one plain line of at most :data:`TITLE_MAX` characters; brackets in it are
text, and whoever draws it draws it without markup.

A new source is one :class:`Adapter`. The rules all of them keep are in :func:`_read_one`, which
is the one place that decides a feed's health.

Off until ``[experimental] feeds`` is on (``core.experimental.feeds_enabled``): every feed then
reads ``off``.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import threading
import unicodedata
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, Protocol

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from aisquare.core import experimental, harness, orchestrator, paths
from aisquare.core.config import load_config
from aisquare.core.store import ContextStore, store_session

if TYPE_CHECKING:
    from aisquare.models import FleetAgentStatus, ProjectInfo, TeamEvent

TITLE_MAX: Final = 140
"""The longest title, in characters: one line of a list."""
STALE_AFTER: Final = 3
"""A feed not read for this many of its intervals is ``stale``."""
LOCAL_EVERY: Final = 2.0
"""Seconds between two reads of a feed that is read when asked: the app's refresh."""
ASKS_BACK: Final = timedelta(days=14)
"""How far back ``asks`` reads a board."""

ALL: Final = "all"
"""In a filter, every project; as a feed's project, more than one."""
THIS: Final = "this"
"""In a filter, the project the reader is at."""
ME: Final = "me"
"""In a filter, the owner of this machine and the handles of their settings."""
NOBODY: Final = "nobody"
"""In a filter, the items nobody owns yet."""
OWNER: Final = "owner"
"""An item's owner when it is this machine's person."""

LINKS: Final = ("https://", "http://", "rlx:")
"""How a link may start: a pick opens it, so it names a page or a place in rlx, never a file
or another program."""

Kind = Literal[
    "ask", "decision", "blocker", "dialog", "review", "result", "change", "note"
]  # fmt: skip
State = Literal["open", "replied", "deferred", "closed"]
How = Literal["", "answered", "dropped", "gone"]
By = Literal["rule", "agent", "model"]
Shape = Literal["list", "stream"]
FeedState = Literal["ok", "stale", "error", "off"]

SIGNED_OUT: Final = "signed out"
NOT_CONNECTED: Final = "not connected"
PERMISSION_MISSING: Final = "permission missing"
UNREACHABLE: Final = "unreachable"
_WAIT_UNTIL: Final = "wait until "
WHYS: Final = frozenset({SIGNED_OUT, NOT_CONNECTED, PERMISSION_MISSING, UNREACHABLE})
"""Why a feed is not ``ok``, each asking something else of the person; and :func:`wait_until`."""
_NEVER_ON: Final = frozenset({SIGNED_OUT, NOT_CONNECTED})
"""The reasons that make a feed ``off``: it waits for the person to connect it, and nothing
broke."""


def wait_until(when: datetime) -> str:
    """The ``why`` of a source that asked to be left alone until ``when``."""
    return f"{_WAIT_UNTIL}{when.astimezone(UTC).isoformat(timespec='seconds')}"


def _a_why(value: object) -> object:
    if isinstance(value, str) and value.startswith(_WAIT_UNTIL):
        if datetime.fromisoformat(value.removeprefix(_WAIT_UNTIL)).tzinfo is None:
            raise ValueError("a time needs its zone")
        return value
    if value != "" and value not in WHYS:
        raise ValueError(f"not a reason a feed gives: one of {', '.join(sorted(WHYS))}")
    return value


# --- text ---------------------------------------------------------------------------------

_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|.)?")
_READ_AT_MOST: Final = 4 * TITLE_MAX
"""How much of a text is looked at for its line: the rest cannot be in it."""


_LOOKED_AT: Final = 4000
"""How far into a question its first line is looked for."""


def one_line(text: str, limit: int = TITLE_MAX) -> str:
    """``text`` as one plain line of at most ``limit`` characters, ``…`` where it was cut.

    A terminal's escapes, control characters and the marks that turn the reading direction
    are taken out, since a title is drawn in a terminal; line ends and runs of blanks are one
    blank. Nothing else is changed: a bracket stays a bracket."""
    cut = len(text) > _READ_AT_MOST
    plain = _ESCAPES.sub("", text[:_READ_AT_MOST])
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in plain
        if ch.isspace() or ch == "\u200d" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
    )
    line = " ".join(kept.split())
    if len(line) > limit or cut:
        return line[: limit - 1].rstrip() + "…"
    return line


def _first_line(text: str) -> str:
    """The first line of ``text`` that says something: a question's line, the rest its detail."""
    return next((line for line in text[:_LOOKED_AT].splitlines() if line.strip()), "")


Line = Annotated[str, BeforeValidator(lambda v: one_line(v) if isinstance(v, str) else v)]


# --- the item -----------------------------------------------------------------------------


class Ask(BaseModel):
    """What an item asks for, when it asks: the choices, what waits on it, who prepares it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    options: tuple[Line, ...] = ()
    """Two to four short choices, the recommended one first."""
    stops: Line = ""
    """What waits until it is answered."""
    delegate: Line = ""
    """The agent that prepares the answer."""


class Item(BaseModel):
    """One thing a feed says. Its fields are all there is: none is for a message's text, and
    a line with another field is refused (:func:`check`)."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    id: str = Field(min_length=1, max_length=300)
    """``<feed>:<own id>``, the same for as long as it says the same: a second request is
    another item."""
    feed: str = Field(min_length=1, max_length=100)
    project: str = ""
    """The project's id; empty for an item of no project."""
    kind: Kind
    title: Line
    owner: Line = ""
    """Whom it waits for: ``owner``, an ``@handle``, an agent's label or role; empty while
    nobody has it."""
    from_: Line = Field(default="", alias="from")
    """Who asks: a handle, a label or a role."""
    state: State = "open"
    how: How = ""
    """How a closed item closed."""
    link: str = Field(default="", max_length=2000)
    """Where it opens: a URL, ``rlx:event/<id>``, ``rlx:agent/<id>``, or nowhere."""
    at: AwareDatetime
    """When it began at its source."""
    changed_at: AwareDatetime
    """When what it says last changed; ``at`` when a line gives none."""
    by: By = "rule"
    """Who wrote its line: a rule of rlx, an agent, or a model."""
    maybe: bool = False
    """A guess: what it says of its state may be wrong."""
    ask: Ask | None = None

    @model_validator(mode="before")
    @classmethod
    def _unchanged_since_it_began(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and data.get("changed_at") is None and "at" in data:
            return {**data, "changed_at": data["at"]}
        return data

    @model_validator(mode="after")
    def _is_one_of_its_feed(self) -> Item:
        if not self.id.startswith(f"{self.feed}:") or self.id == f"{self.feed}:":
            raise ValueError("an item's id is <feed>:<own id>")
        if any(unicodedata.category(ch) == "Cc" for ch in self.id + self.link):
            raise ValueError("an id and a link hold no control characters")
        if self.link and not self.link.lower().startswith(LINKS):
            raise ValueError(f"a link starts with one of {', '.join(LINKS)}")
        return self

    def as_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)


FIELDS: Final = tuple(f.alias or name for name, f in Item.model_fields.items())
"""An item's fields, as a line writes them."""


class Refused(ValueError):
    """A line that is no item: its message names the field, never what the field held."""


def check(line: Mapping[str, object]) -> Item:
    """The item ``line`` is, or :class:`Refused`.

    A field an item does not have is refused by its name, ``text`` and ``body`` above all: a
    line that carries a person's words is turned away whole, never taken without them, so its
    sender learns of it. What a refused field held is never repeated."""
    unknown = [one_line(str(name), 40) for name in line if name not in FIELDS]
    if unknown:
        raise Refused(f"unknown field: {', '.join(unknown[:5])}. An item has {', '.join(FIELDS)}")
    try:
        return Item.model_validate(dict(line))
    except ValidationError as exc:
        wrong = [
            f"{'.'.join(str(part) for part in error['loc']) or 'line'}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        ]
        raise Refused("; ".join(one_line(said, 200) for said in wrong[:5])) from None


# --- the feed -----------------------------------------------------------------------------


class Feed(BaseModel):
    """One feed as it was read: what it is, what it covers, and whether to trust it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    project: str = ""
    """The id of the one project it covers, or ``all``."""
    adapter: str = ""
    """How rlx reads it."""
    shape: Shape = "stream"
    """``list``: what a whole read leaves out is gone. ``stream``: it says nothing of it."""
    cursor: str = ""
    """Where its source was read to: opaque, its adapter's alone."""
    as_of: AwareDatetime | None = None
    """When it was last read whole; ``None`` when it never was."""
    said: Line = ""
    """One line: how it is read, what it covers, how a row leaves."""
    connection: Line = ""
    """Whose connection reads it, the person and the workspace; never a key."""
    state: FeedState = "ok"
    why: Annotated[str, BeforeValidator(_a_why)] = ""
    """What to do about a feed that is not ``ok``: one of :data:`WHYS`, or
    :func:`wait_until`'s."""

    def as_json(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# --- the filter ---------------------------------------------------------------------------

_AGE = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(s|m|h|d|w)\s*", re.IGNORECASE)
_SECONDS: Final = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _an_age(value: object) -> object:
    """``30m``, ``2h``, ``3d`` as a page's file or a flag writes an age."""
    if isinstance(value, str) and (found := _AGE.fullmatch(value)):
        return timedelta(seconds=float(found[1]) * _SECONDS[found[2].lower()])
    if isinstance(value, str):
        raise ValueError("an age is a number and s, m, h, d or w, like 2h")
    return value


def _some(value: object) -> object:
    return (value,) if isinstance(value, str) else value


_STATES: Final[Mapping[str, tuple[str, ...]]] = {
    "open": ("open", "replied"),
    "unreplied": ("open",),
}
"""The states a filter's word takes in, where it is not that state alone."""

Names = Annotated[tuple[str, ...], BeforeValidator(_some)]


class Filter(BaseModel):
    """Which items to show: flat fields, each empty for "any", all of them together.

    "What waits for me" is ``Filter(owner="me", state="open")``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feeds: Names = ()
    projects: Names = ()
    """Projects by id, name or codename, ``this``, or ``all``. Empty: each feed's own reach,
    this board for ``asks`` and every project for ``dialogs``."""
    kinds: Annotated[tuple[Kind, ...], BeforeValidator(_some)] = ()
    owner: str = ""
    """``me``, ``nobody``, ``owner``, an ``@handle``, a label or a role."""
    state: Literal["", "open", "unreplied", "replied", "deferred", "closed"] = ""
    """``open`` takes in ``replied``: a reply is no answer, as agents reply too.
    ``unreplied`` is open with no reply yet."""
    older_than: Annotated[timedelta | None, BeforeValidator(_an_age)] = None
    maybe: bool | None = None
    """``False`` leaves the guesses out, ``True`` shows them alone."""

    def takes(self, item: Item, *, now: datetime, mine: Collection[str]) -> bool:
        """Whether ``item`` is shown; ``mine``: the names ``me`` stands for. Its feed and its
        project are the read's to choose."""
        if self.kinds and item.kind not in self.kinds:
            return False
        if self.state and item.state not in _STATES.get(self.state, (self.state,)):
            return False
        if self.maybe is not None and item.maybe != self.maybe:
            return False
        if self.older_than is not None and now - item.at < self.older_than:
            return False
        if not self.owner:
            return True
        wanted, owner = self.owner.strip().lower(), item.owner.strip().lower()
        if wanted == ME:
            return owner in mine
        return owner == ("" if wanted == NOBODY else wanted)


def handles() -> tuple[str, ...]:
    """The person's own handles, from their settings (``[feeds] handles``), as ``@name``."""
    try:
        kept = load_config(copy=False).feeds.handles
    except Exception:  # an unreadable config names nobody
        return ()
    return tuple(f"@{name.strip().lstrip('@').lower()}" for name in kept if name.strip(" @"))


# --- adapters -----------------------------------------------------------------------------


class NotRead(Exception):
    """An adapter could not read its source: ``why`` is one of :data:`WHYS` or
    :func:`wait_until`'s."""

    def __init__(self, why: str = UNREACHABLE) -> None:
        super().__init__(why)
        self.why = str(_a_why(why))


@dataclass(frozen=True)
class Reach:
    """Which projects a read may cover, as the filter names them and the sandbox allows."""

    now: datetime
    here: str
    """The project the reader is at."""
    named: tuple[str, ...] = ()
    """The projects the filter names, by id; empty when it names none, or all."""
    every: bool = False
    """The filter says ``all``."""
    lacks: str = ""
    """Why the reader gets less than the filter names (:data:`PERMISSION_MISSING` in a
    sandbox, :data:`NOT_CONNECTED` for a project rlx does not have); empty when it does not."""
    known: Mapping[str, ProjectInfo] = field(default_factory=dict)
    """Every project the reader may read, by id: a sandboxed agent's own alone."""


@dataclass(frozen=True)
class Read:
    """What an adapter found. ``items`` is ``None`` for "nothing changed since that cursor"."""

    items: tuple[Item, ...] | None
    cursor: str = ""
    said: str = ""
    project: str = ALL
    connection: str = ""
    as_of: datetime | None = None
    """When the source was read; ``None`` for now."""
    unread: tuple[str, ...] = ()
    """What could not be read, as the starts of the ids it holds (``dialogs:<agent>@``,
    ``reviews:owner/repo#``): the rows of the last read whose ids start so stay. Everything
    else was read, and what this read leaves out is gone."""


class Adapter(Protocol):
    """One source of items. It reads, and says what it read; it decides no feed's health.

    ``read`` gets the cursor of its last whole read. A cursor it does not know is a first
    read: the whole present state, never "unchanged" and never an error. It raises
    :class:`NotRead` when its source cannot be read, and any other error counts as that."""

    id: str
    name: str
    adapter: str
    shape: Shape
    every: float
    said: str

    def read(self, reach: Reach, cursor: str) -> Read: ...


def _label(count: int, one: str) -> str:
    return f"{count} {one}" if count == 1 else f"{count} {one}s"


# --- asks ---------------------------------------------------------------------------------

_WORDS: Final = ("note", "decision", "question", "result")
"""What a session or the person says on a board: what can reply to a question."""
_PERSON: Final = frozenset({"owner", "user", "human", "all", "everyone"})
"""What a board's ``--to`` calls this machine's person, or everyone, the person among them."""


@dataclass(frozen=True)
class _Asked:
    """One question as the board has it: its event, and what is known of its answer."""

    event: TeamEvent
    asker: str
    owner: str
    state: State
    how: How
    changed_at: datetime
    maybe: bool
    ask: Ask | None = None


def _asked(store: ContextStore, project_id: str, since: datetime) -> list[_Asked]:
    """The board's questions, each with its owner and its state: the one place that decides
    either.

    A question does not say when it is answered, so its state is a guess (``maybe``), and a
    guess never closes a row: a later word addressed to its asker makes it ``replied``, which
    is still open, and that the asker went on to write something else says nothing.

    A manager's question to nobody by name is the owner's, as a manager asks them so; anybody
    else's has no owner yet."""
    questions = store.team_events_since(project_id, since, kinds=("question",))
    if not questions:
        return []
    askers = {event.session_id for event in questions if event.session_id}
    sessions = {s.id: s for s in store.board_sessions(project_id, askers)}
    names = {sid: session.label or session.role for sid, session in sessions.items()}
    names.update(store.fleet_labels_for_sessions(askers))
    told: dict[str, list[datetime]] = {}
    for name, at in store.addressed_since(project_id, questions[0].created_at, kinds=_WORDS):
        told.setdefault(name, []).append(at)
    found: list[_Asked] = []
    for event in questions:
        author = event.session_id or ""
        name = names.get(author, "")
        to = (event.to_role or "").strip()
        asker = sessions.get(author)
        manages = asker is not None and harness.base_role(asker.role) == "manager"
        later = told.get(name.strip().lower(), []) if name else []
        replied = next((at for at in later if at > event.created_at), None)
        found.append(
            _Asked(
                event,
                asker=name or ("" if author else OWNER),
                owner=OWNER if to.lower() in _PERSON or (manages and not to) else to,
                state="open" if replied is None else "replied",
                how="",
                changed_at=replied or event.created_at,
                maybe=True,
            )
        )
    return found


def _ask_kind(ask: Ask | None) -> Kind:
    """With options it is a decision; without, but with something stopped, a blocker."""
    if ask is not None and ask.options:
        return "decision"
    return "blocker" if ask is not None and ask.stops else "ask"


class Asks:
    """The questions on the boards of this machine."""

    id = "asks"
    name = "Asks"
    adapter = "board"
    shape: Shape = "list"
    every = LOCAL_EVERY
    said = "Questions on this board, read from rlx's store; a row leaves when it is answered."

    def __init__(self) -> None:
        self._boards: dict[tuple[str, str], tuple[tuple[int, int], tuple[Item, ...]]] = {}
        """Each board's items as last read, by the store and the board, with its newest event
        and the minute then: a board nobody wrote on since is not read again."""

    def read(self, reach: Reach, cursor: str) -> Read:
        if reach.every:
            boards = tuple(reach.known)
        else:
            boards = reach.named or (() if reach.lacks else (reach.here,))
        # A state may hang on the clock, so a quiet board is read again each minute.
        minute = int(reach.now.timestamp() // 60)
        with store_session() as store:
            at = f"{store.newest_event_seq()}|{minute}|{boards}"
            now_at = hashlib.sha256(at.encode()).hexdigest()[:24]
            found = None
            if cursor != now_at:
                found = tuple(
                    item for board in boards for item in self._board(store, board, reach, minute)
                )
        covers = "this board" if boards == (reach.here,) else _label(len(boards), "board")
        return Read(
            found,
            cursor=now_at,
            said=f"Questions of the last {ASKS_BACK.days} days on {covers}, read from rlx's "
            "store; a row leaves when it is answered.",
            project=boards[0] if len(boards) == 1 else ALL,
            connection="this machine",
        )

    def _board(
        self, store: ContextStore, board: str, reach: Reach, minute: int
    ) -> tuple[Item, ...]:
        key, at = (str(paths.db_path()), board), (store.latest_seq(board), minute)
        kept = self._boards.get(key)
        if kept is not None and kept[0] == at:
            return kept[1]
        found = tuple(
            self._item(board, asked) for asked in _asked(store, board, reach.now - ASKS_BACK)
        )
        self._boards[key] = (at, found)
        return found

    def _item(self, board: str, asked: _Asked) -> Item:
        event = asked.event
        return Item(
            id=f"{self.id}:{event.id}",
            feed=self.id,
            project=board,
            kind=_ask_kind(asked.ask),
            title=_first_line(event.text),
            owner=asked.owner,
            from_=asked.asker,
            state=asked.state,
            how=asked.how,
            link=f"rlx:event/{event.id}",
            at=event.created_at,
            changed_at=asked.changed_at,
            by="agent",
            maybe=asked.maybe,
            ask=asked.ask,
        )


# --- dialogs ------------------------------------------------------------------------------


def _fleet_rows(
    projects: Sequence[ProjectInfo],
) -> tuple[list[FleetAgentStatus], tuple[str, ...]]:
    """Every live agent of ``projects`` with the state the fleet derives for it, and the ids
    of the agents that could not be asked.

    What the sidebar shows, read without its writes: ``fleet.list_agents`` also ends the row
    of a dead pane, records a turn that failed and wakes a manager for either, which a feed
    never does. So a first message nobody took shows once a listing has recorded it."""
    from aisquare.services import fleet

    with store_session() as store:
        listings = fleet.read_listings(store, projects)
    config, tick, now = fleet.settings(), fleet._Tick(), fleet._now()
    rows: list[FleetAgentStatus] = []
    unread: list[str] = []
    for listing in listings.listings.values():
        live = [agent for agent in listing.agents if agent.ended_at is None]
        if not live:
            continue
        try:
            placed = fleet._resolve_all(live, config, fleet.records_as_read(live))
            views = fleet._observe_sockets(placed, tick=tick)
            sessions = {**listing.by_id, **listing.sessions}
            found = [
                fleet._status(place, sessions.get(place.row.session_id or ""), views, now)
                for place in placed
            ]
            rows += fleet._with_trust_prompts(found, placed, listing.by_id)
        except Exception:  # one project's failure is that project's: said, and the rest read
            unread += [agent.id for agent in live]
    unread += [row.agent.id for row in rows if row.unheard]
    return rows, tuple(unread)


def _waits_in_its_pane(status: FleetAgentStatus) -> bool:
    """Whether the agent waits for the person: its derived state is ``attention``, or its
    first message is on record as not taken (``fleet._with_first_prompts``)."""
    if status.state == "attention":
        return True
    return status.state in ("waiting", "working") and status.agent.first_prompt == "unsent"


class Dialogs:
    """The agents that wait for the person in their pane."""

    id = "dialogs"
    name = "Waiting agents"
    adapter = "fleet"
    shape: Shape = "list"
    every = LOCAL_EVERY
    said = "Agents that wait for you in their pane, in every project; a row leaves when it goes on."

    def read(self, reach: Reach, cursor: str) -> Read:
        from aisquare.services import needs

        if reach.named or (reach.lacks and not reach.every):
            projects = [one for one in reach.known if one in reach.named]
        else:
            projects = list(reach.known)
        rows, unread = _fleet_rows([reach.known[one] for one in projects])
        found = []
        for status in rows:
            if not _waits_in_its_pane(status):
                continue
            agent, session = status.agent, status.session
            # The newest notice's time: a second dialog of one agent is another item.
            since = session.last_seen_at if session is not None else agent.created_at
            found.append(
                Item(
                    id=f"{self.id}:{agent.id}@{int(since.timestamp() * 1000)}",
                    feed=self.id,
                    project=agent.project_id,
                    kind="dialog",
                    title=needs.waiting_said(status),
                    owner=OWNER,
                    from_=agent.label,
                    link=f"rlx:agent/{agent.id}",
                    at=since,
                    changed_at=since,
                )
            )
        one = projects[0] if len(projects) == 1 else ALL
        where = (
            "every project" if one == ALL and not reach.named else _label(len(projects), "project")
        )
        return Read(
            tuple(found),
            said=f"Agents that wait for you in their pane, in {where}; a row leaves when the "
            "agent goes on.",
            project=one,
            connection="this machine",
            unread=tuple(f"{self.id}:{agent_id}@" for agent_id in unread),
        )


ADAPTERS: tuple[Adapter, ...] = (Asks(), Dialogs())
"""The feeds there are, in the order a picker lists them."""


# --- reading ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Reading:
    """One answer of :func:`items`."""

    items: tuple[Item, ...] | None
    """The present items, the oldest first; ``None`` when nothing changed since the cursor."""
    cursor: str
    feeds: tuple[Feed, ...]
    """Every feed the filter asked for, with its health at this read, changed or not."""

    @property
    def unchanged(self) -> bool:
        return self.items is None

    def as_json(self) -> dict[str, Any]:
        """``items`` is a list, or the word ``unchanged``: never an empty list for it."""
        shown = "unchanged" if self.items is None else [item.as_json() for item in self.items]
        return {
            "items": shown,
            "cursor": self.cursor,
            "feeds": [feed.as_json() for feed in self.feeds],
        }


@dataclass(frozen=True)
class _Kept:
    """What a feed's last read left: what it said, its rows, and when it was last whole."""

    read: Read
    rows: tuple[Item, ...]
    whole_at: datetime | None


_KEPT: dict[tuple[object, ...], _Kept] = {}
"""Each feed's last read in this process, by the feed and :func:`_asked_for`: what stands while
its source cannot be read."""
_KEPT_AT_MOST: Final = 64
_KEPT_LOCK = threading.Lock()


def _now() -> datetime:
    return datetime.now(tz=UTC)


_COVERS_NOTHING: Final = {
    NOT_CONNECTED: "No project here has that name.",
    PERMISSION_MISSING: "An agent in a sandbox reads its own board alone.",
}
"""What a feed says of a read whose filter named nothing the reader may read."""


def _health(
    as_of: datetime | None, every: float, why: str, now: datetime, *, covers: bool
) -> FeedState:
    """A feed's state. ``covers``: this read took in something of what was asked, so a reason
    of :data:`_NEVER_ON` is a part that is missing (``error``), not a feed that is ``off``."""
    if why:
        return "off" if why in _NEVER_ON and not covers else "error"
    late = as_of is None or now - as_of > timedelta(seconds=STALE_AFTER * every)
    return "stale" if late else "ok"


def _asked_for(filter: Filter, here: str | None) -> tuple[object, ...]:
    """What a read's last rows are kept under: the store, the reader and the projects as the
    filter words them, so they are found again while the store cannot resolve them."""
    from aisquare.services import store_broker

    with contextlib.suppress(OSError):  # a directory that is gone is still one reader's
        here = here or os.getcwd()
    return (str(paths.db_path()), store_broker.own_board(), here, filter.projects)


def _read_one(
    adapter: Adapter, reach: Reach | None, asked_for: tuple[object, ...]
) -> tuple[Feed, tuple[Item, ...]]:
    """``adapter`` read once: its feed's health, and the rows to show. Never raises.

    A read that failed takes no row away: the rows of the last read stand, and the feed keeps
    the time it was last read whole. One that failed in part does so for that part's rows."""
    key = (adapter.id, *asked_for)
    with _KEPT_LOCK:
        kept = _KEPT.get(key)
    now = reach.now if reach is not None else _now()
    covers = reach is None or not reach.lacks or bool(reach.named) or reach.every
    read, why = None, UNREACHABLE
    if reach is not None:
        try:
            read = adapter.read(reach, kept.read.cursor if kept is not None else "")
            why = UNREACHABLE if read.unread else reach.lacks
        except NotRead as exc:
            why = exc.why
        except Exception:  # whatever went wrong there, its rows were not read
            read = None
    before = kept.rows if kept is not None else ()
    whole_at = kept.whole_at if kept is not None else None
    if read is None:
        rows, shown = before, kept.read if kept is not None else None
    else:
        shown = read
        if read.items is None:
            rows = before
        else:
            ids = {item.id for item in read.items}
            stay = (i for i in before if i.id.startswith(read.unread) and i.id not in ids)
            rows = (*read.items, *stay)
        if not read.unread:
            whole_at = read.as_of or now
        with _KEPT_LOCK:
            if len(_KEPT) >= _KEPT_AT_MOST and key not in _KEPT:
                _KEPT.clear()
            _KEPT[key] = _Kept(replace(read, items=None), rows, whole_at)
    said = (shown.said if shown is not None else "") or adapter.said
    if not covers:
        said = _COVERS_NOTHING.get(why, said)
    feed = Feed(
        id=adapter.id,
        name=adapter.name,
        project=shown.project if shown is not None else ALL,
        adapter=adapter.adapter,
        shape=adapter.shape,
        cursor=shown.cursor if shown is not None else "",
        as_of=whole_at,
        said=said,
        connection=shown.connection if shown is not None else "",
        state=_health(whole_at, adapter.every, why, now, covers=read is not None and covers),
        why=why,
    )
    return feed, rows


def _reach(filter: Filter, here: str | None) -> Reach:
    """Which projects ``filter`` names, resolved among those the reader may read: every one,
    or for a sandboxed agent its own board alone. There, any other name is a permission it
    lacks, said the same whether or not a project has that name."""
    from aisquare.services import store_broker

    own = store_broker.own_board()
    boxed = own is not None or store_broker.brokered_call()
    with store_session() as store:
        if boxed:
            mine = store.get_project(own) if own else None
            known = {mine.id: mine} if mine is not None else {}
            at = own or ""
        else:
            known = {project.id: project for project in store.list_projects(all=True)}
            at = here or orchestrator.team_project().id
        named: dict[str, None] = {}
        words = [ref.strip() for ref in filter.projects]
        every = any(word.lower() == ALL for word in words)
        lacks = PERMISSION_MISSING if boxed and (every or not own) else ""
        for word in words:
            if word.lower() == ALL:
                continue
            if word.lower() == THIS or word == at:
                named[at] = None
                continue
            found = [word] if word in known else [p.id for p in store.find_projects(word)]
            if len(found) == 1 and found[0] in known:
                named[found[0]] = None
            else:
                lacks = PERMISSION_MISSING if boxed else NOT_CONNECTED
    return Reach(_now(), at, () if every else tuple(named), every, lacks, known)


def _off(adapter: Adapter) -> Feed:
    return Feed(
        id=adapter.id,
        name=adapter.name,
        project=ALL,
        adapter=adapter.adapter,
        shape=adapter.shape,
        said=experimental.feeds_off(),
        state="off",
    )


def items(filter: Filter | None = None, since: str = "", *, here: str | None = None) -> Reading:
    """The present items of ``filter``, or "unchanged" when ``since`` is still the cursor.

    ``since``: the cursor of an earlier answer. It is opaque; one that means nothing here gets
    the whole present state. ``here``: the project ``this`` stands for, by id; by default the
    one of the directory the caller runs in.

    Every feed the filter asks for is in the answer with its health, whatever happened to the
    others. A feed the filter names and rlx does not have is ``off``, ``not connected``."""
    wanted = filter or Filter()
    chosen = [one for one in ADAPTERS if not wanted.feeds or one.id in wanted.feeds]
    missing = [
        Feed(id=name, name=name, said="No such feed here.", state="off", why=NOT_CONNECTED)
        for name in dict.fromkeys(wanted.feeds)
        if name not in {one.id for one in ADAPTERS}
    ]
    if not experimental.feeds_enabled():
        found_feeds = (*(_off(one) for one in chosen), *missing)
        return _answer((), found_feeds, since)
    try:
        reach = _reach(wanted, here)
    except Exception:  # the store, or this directory, cannot be read: each feed says so
        reach = None
    asked_for = _asked_for(wanted, here)
    mine = {OWNER, *handles()}
    now = reach.now if reach is not None else _now()
    rows: list[Item] = []
    read: list[Feed] = []
    for adapter in chosen:
        feed, found = _read_one(adapter, reach, asked_for)
        read.append(feed)
        rows += [item for item in found if wanted.takes(item, now=now, mine=mine)]
    rows.sort(key=lambda item: (item.at, item.id))
    return _answer(tuple(rows), (*read, *missing), since)


def _answer(rows: tuple[Item, ...], found: tuple[Feed, ...], since: str) -> Reading:
    """``rows`` under a cursor that changes with them and with a feed's health, and with
    nothing else: the time of a read alone changes no page."""
    digest = hashlib.sha256()
    for item in rows:
        digest.update(item.model_dump_json().encode())
    for feed in found:
        digest.update(f"\n{feed.id}|{feed.project}|{feed.state}|{feed.why}".encode())
    cursor = digest.hexdigest()[:24]
    return Reading(None if since == cursor else rows, cursor, found)


def feeds(*, here: str | None = None) -> tuple[Feed, ...]:
    """The feeds there are, each as it reads now, for a picker."""
    return items(here=here).feeds


ReadFeeds = Callable[..., Reading]
"""What a page is handed to read with: :func:`items`, or a stand-in of its shape."""
