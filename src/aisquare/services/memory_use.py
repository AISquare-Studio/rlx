"""What agents do with their own memory (MS1, #179): which facts they open and write.

Claude Code keeps facts per account and project, loads their index into every session and a
fact itself only when an agent opens it. The Stop hook records each opening and each write
(``memory_use``) from the transcript bytes it reads for the token usage, and ``rlx metrics
memory`` shows them beside the facts that are there. Nothing here reads a fact, and nothing
hides, moves or deletes one: the record is what a later release would decide that on.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from aisquare.core import claude_accounts as accounts_core
from aisquare.core.session_runs import SessionRuns
from aisquare.core.store import ContextStore, MemoryUse, store_session
from aisquare.core.usage import MemoryTouch
from aisquare.core.workspace import active_project
from aisquare.models import ProjectInfo


def uses_of(
    store: ContextStore,
    touches: Iterable[MemoryTouch],
    *,
    session_id: str,
    project_id: str,
    runs: SessionRuns | None,
    own: int | None,
    now: datetime,
) -> list[MemoryUse]:
    """``touches`` as rows for ``ContextStore.record_usage``: each with the session's role, the
    account it ran on at that moment, and the moment, never after ``now``. No query for a turn
    that touched no memory, which is nearly every turn.

    None, logged, for touches it cannot make rows of: the record of memory use never costs the
    usage record it is written with (MS1 round 2, reviewer-ms1's finding 3)."""
    try:
        touches = list(touches)
        if not touches:
            return []
        from aisquare.services import usage_stats  # lazy: it imports the module that calls this

        session = store.get_session(session_id)
        rows = []
        for fact, kind, stamp in touches:
            at = min(usage_stats._transcript_stamp(stamp) or now, now)
            slot = runs.slot_at(at, own) if runs is not None else own
            role = session.role if session is not None else None
            rows.append(MemoryUse(fact, kind, session_id, project_id, role, slot, at))
        return rows
    except Exception as exc:
        from aisquare.services import metrics  # lazy: it imports this module

        metrics.log_failure(f"memory use not recorded for {session_id}", exc)
        return []


class FactUse(BaseModel):
    """One fact that is there, and what was recorded of it."""

    fact: Path
    account_slot: int | None
    """Whose memory it is in; ``None`` for the one directory the accounts share."""
    opened: int = 0
    sessions: int = 0
    """The sessions that opened it and did not write it: use by another than its author."""
    last_opened: datetime | None = None
    last_edited: datetime
    """The file's own time, so an edit no hook saw counts too."""
    roles: list[str] = Field(default_factory=list)


class MemoryReport(BaseModel):
    """What ``rlx metrics memory`` shows."""

    since: datetime | None
    """The first use on record: before it, nothing was counted."""
    facts: list[FactUse]
    gone: int
    """Facts with a use on record whose file is no longer there."""


def report(project_id: str | None) -> MemoryReport:
    """Every fact in every account's memory of the project ``project_id`` (``None``: of every
    project), the most opened first, then the newest. The folders are listed and each file's
    time is asked; no fact is read."""
    with store_session() as store:
        uses = store.memory_uses()
        project = None
        if project_id is not None:
            project = store.get_project(project_id) or active_project(store)
    by_fact: dict[str, list[MemoryUse]] = {}
    for use in uses:
        by_fact.setdefault(_key(use.fact), []).append(use)
    facts: list[FactUse] = []
    for slot, folder in _folders(project):
        for file in sorted(folder.glob("*.md")):
            if file.name == "MEMORY.md":
                continue
            try:
                edited = datetime.fromtimestamp(file.stat().st_mtime, tz=UTC)
            except OSError:
                continue  # it went between the listing and here
            facts.append(_fact(file, slot, edited, by_fact.get(_key(file), [])))
    facts.sort(key=lambda fact: (-fact.opened, -fact.last_edited.timestamp(), str(fact.fact)))
    gone = sum(not Path(recorded[0].fact).exists() for recorded in by_fact.values())
    return MemoryReport(since=min((use.at for use in uses), default=None), facts=facts, gone=gone)


def _fact(file: Path, slot: int | None, edited: datetime, uses: list[MemoryUse]) -> FactUse:
    opened = [use for use in uses if use.kind == "open"]
    authors = {use.session_id for use in uses if use.kind == "edit"}
    return FactUse(
        fact=file,
        account_slot=slot,
        opened=len(opened),
        sessions=len({use.session_id for use in opened} - authors),
        last_opened=max((use.at for use in opened), default=None),
        last_edited=edited,
        roles=sorted({use.role for use in opened if use.role}),
    )


def _folders(project: ProjectInfo | None) -> list[tuple[int | None, Path]]:
    """Each memory folder there is, with the account it is in, of ``project`` or of them all."""
    from aisquare.services import claude_accounts as accounts_service

    found: list[tuple[int | None, Path]] = []
    for agent in accounts_core.account_agents():
        memory = accounts_core.kind(agent).memory
        if memory is None:
            continue
        key = memory.key(project.root) if project is not None else None
        for account in accounts_service.list_accounts():
            if account.agent == agent:
                places = memory.projects(account)
                found += [(account.slot, places[k]) for k in places if key in (None, k)]
        shared = accounts_service.shared_memory_root(agent)
        if shared.is_dir():
            found += [(None, d) for d in sorted(shared.iterdir()) if key in (None, d.name)]
    return found


def _key(fact: str | Path) -> str:
    """One spelling of a fact's path: a call may write it with the other system's slashes."""
    return os.path.normcase(str(Path(fact)))
