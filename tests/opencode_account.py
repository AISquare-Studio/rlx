"""An opencode account's folder as opencode 2.7.0 leaves it, with made-up sign-ins."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

#: ``.schema credential`` of a database opencode 2.7.0 made.
SCHEMA = """CREATE TABLE IF NOT EXISTS `credential` (
  `id` text PRIMARY KEY, `integration_id` text, `label` text NOT NULL, `value` text NOT NULL,
  `connector_id` text, `method_id` text, `active` integer,
  `time_created` integer NOT NULL, `time_updated` integer NOT NULL)"""
EMAIL = "person@example.test"


def key(secret: str = "made-up-key") -> dict[str, Any]:
    return {"type": "key", "key": secret}


def account(
    *, access: str = "made-up-access", expires: datetime | None = None, **metadata: object
) -> dict[str, Any]:
    """An OpenCode account's sign-in; ``expires``: long from now unless given."""
    ends = expires or datetime(2100, 1, 1, tzinfo=UTC)
    about = {
        "server": "https://opencode.ai/console",
        "accountID": "acc_1",
        "email": EMAIL,
        "orgID": "wrk_1",
        "orgName": "Test Org",
    }
    return {
        "type": "oauth",
        "methodID": "device",
        "access": access,
        "refresh": "made-up-refresh",
        "expires": int(ends.timestamp() * 1000),
        "metadata": {**about, **metadata},
    }


def ended() -> dict[str, Any]:
    """What is left of an account's sign-in OpenCode refused to renew."""
    return {**account(rejected=True), "access": "", "refresh": "", "expires": 0}


def sign_in(
    home: Path, integration: str, value: Mapping[str, Any], *, ident: str = "crd_1", at: int = 1
) -> None:
    """Sign ``home`` in, as opencode does: the last sign-in of an integration is the one in use."""
    home.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(home / "opencode.db")) as database, database:
        database.execute("PRAGMA journal_mode = WAL")
        database.execute(SCHEMA)
        database.execute(
            "UPDATE credential SET active = 0 WHERE integration_id = ?", (integration,)
        )
        database.execute(
            "INSERT OR REPLACE INTO credential VALUES (?, ?, 'default', ?, NULL, NULL, 1, ?, ?)",
            (ident, integration, json.dumps(value), at, at),
        )


def spent(home: Path, session: str, *lines: tuple[str, str, float]) -> None:
    """A session's journal: ``(type, timestamp, cost)`` a line, after the first."""
    (home / "journals").mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = [{"type": "open", "timestamp": "2026-12-01T00:00:00Z", "v": 1}]
    records += [
        {"type": kind, "timestamp": when, "cost": cost, "id": f"msg_{at}"}
        for at, (kind, when, cost) in enumerate(lines)
    ]
    text = "".join(json.dumps(record) + "\n" for record in records)
    (home / "journals" / f"{session}.jsonl").write_text(text, encoding="utf-8")
