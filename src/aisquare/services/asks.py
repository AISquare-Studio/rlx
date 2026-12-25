from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from aisquare.core import experimental
from aisquare.core.orchestrator import team_project
from aisquare.core.store import AmbiguousIdError, ContextStore, store_session
from aisquare.core.store import AskClosedError as AskClosedError
from aisquare.models import TeamEvent

MoveName = Literal["answered", "dropped", "deferred", "handed"]
CLOSING_MOVES = frozenset({"answered", "dropped"})
MOVES = frozenset({"answered", "dropped", "deferred", "handed"})
OWNER_ROLES = frozenset({"owner", "user", "human", "everyone", "all"})


@dataclass(frozen=True)
class Ask:
    event: TeamEvent
    details: dict[str, object]
    moves: tuple[TeamEvent, ...]
    state: str
    owner: str
    asked_by: str
    received: bool = False

    @property
    def id(self) -> str:
        return f"ask-{self.event.id[-6:]}"

    @property
    def open(self) -> bool:
        return self.state == "open"

    @property
    def closing(self) -> TeamEvent | None:
        return next(
            (move for move in self.moves if (move.meta or {}).get("move") in CLOSING_MOVES),
            None,
        )

    @property
    def options(self) -> list[str]:
        raw = self.details.get("options")
        return [item for item in raw if isinstance(item, str)] if isinstance(raw, list) else []

    @property
    def title(self) -> str:
        return self.event.text.splitlines()[0][:140] if self.event.text else ""

    def as_dict(self, *, now: datetime | None = None) -> dict[str, object]:
        moment = now or datetime.now(UTC)
        closing = self.closing
        option = None if closing is None else (closing.meta or {}).get("option")
        source = _text(self.details.get("source"))
        stops = _text(self.details.get("stops"))
        maybe = self.details.get("maybe") is True
        actions = (
            []
            if self.state in CLOSING_MOVES
            else (
                ["hand", "drop"]
                if self.owner == "nobody yet" or maybe
                else ["answer", "later", "drop", "hand"]
            )
        )
        return {
            "id": self.id,
            "event_id": self.event.id,
            "kind": "decision" if self.options else "blocker" if stops else "ask",
            "state": self.state,
            "open": self.open,
            "owner": self.owner,
            "options": self.options,
            "maybe": maybe,
            "title": self.title,
            "said": self.asked_by + (f" · stops {stops}" if stops else ""),
            "age_s": max(0, int((moment - self.event.created_at).total_seconds())),
            "opens": source or self.event.task_id or self.asked_by,
            "actions": actions,
            "asked_by": self.asked_by,
            "stops": stops,
            "source": source,
            "from": _text(self.details.get("from")),
            "delegate": _text(self.details.get("delegate")),
            "task_id": self.event.task_id,
            "created_at": self.event.created_at.isoformat(),
            "answer": None if closing is None else closing.text,
            "answer_event_id": None if closing is None else closing.id,
            "option": option if isinstance(option, int) else None,
            "received": self.received,
            "moves": [
                {
                    "event_id": move.id,
                    "move": (move.meta or {}).get("move"),
                    "text": move.text,
                    "created_at": move.created_at.isoformat(),
                }
                for move in self.moves
            ],
        }


@dataclass(frozen=True)
class MoveResult:
    ask: Ask
    event: TeamEvent
    delivered: bool
    delivery: str


def details(
    *,
    options: Sequence[str] = (),
    stops: str | None = None,
    source: str | None = None,
    from_: str | None = None,
    delegate: str | None = None,
    maybe: bool = False,
) -> dict[str, object]:
    """Validate the optional fields of a typed ask."""
    cleaned: dict[str, object] = {}
    if options:
        if not 2 <= len(options) <= 4:
            raise ValueError("an ask with options needs 2 to 4 choices")
        cleaned["options"] = [_field(option, "option") for option in options]
    for key, value in (
        ("stops", stops),
        ("source", source),
        ("from", from_),
        ("delegate", delegate),
    ):
        if value is not None:
            cleaned[key] = _field(value, key)
    if maybe:
        cleaned["maybe"] = True
    return cleaned


def details_from(raw: Mapping[str, object] | None) -> dict[str, object]:
    if raw is None:
        return {}
    options = raw.get("options", ())
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)):
        raise ValueError("ask options must be a list")
    if not all(isinstance(option, str) for option in options):
        raise ValueError("ask options must be text")
    return details(
        options=options,
        stops=_optional_text(raw.get("stops")),
        source=_optional_text(raw.get("source")),
        from_=_optional_text(raw.get("from")),
        delegate=_optional_text(raw.get("delegate")),
        maybe=raw.get("maybe") is True,
    )


def read_asks(
    events: Sequence[TeamEvent],
    *,
    roles: Mapping[str, str] | None = None,
    labels: Mapping[str, str] | None = None,
    cursors: Mapping[str, int] | None = None,
    now: datetime | None = None,
) -> list[Ask]:
    """Read explicitly marked questions; linked moves alone decide their state."""
    moment = now or datetime.now(UTC)
    roles = roles or {}
    labels = labels or {}
    cursors = cursors or {}
    moves: dict[str, list[TeamEvent]] = {}
    for event in events:
        meta = event.meta or {}
        reply_to = meta.get("reply_to")
        if isinstance(reply_to, str) and meta.get("move") in MOVES:
            moves.setdefault(reply_to, []).append(event)
    rows: list[Ask] = []
    for event in sorted(events, key=lambda item: item.seq):
        raw_details = (event.meta or {}).get("ask")
        if event.kind != "question" or not isinstance(raw_details, dict):
            continue
        linked = tuple(
            move
            for move in sorted(moves.get(event.id, []), key=lambda item: item.seq)
            if move.seq > event.seq
        )
        closing_at = next(
            (
                index
                for index, move in enumerate(linked)
                if (move.meta or {}).get("move") in CLOSING_MOVES
            ),
            None,
        )
        effective = linked if closing_at is None else linked[: closing_at + 1]
        latest = effective[-1] if effective else None
        move_name = None if latest is None else (latest.meta or {}).get("move")
        state = "open" if move_name in (None, "handed") else str(move_name)
        owner = _owner(event, roles)
        if move_name == "deferred" and latest is not None:
            until = _moment((latest.meta or {}).get("until"))
            if until is None or until <= moment:
                state = "open"
        for move in effective:
            if (move.meta or {}).get("move") == "handed":
                handed_to = _text((move.meta or {}).get("owner"))
                if handed_to:
                    owner = handed_to
        asked_by = labels.get(event.session_id or "") or roles.get(event.session_id or "")
        asked_by = asked_by or (event.session_id or "someone")
        closing = effective[-1] if effective and move_name in CLOSING_MOVES else None
        received = bool(
            closing is not None
            and event.session_id
            and cursors.get(event.session_id, 0) >= closing.seq
        )
        rows.append(
            Ask(event, dict(raw_details), linked, state, owner, asked_by, received)
        )
    return rows


def open_ids(events: Sequence[TeamEvent], *, now: datetime | None = None) -> set[str]:
    return {row.event.id for row in read_asks(events, now=now) if row.open}


def open_questions(
    events: Sequence[TeamEvent],
    authors: Mapping[str, str],
    *,
    now: datetime | None = None,
    limit: int | None = None,
) -> list[TeamEvent]:
    """Explicit asks use moves; questions from before the marker use the legacy read."""
    explicit = {row.event.id for row in read_asks(events, now=now) if row.open}
    answered: set[str] = set()
    legacy: set[str] = set()
    for event in sorted(events, key=lambda item: item.seq, reverse=True):
        author = event.session_id or ""
        if (
            event.kind == "question"
            and not isinstance((event.meta or {}).get("ask"), dict)
            and author not in answered
        ):
            legacy.add(event.id)
        if author:
            answered.add(author)
        addressed = (event.to_role or "").strip().lower()
        if addressed:
            answered.update(
                session_id
                for session_id, name in authors.items()
                if name.strip().lower() == addressed
            )
    opened = sorted(
        (event for event in events if event.id in explicit or event.id in legacy),
        key=lambda item: item.seq,
        reverse=True,
    )
    if limit is not None:
        opened = opened[:limit]
    return sorted(opened, key=lambda item: item.seq)


def list_asks(project_id: str, *, now: datetime | None = None) -> list[Ask]:
    with store_session() as store:
        events = store.ask_events(project_id)
        sessions = store.team_sessions(project_id)
    return read_asks(
        events,
        roles={session.id: session.role for session in sessions},
        labels={session.id: session.label or session.role for session in sessions},
        cursors={session.id: session.cursor for session in sessions},
        now=now,
    )


def find_ask(ref: str, project_id: str) -> Ask:
    rows = list_asks(project_id)
    named = ref.strip()
    matches = [
        row
        for row in rows
        if named in (row.id, row.event.id)
        or row.event.id.startswith(named)
        or (named.startswith("ask-") and row.id.startswith(named))
    ]
    if not matches:
        raise KeyError(ref)
    if len(matches) > 1:
        raise AmbiguousIdError(ref)
    return matches[0]


def find_by_source(store: ContextStore, project_id: str, source: str) -> TeamEvent | None:
    for row in read_asks(store.ask_events(project_id)):
        if row.details.get("source") == source:
            return row.event
    return None


def quiet_address(to_role: str | None, ask_details: Mapping[str, object]) -> bool:
    """Whether an enabled ask is for a person and has no delegate to wake instead."""
    if not experimental.asks_enabled():
        return False
    to = (to_role or "").strip().lower()
    return not bool(_text(ask_details.get("delegate"))) and (
        to in OWNER_ROLES or to.startswith("@")
    )


def quiet_question(event: TeamEvent) -> bool:
    details_ = (event.meta or {}).get("ask")
    return isinstance(details_, dict) and quiet_address(event.to_role, details_)


def write_move(
    ref: str,
    *,
    move: MoveName,
    text: str | None = None,
    option: int | None = None,
    until: datetime | None = None,
    owner: str | None = None,
    cwd: Path | None = None,
) -> MoveResult:
    """Record a move on its board, then offer one line to a live asker."""
    if not experimental.asks_enabled():
        raise experimental.ExperimentalAgentOff(experimental.asks_off())
    project = team_project(cwd)
    ask = find_ask(ref, project.id)
    move_meta: dict[str, object] = {}
    if option is not None:
        if not 1 <= option <= len(ask.options):
            raise ValueError(f"choose an option from 1 to {len(ask.options)}")
        move_meta["option"] = option
        text = f"{option}: {ask.options[option - 1]}"
    if move in CLOSING_MOVES and not (text or "").strip():
        raise ValueError(f"{move} needs an answer or a reason")
    if move == "deferred":
        if until is None:
            raise ValueError("deferred needs a time")
        move_meta["until"] = until.astimezone(UTC).isoformat()
        text = until.astimezone(UTC).isoformat()
    if move == "handed":
        owner = _field(owner or "", "owner")
        move_meta["owner"] = owner
        text = owner

    from aisquare.services import team as team_service

    with store_session() as store:
        session = store.get_session(ask.event.session_id or "")
        row = store.fleet_agent_for_session(ask.event.session_id or "")
        board = store.get_project(ask.event.project_id) or project
    live = session is not None and session.ended_at is None
    target = (
        row.label
        if live and row is not None
        else (session.label or session.role)
        if live and session is not None
        else "manager"
    )
    stored = team_service.add_note(
        text or "",
        to_role=target,
        kind="decision" if option is not None else "note",
        board_id=ask.event.project_id,
        reply_to=ask.event.id,
        move=move,
        move_details=move_meta,
    )
    delivered = False
    delivery = "stored for the asker's next prompt"
    if live:
        line = f"{ask.id} {move}: {stored.text}. You asked: {ask.title}"
        try:
            from aisquare.services import fleet as fleet_service

            receipt = fleet_service.tell(
                board,
                target,
                line,
                sender="owner",
                agent_id=row.id if row is not None else None,
                note=False,
            )
            delivered = receipt.delivered
            delivery = receipt.how
        except Exception as exc:
            delivery = str(exc)
    updated = find_ask(ask.event.id, ask.event.project_id)
    return MoveResult(updated, stored, delivered, delivery)


def _owner(event: TeamEvent, roles: Mapping[str, str]) -> str:
    named = (event.to_role or "").strip()
    if named:
        return named
    role = roles.get(event.session_id or "", "")
    return "owner" if re.fullmatch(r"manager\d*", role) else "nobody yet"


def _field(value: str, name: str) -> str:
    cleaned = value.strip()
    if not cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"{name} must be one non-empty line")
    return cleaned


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("ask fields must be text")
    return value


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _moment(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
