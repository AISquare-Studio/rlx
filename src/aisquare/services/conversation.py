"""An agent's conversation, for another to read (MM1): ``rlx fleet conversation``.

A manager split off another gets a brief, and a link to the conversation it was split off for
what the brief does not say (MM0, 9). A transcript is megabytes of JSON, which no agent reads
whole, so the link is this command: the conversation as Remote's Transcript tab pages it, the
newest page first, each naming the one before it.

Read off the transcript the agent's own hook reported (its launch record's). Its board session's
column is read only for an agent whose tools run in no sandbox, which could write it. Every
string is redacted at ``[redaction] level`` before it is laid out, as a hand-off brief's are:
these are one agent's words on their way to another's provider.
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import NamedTuple

from aisquare.core import launch_seal
from aisquare.core.agent_adapters import recorded_adapter
from aisquare.core.config import load_config
from aisquare.core.store import AmbiguousIdError, ContextStore, store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamSession
from aisquare.services import handoff, transcript

LIMIT = 40
"""How many turns a page has unless asked otherwise: a page is read into an agent's context."""

WIDTH = 110
"""The columns a page is wrapped to."""


class NoConversation(LookupError):
    """There is no conversation to show; the message says why."""


class Kept(NamedTuple):
    """Where a session's conversation is kept."""

    agent: str | None
    """The adapter id of the agent whose transcript it is, as its row recorded it."""
    path: Path


class Conversation(NamedTuple):
    """One page of a conversation."""

    session_id: str
    label: str | None
    """The agent that had it, by its label."""
    page: transcript.Page


def kept(session: TeamSession, row: FleetAgent | None) -> Kept | None:
    """Where ``session``'s conversation is kept, which ``row`` runs or ran; ``None`` where
    nothing that may be believed says so, or there is no such file."""
    record = launch_seal.read(row.id) if row is not None else None
    adapter = recorded_adapter(session.agent)
    said: Kept | None = None
    if isinstance(record, launch_seal.LaunchRecord) and record.session is not None:
        facts = record.session
        if facts.id == session.id and facts.transcript:
            said = Kept(record.agent, Path(facts.transcript))
    if said is None and session.transcript_path and adapter is not None:
        if adapter.capabilities.sandboxes_tools:
            return None
        said = Kept(session.agent, Path(session.transcript_path))
    try:
        if (
            said is None
            or not said.path.is_absolute()
            or not stat.S_ISREG(said.path.stat().st_mode)
        ):
            return None
    except OSError:
        return None
    return said


def length(session: TeamSession, row: FleetAgent | None) -> int | None:
    """Where ``session``'s conversation ends now, for a link to it as it is (``before``)."""
    found = kept(session, row)
    try:
        return found.path.stat().st_size if found is not None else None
    except OSError:
        return None


def read_conversation(
    project: ProjectInfo, ref: str, *, before: int | None = None, limit: int = LIMIT
) -> Conversation:
    """The newest ``limit`` turns of the conversation ``ref`` names, or those before ``before``:
    an agent of ``project`` by its label, its newest first, or a session of it by its id or an
    id's start. :class:`NoConversation` where there is none to show."""
    with store_session() as store:
        session, row = _named(store, project, ref)
    found = kept(session, row)
    if found is None:
        raise NoConversation(f"no conversation of {ref} is kept here")
    level = load_config().redaction.level
    page = transcript.read_page(
        found.path,
        limit=limit,
        before=before,
        width=WIDTH,
        agent=found.agent,
        scrub=lambda entry: handoff.scrub_entry(entry, level),
    )
    return Conversation(session.id, row.label if row is not None else None, page)


def _named(
    store: ContextStore, project: ProjectInfo, ref: str
) -> tuple[TeamSession, FleetAgent | None]:
    row = store.fleet_agent_by_label(project.id, ref, live_only=False)
    if row is not None:
        session = store.get_session(row.session_id) if row.session_id else None
        if session is None:
            raise NoConversation(f"{ref} has had no conversation yet")
        return session, row
    try:
        found = store.get_session(ref)
    except AmbiguousIdError as exc:
        raise NoConversation(f"{ref!r} is the start of more than one session's id") from exc
    if found is None:
        raise NoConversation(f"no agent and no session here is called {ref!r}")
    session = found
    row = store.last_fleet_agent_for_session(session.id)
    if (row.project_id if row is not None else session.project_id) != project.id:
        raise NoConversation(f"session {ref} is another project's")
    return session, row
