"""Claude Code's record of a prompt in its transcript, by whose it is: the shapes of 2.1.358,
measured on its own one-time schedule, on a finished background task's notice and on typing."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

By = Literal["typed", "schedule", "notice", "peer", "older"]
"""Who a prompt came from: a person at the box, Claude Code's own schedule (``/loop``, a cron),
its notice of a finished task, another session; or, ``older``, a version that does not say."""

_SAYS: dict[By, dict[str, Any]] = {
    "typed": {"origin": {"kind": "human"}, "promptSource": "typed", "turnOrigin": "human"},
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
