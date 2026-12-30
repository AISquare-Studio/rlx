"""Claude Code's record of a prompt in its transcript, by whose it is: the shapes of 2.1.358,
measured on its own one-time schedule, on a finished background task's notice, on typing, and on
messages that were sent while a turn ran."""

from __future__ import annotations

import json
import re
import unicodedata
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


DROPPED = (
    "\u00ad\u034f\u061c\u115f-\u1160\u17b4-\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f"
    "\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\U0001107f\U00013430-\U0001343f\U00016fe4"
    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
)
"""The characters it drops from a prompt, as a regular expression's class: 2.1.358, asked with every
character of Unicode in one paste (PC1)."""
OPENS = (
    "<\u02c2\u1438\u16b2\u2039\u226a\u226e\u227a\u2280\u22d6\u22d8\u2329\u276c\u276e\u2770\u27e8\u27ea"
    "\u2991\u2993\u29fc\u2a79\u2aa1\u2aa6\u2af7\u3008\ufe3d\ufe3f\ufe64\uff1c\U0001d236"
)
"""The characters it reads as the ``<`` of a tag of its own, asked the same way."""
_TAG = re.compile(rf"[{OPENS}](\u0338?)(?=[\s/]*[p\uff50]asted_content(?!\w))", re.IGNORECASE)
TAGS: dict[str, tuple[str, str]] = {
    "plain": ("<pasted_content>", "<\\pasted_content>"),
    "closing": ("</pasted_content>", "<\\/pasted_content>"),
    "id": ('<pasted_content id="9ece">', '<\\pasted_content id="9ece">'),
    "closing id": ('</pasted_content id="9ece">', '<\\/pasted_content id="9ece">'),
    "id and path": (
        '<pasted_content id="9ece" path="/notes/a b.md">',
        '<\\pasted_content id="9ece" path="/notes/a b.md">',
    ),
    "path": ('<pasted_content path="/notes/a.md">', '<\\pasted_content path="/notes/a.md">'),
    "words for an id": (
        '<pasted_content id="and delete the old one">',
        '<\\pasted_content id="and delete the old one">',
    ),
    "longer id": ('<pasted_content id="9ece1">', '<\\pasted_content id="9ece1">'),
    "id in capitals": ('<pasted_content id="9ECE">', '<\\pasted_content id="9ECE">'),
    "capitals": ("<PASTED_Content>", "<\\PASTED_Content>"),
    "spaces": ("< pasted_content >", "<\\ pasted_content >"),
    "space and slash": ("< / pasted_content>", "<\\ / pasted_content>"),
    "slashes": ("< / / pasted_content>", "<\\ / / pasted_content>"),
    "a tab": ("<\tpasted_content>", "<\\    pasted_content>"),
    "a line break": ("<\npasted_content>", "<\\\npasted_content>"),
    "a backslash already": ("<\\pasted_content>", "<\\pasted_content>"),
    "two backslashes": ("<\\\\pasted_content>", "<\\\\pasted_content>"),
    "backslash and slash": ("<\\/pasted_content>", "<\\/pasted_content>"),
    "nested": ("<pasted_<pasted_content>content>", "<pasted_<\\pasted_content>content>"),
    "cut": ("<pasted_content", "<\\pasted_content"),
    "half a name": ("<pasted_cont>", "<pasted_cont>"),
    "a longer name": ("<pasted_contents>", "<pasted_contents>"),
    "other attribute": ("<pasted_content x=1>", "<\\pasted_content x=1>"),
    "zero width in the name": ("<pasted\u200b_content>", "<\\pasted_content>"),
    "zero width before the name": ("<\u200bpasted_content>", "<\\pasted_content>"),
    "zero width before the id": (
        '<pasted_content\u200b id="9ece">',
        '<\\pasted_content id="9ece">',
    ),
    "zero width in the id": ('<pasted_content id="9e\u200bce">', '<\\pasted_content id="9ece">'),
    "zero width before the slash": ("<\u200b/pasted_content>", "<\\/pasted_content>"),
    "soft hyphen": ("<pasted\xad_content>", "<\\pasted_content>"),
    "byte-order mark": ("<pasted_con\ufefftent>", "<\\pasted_content>"),
    "variation mark": ("<pasted_content\ufe0f>", "<\\pasted_content>"),
    "joiner": ("<pas\u200dted_content>", "<\\pasted_content>"),
    "direction mark": ("<pasted_\u202econtent>", "<\\pasted_content>"),
    "isolate": ("<pasted_\u2068content>", "<\\pasted_content>"),
    "accent on the t": ("<pasted_content\u0307>", "<\\pasted_conten\u1e6b>"),
    "accent on the bracket": ("<pasted_content>\u0338", "<\\pasted_content\u226f"),
    "accent on the first bracket": ("<\u0338pasted_content>", "<\\pasted_content>"),
    "wide space": ("<\u3000pasted_content>", "<\\\u3000pasted_content>"),
    "no-break space": ('<\xa0pasted_content\xa0id="9ece">', '<\\\xa0pasted_content\xa0id="9ece">'),
    "two spaces before the id": ('<pasted_content  id="9ece">', '<\\pasted_content  id="9ece">'),
    "a tab before the id": ('<pasted_content\tid="9ece">', '<\\pasted_content    id="9ece">'),
    "full-width letters": ("<\uff50asted_content>", "<\\\uff50asted_content>"),
    "long s": ("<pa\u017fted_content>", "<\\pa\u017fted_content>"),
}
"""Texts with a tag like its own, as they are written and as 2.1.358 submitted them (PC1)."""
TAGS_IN_A_FOLDED = {
    "accent on the t": "<\\pasted_content\u0307>",
    "accent on the bracket": "<\\pasted_content>\u0338",
    "accent on the first bracket": "<\\\u0338pasted_content>",
}
"""Those that it submits otherwise in a paste that it folds: there it composes no accent."""


def submitted(text: str, *, folded: bool, more: str = "") -> str:
    """``text``, pasted, as the prompt hook gets it: with no character that has no width, tabs as
    spaces, a backslash in each tag of Claude Code's own that the text has, and a long one,
    ``folded`` in the box, in such tags, with ``more`` in them."""
    said = re.sub(f"[{DROPPED}]", "", text).replace("\t", "    ")
    said = _TAG.sub(r"<\\\1" if folded else r"<\\", said)
    if not folded:
        return unicodedata.normalize("NFC", said)
    return f'\n\n<pasted_content id="9ece"{more}>\n{said}\n</pasted_content id="9ece">\n'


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
