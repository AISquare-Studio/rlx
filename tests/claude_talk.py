"""Claude Code's record of a prompt in its transcript, by whose it is: the shapes of 2.1.358,
measured on its own one-time schedule, on a finished background task's notice, on typing, and on
messages that were sent while a turn ran."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

By = Literal["typed", "queued", "schedule", "notice", "peer", "older"]
"""Who a prompt came from: a person at the box, one of theirs that waited for the turn before to
end (``queued``), Claude Code's own schedule (``/loop``, a cron),
its notice of a finished task, another session; or, ``older``, a version that does not say."""

_SAYS: dict[By, dict[str, Any]] = {
    "typed": {"origin": {"kind": "human"}, "promptSource": "typed", "turnOrigin": "human"},
    "queued": {"origin": {"kind": "human"}, "promptSource": "queued", "turnOrigin": "human"},
    "schedule": {
        "isMeta": True,
        "promptSource": "system",
        "scheduledTaskId": "f503fb3c",
        "turnOrigin": "scheduled",
        "wakeupText": "as_scheduled",
    },
    "notice": {
        "origin": {"kind": "task-notification"},
        "promptSource": "system",
        "turnOrigin": "task_notification",
    },
    "peer": {"origin": {"kind": "peer"}, "promptSource": "system", "turnOrigin": "peer"},
    "older": {},
}


def stamp(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def started(text: object, by: By, at: datetime) -> dict[str, Any]:
    """The prompt that began a turn."""
    message = {"role": "user", "content": text}
    return {"type": "user", "message": message, "timestamp": stamp(at), **_SAYS[by]}


def taken_in(text: str, by: By, at: datetime) -> dict[str, Any]:
    """One that a running turn took in."""
    taken: dict[str, Any] = {"type": "queued_command", "prompt": text, "commandMode": "prompt"}
    origin = _SAYS[by].get("origin")
    if origin is not None:
        taken["origin"] = origin
    return {"type": "attachment", "attachment": taken, "timestamp": stamp(at)}


def _queue(operation: str, text: str | None, at: datetime, **more: Any) -> dict[str, Any]:
    record = {"type": "queue-operation", "operation": operation, "timestamp": stamp(at), **more}
    return record if text is None else {**record, "content": text}


def waits(text: str | None, at: datetime) -> dict[str, Any]:
    """One was sent while a turn runs, and waits; now and then without its words."""
    return _queue("enqueue", text, at)


def leaves(text: str, at: datetime) -> dict[str, Any]:
    """The running turn takes it: written before :func:`taken_in`, and dated as it was read."""
    return _queue("remove", text, at, reason="absorbed_mid_turn", deliveryId="788ce001")


def next_up(at: datetime) -> dict[str, Any]:
    """The first that waits begins the next turn: written before :func:`started`."""
    return _queue("dequeue", None, at)


def taken_back(text: str, at: datetime) -> dict[str, Any]:
    """Its person took it back into the box, unread."""
    return _queue("popAll", text, at)


def ends(at: datetime) -> dict[str, Any]:
    """What it writes once a turn is over."""
    return {"type": "system", "subtype": "turn_duration", "durationMs": 9, "timestamp": stamp(at)}


def fires(text: str, at: datetime) -> dict[str, Any]:
    """What it writes as a schedule fires, before the prompt."""
    return {
        "type": "system",
        "subtype": "scheduled_task_fire",
        "content": "Running scheduled task",
        "prompt": text,
        "timestamp": stamp(at),
    }


def writes(file: Path, *records: dict[str, Any]) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(record) + "\n" for record in records)
