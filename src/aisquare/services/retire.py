"""Retiring a merged task's agents (AR1).

An agent that has finished is parked (``services.autostop``): it stays in the list and wakes when
told, for the next round of its task. Once the task's work is merged no round comes, and its
coder, reviewer and tester sat there until a person asked for the list to be cleared.

**The one signal is a manager's or a person's word**, ``rlx task done <id> --merged``
(:func:`refuse_unless_its_to_say`). Nothing else says it surely. A pull request that is merged
does not: a task can have two, and its coder is at work on the other. A branch found inside
another remote branch does not either: a pull request stacked on another holds its commits, and
neither is merged. And a tester's ``task done`` comes before the merge.

**Whose agents** (:func:`_agents_on_merged`): those spawned for the task, those that held it, and
those that gave a verdict on it, which a reviewer with no task of its own does. Of those, one is
kept that is still needed (:func:`_still_needed_for`): it holds, was spawned for or judged another
task that is open, or a line addressed to it is unread.

**When.** The command retires those that are parked (:func:`retire_merged_agents`). One that still
runs is left to finish: the close leaves a mark (:data:`MERGED`), and the watcher's tick
(:func:`retire_waiting_agents`) takes it once auto-stop has parked it. A task that is reopened
takes the mark away.

Retired is what ``fleet stop`` of a parked agent does: its row ends, its transcript stays, its
worktree waits for ``fleet reap``, which keeps one that holds work found nowhere else. The
board's line names that work (:class:`Left`). With ``[fleet] auto_stop_finished`` off nothing is
retired, as nothing is parked.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from aisquare.core.config import load_config
from aisquare.core.store import FLEET_RETIRED_META, ContextStore, store_session
from aisquare.models import CLOSED_STATUSES, FleetAgent, TeamSession, TeamTask
from aisquare.services import autostop, managers

MERGED = "autostop:merged:"
"""The prefix of the store meta key of a task closed as merged whose agents have not all gone, by
task id: ``{"by", "agents"}``, who said so and the sessions still to retire."""

_HELD_KINDS = frozenset({"task_claimed", "task_review"})
_LINES = 200
"""How many of one session's newest lines on one task are read for what it did there."""


@dataclass(frozen=True)
class Left:
    """What a retired agent's worktree holds that is nowhere else, in reap's words."""

    label: str
    tree: Path
    why: str


@dataclass(frozen=True)
class Retirement:
    """What :func:`retire_merged_agents` did with the agents of one task."""

    task: TeamTask
    retired: tuple[str, ...] = ()
    left: tuple[Left, ...] = ()
    kept: tuple[tuple[str, str], ...] = ()
    """The parked ones still needed: the label, and for what."""
    running: tuple[str, ...] = ()
    """Those that have not finished: the watcher's tick retires them once they are parked."""
    off: bool = field(default=False)
    """``[fleet] auto_stop_finished`` is off: nothing is retired."""


def refuse_unless_its_to_say(store: ContextStore, session: TeamSession | None) -> None:
    """Raise :class:`managers.ManagersWord` unless ``session`` is a manager's or a person's:
    ``--merged`` ends agents, and a tester or a coder says done before the merge. An agent's
    session is one whatever became of its row: a parked tester's read as nobody's."""
    from aisquare.services import fleet
    from aisquare.services.team import base_role

    row = store.last_fleet_agent_for_session(session.id) if session is not None else None
    role = row.role if row is not None else session.role if session is not None else None
    says = base_role(role) == "manager" if role else fleet.from_the_owner()
    if not says:
        raise managers.ManagersWord(
            "only a manager or a person says that a task is merged, since that ends its agents: "
            "say done without --merged, or send it to review"
        )


def retirement_payload(done: Retirement) -> dict[str, object]:
    """``done`` for ``task done --merged --json``."""
    return {
        "agents": list(done.retired),
        "left_work": [
            {"label": each.label, "worktree": str(each.tree), "why": each.why} for each in done.left
        ],
        "kept": [{"label": label, "why": why} for label, why in done.kept],
        "still_running": list(done.running),
        "auto_stop_off": done.off,
    }


def note_merged(store: ContextStore, task: TeamTask, by: str | None) -> None:
    """Leave the mark that ``task``, just closed by the session ``by``, is merged, naming the
    agents on it now."""
    if not _retiring_is_on():
        return
    agents = [row.session_id for row in _agents_on_merged(store, task, by)]
    if agents:
        store.set_meta(f"{MERGED}{task.id}", json.dumps({"by": by or "user", "agents": agents}))


def still_parked(task: TeamTask, session_ref: str | None) -> list[str]:
    """The labels of the agents parked on ``task``, closed without ``--merged``, that it would
    have retired: for a caller who may say it, else none. Never raises: the close is done."""
    if not _retiring_is_on():
        return []
    from aisquare.services import fleet, team

    try:
        with store_session() as store:
            session = team._resolve_session(store, session_ref)
            refuse_unless_its_to_say(store, session)
            return [
                row.label
                for row in _agents_on_merged(
                    store, task, session.id if session is not None else None
                )
                if fleet.auto_parked(store, row) is not None
                and _still_needed_for(store, row, task) is None
            ]
    except Exception:
        return []


def still_parked_said(labels: Sequence[str]) -> str:
    """``labels`` (:func:`still_parked`) for who closed the task: a close that may have meant a
    merge."""
    if len(labels) == 1:
        return "1 agent of it is still parked; --merged retires it"
    return f"{len(labels)} agents of it are still parked; --merged retires them"


def retire_merged_agents(task: TeamTask) -> Retirement:
    """End the parked agents of ``task``, which :func:`note_merged` marked, and say it on its
    board in one line. Never raises: the task is closed either way."""
    if not _retiring_is_on():
        return Retirement(task, off=True)
    from aisquare.services import fleet

    retired: list[FleetAgent] = []
    kept: list[tuple[str, str]] = []
    running: list[str] = []
    waiting: list[str] = []
    by, sessions = _merged_mark_of(task.id)
    for session_id in sessions:
        try:
            with store_session() as store:
                row = store.last_fleet_agent_for_session(session_id)
                if row is None:
                    continue
                parked = fleet.auto_parked(store, row) is not None
                needed = _still_needed_for(store, row, task) if parked else None
                project = store.get_project(row.project_id)
            if project is None or (row.ended_at is not None and not parked):
                continue  # stopped, reaped or died since: nothing of it is in the list
            if not parked:
                running.append(row.label)
                waiting.append(session_id)
                continue
            if needed is not None:
                kept.append((row.label, needed))
                waiting.append(session_id)
                continue
            fleet.stop(
                project,
                row.label,
                agent_id=row.id,
                actor=by,
                reason=f"{_merged_task_name(task)} is merged",
                nudge=False,
                live_only=False,
            )
            retired.append(row)
        except Exception:  # woken, stopped or locked meanwhile: the next tick looks again
            waiting.append(session_id)
    with contextlib.suppress(Exception), store_session() as store:
        if waiting:
            mark = json.dumps({"by": by, "agents": waiting})
            store.set_meta(f"{MERGED}{task.id}", mark)
        else:
            store.delete_meta(f"{MERGED}{task.id}")
    left = tuple(found for row in retired if (found := _work_left_by(row)) is not None)
    if retired:
        _say_retired(task, [row.label for row in retired], left)
    return Retirement(task, tuple(row.label for row in retired), left, tuple(kept), tuple(running))


def retire_waiting_agents() -> list[Retirement]:
    """The watcher's tick: every task closed as merged some of whose agents are still there. One
    reopened since is not merged any more, and its mark goes."""
    if not _retiring_is_on():
        return []
    with store_session() as store:
        tasks = {key.removeprefix(MERGED): key for key in store.list_meta(MERGED)}
        due: list[TeamTask] = []
        for task_id, key in tasks.items():
            task = store.get_task(task_id)
            if task is None or task.status != "done":
                store.delete_meta(key)
            else:
                due.append(task)
    return [retire_merged_agents(task) for task in due]


def retirement_said(done: Retirement) -> list[str]:
    """``done`` for the person or manager who closed the task, a line each."""
    if done.off:
        return ["auto-stop is off: its agents stay until you stop them"]
    lines = []
    if done.retired:
        lines.append(f"retired {', '.join(done.retired)}: {_merged_task_name(done.task)} is merged")
    lines += [_work_left_said(left) for left in done.left]
    lines += [f"kept {label}: {why}" for label, why in done.kept]
    if done.running:
        lines.append(f"still running, retired once finished: {', '.join(done.running)}")
    return lines


def _retiring_is_on() -> bool:
    return load_config().fleet.auto_stop_finished


def merged_under(store: ContextStore, row: FleetAgent) -> str | None:
    """The task closed as merged while ``row`` ran, which it was spawned for or had claimed:
    ``autostop.finished`` takes it for handed off, where no row names it any more."""
    for key, raw in store.list_meta(MERGED).items():
        if row.session_id is None or row.session_id not in _read_merged_mark(raw)[1]:
            continue
        task = store.get_task(key.removeprefix(MERGED))
        if task is None or task.status not in CLOSED_STATUSES:
            continue
        if task.id == _spawned_for_closed(store, row) or _wrote_there(
            store, row, task, _HELD_KINDS
        ):
            return task.id
    return None


def _merged_task_name(task: TeamTask) -> str:
    return f"#{task.number}" if task.number is not None else task.id


def _merged_mark_of(task_id: str) -> tuple[str, list[str]]:
    with store_session() as store:
        return _read_merged_mark(store.get_meta(f"{MERGED}{task_id}"))


def _read_merged_mark(raw: str | None) -> tuple[str, list[str]]:
    """A mark: who said it, and the sessions still to retire; none for one that is torn."""
    try:
        mark = json.loads(raw) if raw is not None else {}
        return str(mark.get("by") or "user"), [str(each) for each in mark.get("agents") or ()]
    except (ValueError, AttributeError, TypeError):
        return "user", []


def _agents_on_merged(store: ContextStore, task: TeamTask, by: str | None) -> list[FleetAgent]:
    """The agents that work on ``task``, running or parked: spawned for it, or by what they did
    there. A running one's row no longer names a task that has closed; the close kept that. Of a
    project's several managers, ``by`` ends its own agents alone, as any of its commands does
    (:func:`managers.own_agents`)."""
    from aisquare.services import fleet

    only = managers.own_agents(store, by)
    found = {}
    for row in [*store.live_fleet_agents(), *fleet.parked_rows(store)]:
        if row.session_id is None or fleet.board_of_row(row) != task.project_id:
            continue
        if autostop.never_stopped(row) or (only is not None and not only.has(row)):
            continue
        park = fleet.auto_parked(store, row) or {}
        spawned = task.id in (row.task_id, _spawned_for_closed(store, row))
        kinds = _HELD_KINDS | autostop.VERDICT_KINDS
        if spawned or task.id in (park.get("tasks") or ()) or _wrote_there(store, row, task, kinds):
            found[row.id] = row
    return list(found.values())


def _spawned_for_closed(store: ContextStore, row: FleetAgent) -> str | None:
    """The task that closed while ``row``, which was spawned for it, ran."""
    raw = store.get_meta(f"{FLEET_RETIRED_META}{row.id}")
    try:
        return str(json.loads(raw)["task"]) if raw is not None else None
    except (ValueError, KeyError, TypeError):
        return None


def _wrote_there(
    store: ContextStore, row: FleetAgent, task: TeamTask, kinds: Collection[str]
) -> bool:
    lines = store.filtered_events(
        task.project_id, session_id=row.session_id, task_id=task.id, limit=_LINES
    )
    return any(line.kind in kinds for line in lines)


def _still_needed_for(store: ContextStore, row: FleetAgent, merged: TeamTask) -> str | None:
    """What the parked ``row`` is still needed for, or ``None``."""
    from aisquare.services import fleet

    park = fleet.auto_parked(store, row) or {}
    for task in store.team_tasks(merged.project_id):
        if task.id == merged.id or task.status in CLOSED_STATUSES:
            continue
        holds = task.claimed_by == row.session_id or task.id in (park.get("tasks") or ())
        if (
            holds
            or task.id == row.task_id
            or _wrote_there(store, row, task, autostop.VERDICT_KINDS)
        ):
            return f"{_merged_task_name(task)} is still open"
    return autostop.waiting_for(store, row)


def _work_left_by(row: FleetAgent) -> Left | None:
    """What reap would keep ``row``'s worktree for, or ``None``."""
    from aisquare.services import fleet

    if not row.worktree:
        return None
    try:
        with store_session() as store:
            project = store.get_project(row.project_id)
        why = fleet.kept_for(project.root, row.cwd) if project is not None else None
    except Exception:
        why = "what is in it could not be read"
    return Left(row.label, row.cwd, why) if why is not None else None


def _work_left_said(left: Left) -> str:
    return f"{left.label} left work in its worktree, which stays: {left.why} ({left.tree})"


def _say_retired(task: TeamTask, labels: Sequence[str], left: Sequence[Left]) -> None:
    """One line on the task's board. The watcher's kind, addressed to nobody: news that wakes no
    one, where a note to nobody is what everyone is told, and one to the manager with no session
    is the person's answer to it."""
    from aisquare.services import team

    count = f"{len(labels)} agent{'s' if len(labels) != 1 else ''}"
    text = f"{_merged_task_name(task)} is merged: retired its {count}, {', '.join(labels)}"
    text += "".join(f". {_work_left_said(each)}" for each in left)
    with contextlib.suppress(Exception), store_session() as store:
        team._emit(
            store,
            task.project_id,
            "watch",
            text,
            task_id=task.id,
            meta={"urgent": False, "at": datetime.now(UTC).isoformat(timespec="seconds")},
            manager=task.manager,
        )
