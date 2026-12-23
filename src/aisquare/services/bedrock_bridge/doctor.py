"""The doctor's row for an Amazon Ergo slot's bridge: running or not, its port, and the last
error Bedrock answered with. Never the key or the token.

A stopped bridge is no problem: it ends when idle and starts with the slot's next agent (or
Claude Code's next key-helper call). The row fails only where a person must act: Bedrock
refused the slot's key or its permissions (the re-key or IAM words the bridge sent) and has
not answered well since, or a bridge is alive and does not answer.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from aisquare.services.bedrock_bridge import converse, lifecycle, slot_files

NAME: Final = "ergo-bridge-slot-{slot}"
UNRESPONSIVE_FIX: Final = (
    "stop the slot's agents and start them again: rlx starts a new bridge for the slot"
)
FULL_WORDS: Final = (
    "turned connections away with a 503, which Claude Code retries only for a few seconds: "
    "a turn sent then may have stopped with a capacity error, and sending it again goes on"
)
"""What a full bridge did, after when (``State.full_at``): a turned-away session gives up after
a few seconds ("The API is at capacity", reviewer-eg1 round 6), so the row never says the
503 is retried as if nothing was lost."""


@dataclass(frozen=True)
class Row:
    name: str
    ok: bool
    detail: str
    fix: str | None = None


def has_bridge(config_dir: Path) -> bool:
    """Whether the slot has had a bridge (its config is there): an Amazon Ergo slot that has
    launched at least once."""
    return (slot_files.folder(config_dir) / slot_files.CONFIG).is_file()


def _when(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(moment))


def _fix_for(last_error: str) -> str | None:
    """The fix a person must make for Bedrock's last error: another key, or the key's IAM
    permissions, read from the words the bridge sent Claude Code (a 400 since round 3; a
    401 or 403 before)."""
    if converse.REKEY in last_error or last_error.startswith("401"):
        return converse.REKEY
    if converse.IAM in last_error or last_error.startswith("403"):
        return converse.IAM
    return None


def row(config_dir: Path, slot: int | None) -> Row | None:
    """The slot's row, or ``None`` for a slot that has had no bridge."""
    if not has_bridge(config_dir):
        return None
    found = lifecycle.status(config_dir)
    config = slot_files.read_config(config_dir)
    where = f" · {config.profile} in {config.region}" if config is not None else ""
    head = f"slot {slot if slot is not None else '?'} · Amazon Ergo bridge{where}: "
    if found.state == "running":
        said = f"running on 127.0.0.1:{found.port} (pid {found.pid})"
    elif found.state == "unresponsive":
        said = f"alive (pid {found.pid}) but not answering on 127.0.0.1:{found.port}"
    else:
        kept = f" on port {found.port}" if found.port else ""
        said = f"stopped; it starts{kept} with the slot's next agent"
    ok = found.state != "unresponsive"
    fix: str | None = UNRESPONSIVE_FIX if not ok else None
    if found.full_at is not None:  # retried for a few seconds only, then the turn stops
        said += f"; it was full {_when(found.full_at)} and {FULL_WORDS}"
    if found.last_error and found.last_error_at is not None:
        since = found.last_ok_at is not None and found.last_ok_at >= found.last_error_at
        said += f"; last Bedrock error {_when(found.last_error_at)}: {found.last_error}"
        if since:
            said += " (it has answered well since)"
        elif (person := _fix_for(found.last_error)) is not None:
            ok, fix = False, person
    return Row(NAME.format(slot=slot if slot is not None else "unknown"), ok, head + said, fix)
