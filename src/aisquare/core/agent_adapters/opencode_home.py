"""An opencode account's folder: the variables that name it, and the sign-ins in it (2.7.0).

opencode keeps its sign-ins as rows of its database (``credential``: ``core/src/credential/
sql.ts``), one of them in use for each integration. An integration is what a sign-in is for: an
OpenCode account (``opencode``), or a model provider's API key by the provider's name
(``anthropic``, ``openrouter``). A row's value is one of three:

- ``{type: "oauth", access, refresh, expires, metadata}``, an OpenCode account's: ``metadata`` names
  the person and the organisation. opencode renews it in any command of its own, in the same row;
  one it could not renew stays, emptied, with ``metadata.rejected``.
- ``{type: "key", key}``, an API key.
- ``{type: "external"}``, a sign-in another program holds.

The database is only ever read here, and no key or token leaves this module but to the provider it
is for (:mod:`aisquare.core.agent_adapters.opencode_accounts`).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from aisquare.core.claude_accounts import LoginUnreadable

AGENT = "opencode"
HOME_VAR = "OPENCODE_CONFIG_DIR"
DATABASE = "opencode.db"
HOME_PATHS: Mapping[str, str] = MappingProxyType(
    {"OPENCODE_DB": DATABASE, "XDG_DATA_HOME": "data", "XDG_STATE_HOME": "state"}
)
"""An account's further variables, each with its place in the account's folder. Its database
holds its sign-ins and its sessions; without a data folder of its own a new account takes over the
sign-ins of an older opencode, and without a state folder what rlx sends lands in the person's
prompt history (2.7.0, seen)."""
PLAIN_VARS: Mapping[str, str] = MappingProxyType(
    {name: f"AISQUARE_PLAIN_{name}" for name in (HOME_VAR, *HOME_PATHS)}
)
"""Where a launch onto an account keeps the person's own value of each of those variables, which
the agent's shell is given back."""
JOURNALS = "journals"
"""An account's folder of what its sessions said and used, one file a session (``journal.js``)."""

OPENCODE = "opencode"
"""The integration of an OpenCode account, and of a service account's key."""
BUSY_SECONDS = 1.0
"""How long a read waits for opencode to finish a write."""

Kind = Literal["oauth", "key", "external"]
_READ = (
    "SELECT id, integration_id, value, time_created FROM credential "
    "WHERE integration_id IS NOT NULL ORDER BY active, time_created, id"
)
"""In opencode's own order: an integration's sign-in in use is its last row."""


@dataclass(frozen=True)
class Login:
    """One sign-in, its secret never shown (``repr``) or said."""

    id: str
    integration: str
    kind: Kind
    created: int
    secret: str | None = field(repr=False)
    """The access token, or the key; ``None`` where there is none to send."""
    renewable: bool
    expires_at: datetime | None
    rejected: bool
    """opencode was refused when it renewed this one: only a new sign-in brings it back."""
    server: str | None = None
    """The OpenCode Console signed in to, where it is not the public one."""
    person: str | None = None
    email: str | None = None
    org_id: str | None = None
    org: str | None = None

    @property
    def usable(self) -> bool:
        if self.kind == "external":
            return True
        return not self.rejected and (bool(self.secret) or self.renewable)

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and self.expires_at <= now

    @property
    def fingerprint(self) -> str:
        """Which sign-in this is, by a digest: the same after opencode renewed it, which it does
        as a new sign-in's window opens over it (2.7.0, seen)."""
        return hashlib.sha256(self.id.encode("utf-8")).hexdigest()


def plain_databases(shell: Mapping[str, str | None]) -> tuple[Path, ...]:
    """Where the opencode a person starts themselves keeps its sign-ins, by the variables of their
    own ``shell``: opencode names the file by its release channel."""
    held = Path(shell.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / AGENT
    named = Path(shell.get("OPENCODE_DB") or DATABASE)
    return (held / "*.db", *((named,) if named.is_absolute() else ()))


def _said(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _expiry(raw: object) -> datetime | None:
    """``expires`` in milliseconds; ``0`` for one with no end."""
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw / 1000, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _login(row: tuple[Any, ...]) -> Login | None:
    ident, integration, raw, created = row
    value = json.loads(raw)
    kind = value.get("type")
    if kind not in ("oauth", "key", "external"):
        return None  # a later opencode's: nothing rlx can say of it
    about = value.get("metadata")
    about = about if isinstance(about, dict) else {}
    return Login(
        id=str(ident),
        integration=str(integration),
        kind=kind,
        created=int(created or 0),
        secret=_said(value.get("access" if kind == "oauth" else "key")),
        renewable=_said(value.get("refresh")) is not None,
        expires_at=_expiry(value.get("expires")) if kind == "oauth" else None,
        rejected=about.get("rejected") is True,
        server=_said(about.get("server")),
        person=_said(about.get("accountID")),
        email=_said(about.get("email")),
        org_id=_said(about.get("orgID")),
        org=_said(about.get("orgName")),
    )


def read_logins(home: Path) -> tuple[Login, ...]:
    """The sign-ins in use in the account's folder ``home``, one an integration, the newest
    first. ``LoginUnreadable`` for a database that would not say."""
    database = home / DATABASE
    if not database.is_file():
        return ()
    try:
        uri = f"{database.absolute().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=BUSY_SECONDS)) as reading:
            rows = reading.execute(_READ).fetchall()
        found = {login.integration: login for login in map(_login, rows) if login is not None}
    except sqlite3.Error as exc:
        if "no such table" in str(exc):
            return ()  # opencode is only just making it
        raise LoginUnreadable(f"its {DATABASE} cannot be read ({exc})") from exc
    except (AttributeError, TypeError, ValueError) as exc:
        raise LoginUnreadable(
            f"its {DATABASE} holds a sign-in rlx cannot read ({type(exc).__name__})"
        ) from exc
    return tuple(sorted(found.values(), key=lambda login: login.created, reverse=True))


def current(home: Path) -> Login | None:
    """The account's sign-in: the newest, where a person signed in to several by hand."""
    return next(iter(read_logins(home)), None)
