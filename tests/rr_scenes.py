"""Boards for the rail's tests, written into the test's own store. Made-up projects and people.

Not a test module: ``tests/test_rr_local.py`` and ``tests/test_ui_rr.py`` build their scenes
here, so both read the same store the same way.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aisquare.core.store import store_session
from aisquare.models import ProjectInfo, TaskStatus, TeamEvent, TeamSession, TeamTask

NOW = datetime.now(UTC).replace(microsecond=0)
_ids = itertools.count(1)


def project(name: str, *, pinned: datetime | None = None) -> str:
    """A project the person added now, named ``name``: its id. Added one after the other, they
    stand in that order."""
    root = Path("/tmp/rr-scenes") / name
    with store_session() as store:
        store.onboard_project(ProjectInfo(id=f"prj_{name}", root=root), explicit=True)
        if pinned is not None:
            store.update_project_layout(f"prj_{name}", pinned_at=pinned)
    return f"prj_{name}"


def agent(project_id: str, label: str, role: str = "coder") -> str:
    """An agent's session on ``project_id``'s board: its id."""
    session = TeamSession(
        id=f"ses_{label}_{next(_ids)}",
        project_id=project_id,
        role=role,
        label=label,
        started_at=NOW - timedelta(hours=1),
        last_seen_at=NOW,
    )
    with store_session() as store:
        store.upsert_session(session)
    return session.id


def task(project_id: str, title: str, *, status: TaskStatus = "doing") -> TeamTask:
    """A task on ``project_id``'s board, numbered by the store."""
    made = TeamTask(
        id=f"tsk_{next(_ids):06d}",
        project_id=project_id,
        key=f"key-{next(_ids)}",
        title=title,
        status=status,
        created_at=NOW - timedelta(hours=2),
        updated_at=NOW - timedelta(hours=2),
    )
    with store_session() as store:
        stored, _ = store.upsert_task(made)
    return stored


def line(
    project_id: str,
    text: str,
    *,
    kind: str = "note",
    to: str | None = None,
    by: str | None = None,
    task_id: str | None = None,
    at: datetime | None = None,
    meta: dict[str, object] | None = None,
    actor: str | None = None,
) -> TeamEvent:
    """One line on ``project_id``'s board, as the store keeps it."""
    event = TeamEvent(
        id=f"evt_{next(_ids):06d}",
        project_id=project_id,
        session_id=by,
        kind=kind,
        text=text,
        task_id=task_id,
        to_role=to,
        created_at=at or NOW,
        meta=meta,
        actor=actor,
    )
    with store_session() as store:
        return store.add_team_event(event)


def answer(project_id: str, question: TeamEvent, text: str = "Yes.") -> TeamEvent:
    """The line that ends ``question`` today: ``rlx pending close``'s, which names it."""
    return line(project_id, text, kind="note", meta={"pending": "close", "reply_to": question.id})
