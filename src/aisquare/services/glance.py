"""One local, read-only view of the fleet and its boards."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from aisquare.core import atomic
from aisquare.core.redaction import redact
from aisquare.core.store import ContextStore, store_session
from aisquare.core.workspace import active_project
from aisquare.models import FleetAgentStatus, RedactionLevel, TeamEvent, TeamTask
from aisquare.services import claude_accounts as accounts
from aisquare.services import fleet, needs, pending, project

Row = dict[str, Any]
_STAGE = re.compile(r"^\s*Stage:\s*(plan|challenge|build|test|review|fix)\s*\.?\s*$", re.I)
_TRANSITIONS = {
    "task_added": "todo",
    "task_released": "todo",
    "task_reopened": "todo",
    "task_claimed": "doing",
    "task_done": "done",
    "task_blocked": "blocked",
    "task_review": "review",
}
_NOTES = (*pending.NOTE_KINDS, "question")
_PAGE = 512


def _short(text: str) -> str:
    clean = redact(text, RedactionLevel.strict)
    return " ".join(re.sub(r"<@[UW][A-Z0-9]+>", "[person]", clean).split())[:120]


def _at(when: datetime | None) -> float | None:
    return when.timestamp() if when else None


def _stage(text: str) -> str | None:
    for line in reversed(text.splitlines()):
        if match := _STAGE.fullmatch(line):
            return match[1].lower()
    return None


def _history(store: ContextStore, pid: str) -> Iterable[TeamEvent]:
    cursor = 0
    while events := store.filtered_events(pid, since_seq=cursor, limit=_PAGE):
        yield from events
        cursor = events[-1].seq
        if len(events) < _PAGE:
            break


def _board(
    store: ContextStore, pid: str, tasks: list[TeamTask], statuses: list[FleetAgentStatus]
) -> tuple[dict[str, Row], dict[str, TeamEvent], dict[str, float]]:
    notes: dict[str, TeamEvent] = {}
    claims: dict[str, float] = {}
    stages = {t.id: _stage(t.detail or "") for t in tasks}
    starts: dict[str, tuple[str, float]] = {}
    for event in _history(store, pid):
        if event.session_id and event.kind in _NOTES:
            notes[event.session_id] = event
        key = event.task_id
        if key is None or key not in stages:
            continue
        if event.kind in _NOTES or event.kind in (
            "task_review",
            "task_blocked",
            "task_done",
            "task_reopened",
        ):
            stages[key] = _stage(event.text) or stages[key]
        if state := _TRANSITIONS.get(event.kind):
            if key not in starts or starts[key][0] != state:
                starts[key] = (state, event.created_at.timestamp())
            if event.kind == "task_claimed":
                claims[key] = event.created_at.timestamp()
            elif state == "todo":
                claims.pop(key, None)
    labels = {s.id: s.label or s.id[:8] for s in store.team_sessions(pid)}
    labels.update({r.agent.session_id: r.agent.label for r in statuses if r.agent.session_id})
    rows: dict[str, Row] = {}
    for task in tasks:
        title = _short(task.title)
        holder = task.claimed_by
        status, since = starts.get(task.id, ("todo", task.created_at.timestamp()))
        rows[task.id] = dict(
            project=pid,
            number=task.number,
            title=title,
            title_say=" ".join(title.split()[:5]),
            status=task.status,
            stage=stages[task.id],
            holder={"label": _short(labels.get(holder, holder[:8]))} if holder else None,
            status_since=since if status == task.status else None,
        )
    return rows, notes, claims


def _usage(now: datetime) -> Row:
    slots = accounts.list_accounts()
    since = now - timedelta(seconds=accounts.USAGE_MAX_AGE_SECONDS)
    readings = accounts._recorded_usage(
        slots, accounts._logins(slots, now, say=False), since=since, now=now
    )
    rows: list[Row] = []
    summary = accounts.fleet_headroom(slots, readings, now=now)
    for slot in slots:
        reading = readings.get(slot.slot)
        peak = reading.limiting if reading else None
        left = summary.left_by_slot.get(slot.slot)
        rows.append(
            dict(
                account=slot.slot,
                percent_left=left,
                limited=left <= 0 if left is not None else None,
                resets_at=_at(peak.resets_at) if peak else None,
            )
        )
    return dict(
        accounts=rows,
        percent_left=summary.percent_left,
        week_percent_left=summary.week_percent_left,
    )


def _agent(
    status: FleetAgentStatus,
    task: Row | None,
    claim: float | None,
    note: TeamEvent | None,
    usage: Row,
) -> Row:
    a = status.agent
    session = status.session
    since = a.paused_at if status.state == "paused" else a.ended_at
    if since is None and session:
        since = session.prompted_at if status.state == "working" else session.last_seen_at
    text = _short(note.text) if note else task["title"] if task else ""
    reset = session.limit_resets_at if session and status.state == "limited" else None
    return dict(
        project=a.project_id,
        label=_short(a.label),
        role=_short(a.role),
        state=status.state,
        state_since=_at(since),
        task=dict(number=task["number"], since=claim) if task else None,
        stage=task["stage"] if task else None,
        now=dict(text=text, say=" ".join(text.split()[:8])) if text else None,
        last_note=dict(at=_at(note.created_at), text=text) if note else None,
        account=a.account_slot,
        usage_left_pct=usage.get("percent_left"),
        resets_at=_at(reset) or usage.get("resets_at"),
    )


def _fleet_todo(
    pid: str, statuses: list[FleetAgentStatus], rows: dict[str, Row], now: datetime
) -> Iterable[Row]:
    found = needs.project_needs(statuses, now=now)
    for status in statuses:
        session = status.session
        if (
            status.state == "limited"
            and session
            and session.limit_resets_at
            and session.limit_resets_at > now
        ):
            found.append(needs.Need("limit", status.agent.label, status.agent.id, "At limit"))
    for need in found:
        row = rows.get(need.agent_id or "", {})
        kind = {needs.WAITING: "permission", "limit": "limit"}.get(need.kind, "stuck")
        yield dict(
            project=pid,
            id=f"{pid}:{need.agent_id or 'fleet'}:{need.kind}",
            kind=kind,
            group="now",
            who=_short(need.subject),
            what=_short(need.said),
            since=row.get("state_since"),
            task=(row.get("task") or {}).get("number"),
        )


def _waiting(now: datetime, boards: dict[str, dict[str, Row]]) -> Iterable[Row]:
    waiting = pending.list_local_waiting(notes=True, first_look=False, sources=None, now=now)
    for item in waiting.items:
        if item.project not in boards or item.audience == "team":
            continue
        kind = item.kind
        if kind in ("note", "result"):
            if re.search(r"\b(approve|approval)\b", item.text, re.I):
                kind = "approval"
            elif re.search(r"\breview\b", item.text, re.I):
                kind = "review"
        task = boards[item.project].get(item.task_id or "", {})
        yield dict(
            project=item.project,
            id=item.source.key,
            kind=kind,
            group=item.group,
            who=_short(item.asker),
            what=_short(item.text),
            since=_at(item.created),
            task=task.get("number"),
        )


def snapshot(*, now: datetime | None = None) -> Row:
    now = now or datetime.now(UTC)
    usage = _usage(now)
    slots = {r["account"]: r for r in usage["accounts"]}
    boards: dict[str, dict[str, Row]] = {}
    agents: list[Row] = []
    todo: list[Row] = []
    with store_session() as store:
        active = active_project(store).id
        projects = sorted(store.list_projects(), key=lambda p: p.id != active)
        listing = fleet.list_agents_many(fleet.read_listings(store, projects), read_only=True)
        if listing.errors:
            raise OSError("Could not read the fleet") from next(iter(listing.errors.values()))
        readers: dict[str, list[FleetAgentStatus]] = {}
        for group in listing.agents.values():
            for status in group:
                readers.setdefault(fleet.board_of_row(status.agent), []).append(status)
        held: dict[tuple[str, str], str] = {}
        notes: dict[str, TeamEvent] = {}
        claims: dict[str, float] = {}
        for p in projects:
            tasks = store.team_tasks(p.id)
            board, recent, started = _board(store, p.id, tasks, readers.get(p.id, []))
            boards[p.id] = board
            notes.update(recent)
            claims.update(started)
            for t in tasks:
                if t.claimed_by and t.status != "done":
                    held[p.id, t.claimed_by] = t.id
        for p in projects:
            statuses = listing.agents.get(p.id, [])
            rows: dict[str, Row] = {}
            for status in statuses:
                a = status.agent
                sid = a.session_id or ""
                board_id = fleet.board_of_row(a)
                key = held.get((board_id, sid), "")
                rows[a.id] = _agent(
                    status,
                    boards.get(board_id, {}).get(key),
                    claims.get(key),
                    notes.get(sid),
                    slots.get(a.account_slot, {}),
                )
            agents.extend(rows.values())
            todo.extend(_fleet_todo(p.id, statuses, rows, now))
    todo.extend(_waiting(now, boards))
    todo.sort(key=lambda r: (r["since"] is None, -(r["since"] or 0)))
    return dict(
        schema=1,
        at=now.timestamp(),
        writer="fleet glance",
        projects=[
            dict(project=p.id, name=_short(project.display_name(p)), active=p.id == active)
            for p in projects
        ],
        tasks=[row for board in boards.values() for row in board.values()],
        agents=agents,
        todo=todo,
        usage=usage,
    )


def document(*, write: bool) -> str:
    if not write:
        return json.dumps(snapshot(), allow_nan=False)
    with project.glance_target() as target:
        body = json.dumps(snapshot(), allow_nan=False)
        if not atomic.write_replacing(target, body + "\n", keep_mode=False, owner_only=True):
            raise OSError("Could not replace glance.json")
        return body
