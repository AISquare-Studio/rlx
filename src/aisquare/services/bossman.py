"""Bossman: one agent of a project who talks to all its managers for the person.

A project with two or more managers has one, once its person opens its tab. It takes what they
say, passes it to the right manager, asks them, and brings their answers back in one message.
It is no manager: it has no board, no agents and no tasks, and it is no gate, as the person
and the managers go on talking to each other as they do without it.

**Whose word it is.** All it writes to a manager is a ``fleet tell``, and rlx says in it who
speaks (:func:`passed_on`): its person, in words rlx has looked up in its conversation, or
Bossman itself. It posts nothing else on the board (``managers.refuse_note``), and does to a
manager only what its person asks for in that turn (``managers.refuse_agent``).

**What wakes it.** Its person's message, and a post addressed to it
(:func:`unread_by_bossman`). What else happens on the managers' boards it reads when its person
asks.

**While it runs.** It starts as its tab is opened (:func:`start_bossman`), and rlx stops it, its
conversation kept, once one manager is left (:func:`settle_bossman`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Final

from aisquare.core import event_time, prompt_origin
from aisquare.core import program as prog
from aisquare.core.store import ContextStore, Relevance, store_session
from aisquare.models import BOSSMAN, FleetAgent, ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services import team as team_service

__all__ = [
    "BOSSMAN",
    "on_top",
    "passed_on",
    "running_bossman",
    "settle_bossman",
    "start_bossman",
    "unread_by_bossman",
    "wake_bossmen",
]

RESTS: Final = "bossman-rests:"
"""``team_meta`` key prefix, then a fleet row's id: rlx stopped that Bossman, as one manager was
left, and no person did (:func:`settle_bossman`)."""

A_TURN: Final = timedelta(minutes=30)
"""How long a turn that has said nothing since is waited for before it is stopped."""


# --- starting and stopping ---------------------------------------------------------------------


def running_bossman(project: ProjectInfo) -> FleetAgent | None:
    """``project``'s Bossman, while it runs."""
    with store_session() as store:
        return _bossmans_row(store, project.id)


def _bossmans_row(store: ContextStore, project_id: str) -> FleetAgent | None:
    row = store.fleet_agent_by_label(project_id, BOSSMAN, live_only=True)
    return row if row is not None and row.is_bossman else None


def start_bossman(
    project: ProjectInfo, *, opened: bool = False, size: tuple[int, int] | None = None
) -> fleet_service.SpawnReceipt | fleet_service.RestartReceipt | None:
    """Start ``project``'s Bossman, with the conversation it had before if there is one. ``None``:
    it runs already.

    ``opened``: nobody pressed Start, its tab was opened. One that its person stopped is then
    left as it is, and the answer is ``None`` too; one that rlx stopped goes on."""
    with store_session() as store:
        row = store.fleet_agent_by_label(project.id, BOSSMAN, live_only=False)
        rests = row is not None and store.get_meta(RESTS + row.id) is not None
    if row is None or not row.is_bossman:
        return fleet_service.spawn(project, BOSSMAN, size=size)
    if row.ended_at is None and fleet_service.status_of(row).state != "lost":
        return None
    if opened and fleet_service.stopped_for_good(row) and not rests:
        return None
    return fleet_service.restart(project, BOSSMAN, size=size, agent_id=row.id)


def settle_bossman(store: ContextStore, project_id: str, now: datetime) -> FleetAgent | None:
    """``project_id``'s Bossman where it runs and one manager is left to talk to, for
    :func:`stop_bossman`: that one's tab is the first again, and the person talks to it. Not in the
    middle of a turn, which it may be ending with what became of the last of the others."""
    row = _bossmans_row(store, project_id) if len(store.manager_boards(project_id)) < 2 else None
    session = store.get_session(row.session_id) if row is not None and row.session_id else None
    at_it = session is not None and session.state == "working"
    if session is not None and at_it and now - session.last_seen_at < A_TURN:
        return None
    return row


def stop_bossman(row: FleetAgent) -> None:
    """Stop the Bossman ``row``, for want of a second manager: its conversation is kept, and goes
    on as its tab is opened once there are several again. Marked first: cut off here, it is still
    one that rlx stopped."""
    with store_session() as store:
        project = store.get_project(row.project_id)
        if project is None:
            return
        store.set_meta(RESTS + row.id, "1")
    fleet_service.stop(
        project,
        row.label,
        agent_id=row.id,
        nudge=False,
        live_only=True,
        actor="rlx",
        reason="one manager is left, whom its person talks to directly",
    )


def on_top(store: ContextStore, project_id: str) -> list[FleetAgent]:
    """Whom to talk to about the whole project, for who asks for all of them (the captain, later):
    Bossman where there are several managers and it runs, else the manager or managers that run,
    else the agents that do."""
    rows = store.fleet_agents(project_id, live_only=True)
    several = len(store.manager_boards(project_id)) > 1
    return (
        [row for row in rows if row.is_bossman and several]
        or [row for row in rows if row.is_manager]
        or [row for row in rows if not row.is_bossman]
    )


# --- what wakes it ------------------------------------------------------------------------------


def unread_by_bossman(store: ContextStore, project_id: str) -> tuple[FleetAgent, TeamEvent] | None:
    """``project_id``'s Bossman and the oldest post addressed to it that it has not read; ``None``
    where there is none, or it does not run."""
    row = _bossmans_row(store, project_id)
    session = store.get_session(row.session_id) if row is not None and row.session_id else None
    if row is None or session is None or session.ended_at is not None:
        return None
    named = (BOSSMAN, *sorted(team_service.session_ids(session.id)))
    posts = store.events_since(
        session.project_id,
        session.cursor,
        exclude_session=session.id,
        include_kinds=team_service.NOTE_KINDS,
        relevant=Relevance(names=named, decisions=False),
        limit=1,
    )
    return (row, posts[0]) if posts else None


def wake_bossmen(project_ids: Iterable[str]) -> int:
    """Wake each project's Bossman that waits at its prompt with a post for it unread
    (:func:`unread_by_bossman`); how many were. One in a turn reads it as that ends. Never
    raises."""
    woken = 0
    try:
        with store_session() as store:
            asked = (unread_by_bossman(store, each) for each in project_ids)
            found = [one for one in asked if one is not None]
        for row, post in found:
            woken += fleet_service.wake_for_answer(row, post.created_at)
    except Exception:
        return woken
    return woken


# --- whose word it is ---------------------------------------------------------------------------

_PERSONS: Final = f"Your person, through {BOSSMAN}"
_PASTED_BY: Final = f"Pasted by your person, through {BOSSMAN}"
_OWN: Final = f"{BOSSMAN} asks, not your person"
_SIGNED: Final = tuple(text.lower() for text in (_PERSONS, _PASTED_BY, _OWN))

_SENTENCE: Final = re.compile(r"(?<=[.!?…])\s+|\n+")
_PASTE: Final = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content[^>]*>", re.DOTALL)
_MARKS: Final = str.maketrans("\u2018\u2019\u201c\u201d", "''\"\"")


def passed_on(
    project: ProjectInfo,
    manager: str,
    text: str | None,
    *,
    quote: str | None = None,
    session_ref: str | None = None,
) -> str:
    """What a ``fleet tell`` of ``text`` to ``manager`` says there. Bossman's says first whose word
    it is: its person's, ``quote``, which rlx looks up in its conversation, or its own; and how it
    is answered. Anyone else's is ``text`` as it stands, but no other agent's reads as Bossman's.
    ``fleet.FleetError`` where it is refused."""
    with store_session() as store:
        row = managers.bossman_acting(store, session_ref)
        if row is None:
            _refuse_as_another(store, text, quote, session_ref)
            return text or ""
        seat = store.fleet_agent_by_label(project.id, manager)
        said = _persons_line(store, row, quote) if quote is not None else None
    lines = [said] if said is not None else []
    more = (text or "").strip()
    if more:
        lines.append(f"{BOSSMAN} adds: {more}" if said is not None else f"{_OWN}: {more}")
    if not lines:
        raise fleet_service.FleetError("say what to tell the manager")
    whose = f" --as {team_service.short_id(seat.session_id)}" if seat and seat.session_id else ""
    lines.append(f'Answer: `{prog.word()} note "…" --to {BOSSMAN}{whose}`')
    return "\n".join(lines)


def _refuse_as_another(
    store: ContextStore, text: str | None, quote: str | None, session_ref: str | None
) -> None:
    if quote is not None:
        raise fleet_service.FleetError(
            f"--quote is {BOSSMAN}'s, which passes on what its person said: say it in the message"
        )
    if not text:
        raise fleet_service.FleetError("say what to tell the agent")
    opens = " ".join(prompt_origin.as_kept(text).split()).lower().startswith(_SIGNED)
    if opens and managers.acting(store, session_ref) is not None:
        raise fleet_service.FleetError(f"only {BOSSMAN} passes on what a person said: write as you")


def _persons_line(store: ContextStore, row: FleetAgent, quote: str) -> str:
    """The line that passes on what its person said to Bossman, ``row``, with ``quote`` in it: their
    sentences whole, so that none loses its "not", and when they said it, where that was before
    the message this turn answers."""
    wanted = _quote_folded(quote).strip("\"' ")
    if not wanted:
        raise fleet_service.FleetError("--quote takes your person's own words")
    session_id = row.session_id or ""
    asked = managers.persons_message(store, session_id)
    for wrote in managers.what_a_person_wrote(store, session_id):
        words = prompt_origin.HARNESS_BLOCK.sub(" ", wrote.words)
        for written, head in ((_PASTE.sub("\n", words), _PERSONS), (words, _PASTED_BY)):
            whole = _whole_sentences(_PASTE.sub(r"\n\1\n", written), wanted)
            if whole is not None:
                now = asked is not None and wrote.at >= asked
                when = "" if now else f" ({event_time.stamp(wrote.at)})"
                return f'{head}{when}: "{whole}"'
    raise fleet_service.FleetError(
        "those words are in none of the last messages that are surely your person's: quote them as "
        "they wrote them, or leave --quote out and say it as your own"
    )


def _quote_folded(text: str) -> str:
    """``text`` as a quote of it is compared: its spaces, its case and its quote marks aside."""
    return " ".join(prompt_origin.as_kept(text).split()).translate(_MARKS).casefold()


def _whole_sentences(words: str, wanted: str) -> str | None:
    """The sentences of ``words`` that ``wanted``, folded, is in, as they were written; ``None``
    where it is not there."""
    sentences = [" ".join(one.split()) for one in _SENTENCE.split(words) if one.strip()]
    folded = [_quote_folded(one) for one in sentences]
    found = re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", " ".join(folded))
    if found is None:
        return None
    at, kept = 0, []
    for sentence, fold in zip(sentences, folded, strict=True):
        if at < found.end() and at + len(fold) > found.start():
            kept.append(sentence)
        at += len(fold) + 1
    return " ".join(kept)
