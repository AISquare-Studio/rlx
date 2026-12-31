"""Kimi Code CLI's account slots (#111, KB2): each slot is its own ``KIMI_CODE_HOME``.

Measured on Kimi Code 2.9.0 (its bundle, ``dist/main.mjs``, and a real ``kimi`` under tmux in
a throwaway home):

- **Sign-in** is ``kimi login``: the RFC 8628 device-code flow. It prints the verification URL
  and a one-time code to stderr, tries to open a browser (a failure is ignored), polls, and
  exits 0 once the person approved it on any device. With no ``--region`` it signs in to the
  region the home's ``region`` marker names (``global`` or ``mainland-cn``, the file's whole
  text), which ``accounts add --agent kimi --region`` writes into a new slot
  (:func:`write_region`; Kimi's own default is guessed from the time zone).
- **The login** is ``config.toml``'s ``[providers."managed:kimi-code"]`` (``base_url``, the
  API base ``…/coding/v1``, and ``oauth.key``, ``oauth/kimi-code`` unless an override made
  another) and the credential that key names, ``credentials/<name>.json`` (0600):
  ``{access_token, refresh_token, expires_at, scope, token_type, expires_in,
  revoked_reason_code?}``. Kimi renews the access token in every process of its own, under
  its own lock, and writes the file anew each time.
- **Who is signed in** is only Kimi's to say: ``GET {base}/me`` with the access token
  (``user_id``, ``email``, ``nickname``, ``user_level_name``…). A usage read, and a sign-in that
  landed, ask it when the login changed or a day went by and keep, in the slot's
  :data:`PROFILE_FILE` (0600), the name the Accounts page shows (the email, else the nickname)
  and the plan tier, for display alone (decision 104, as a Claude Code slot's email): never the
  id, a token or anything else ``/me`` says (:class:`KimiProfile`).
- **Usage** is ``GET {base}/usages``, the answer Route A's Kimi-backed slots read
  (``claude_kimi.usage_from``): a refused login is ``token_rejected``.
- **The workspace** a login is on (#5): a Kimi Code sign-in is scoped to one workspace, the
  account's personal one or a Kimi Business one it is a member of. ``GET {base}/workspaces``
  lists them (``{"workspaces": [{"type", "business": {"id", "name", "status"}, "current",
  "roles"}]}``, the answer Kimi Code's own ``parseManagedWorkspacesPayload`` reads), ``current``
  marking the one the token is for. The switch is Kimi Code CLI's alone: its ``/workspace``
  slash command, in a session, trades the refresh token for the chosen workspace's at Kimi's
  token endpoint and writes the credential file anew. rlx never calls that endpoint: it opens
  Kimi Code in the home for the person (``accounts workspace``) and reads the workspace again
  after. The profile keeps every workspace's kind, name and whether it is current or disabled,
  for display; never a business id.
- **No Kimi Code** (:func:`no_kimi_code`): a login Kimi answered ``403`` "does not have access
  to Kimi Code" in a session (:func:`note_turn`, the words ``claude_kimi`` reads for a
  Kimi-backed slot), or one on its personal workspace whose plan is Free. Its fix is the switch
  when a Business workspace is listed, else the plan. ``/me``'s tier on a Business workspace
  decides nothing: it is not proven to name the seat (board seq 16546).
- **Folder trust** is ``workspace-trust/wd_<slug>_<sha256(root)[:12]>``, a JSON document
  ``{"root", "trustedAt"}`` per trusted root: the folder Kimi was started in, or the top of
  the git repository it is in (:class:`KimiFolderTrust`).

No refresh is run by rlx (:meth:`KimiAccounts.refresh_args`): ``kimi login`` over a login Kimi
refuses falls back to a device sign-in that opens a browser, which a quiet background refresh
must never do. An expired access token reads ``token_expired``, whose fix is a session on the
slot (Kimi renews it there) or Log in.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import tomllib
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from aisquare.core import atomic, paths
from aisquare.core.claude_accounts import FailedTurn, LimitNotice, LoginUnreadable
from aisquare.core.claude_sharing import SharingError, TrustScope
from aisquare.models import (
    ClaudeAccount,
    ClaudeIdentity,
    ClaudeUsage,
    PlanRefusal,
    SignIn,
    UsageCause,
)

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.types import (
        AgentStart,
        ProjectAnswers,
        SharedMemory,
        SharePart,
        SlotProfile,
        UsageFetch,
    )

AGENT = "kimi"
HOME_VAR = "KIMI_CODE_HOME"
"""The variable that moves every file Kimi keeps, its login among them, to another folder."""
HOME_DIR = ".kimi-code"
"""Its home with no variable set: ``~/.kimi-code``."""
PLAIN_VARS: Mapping[str, str] = MappingProxyType({HOME_VAR: "AISQUARE_PLAIN_KIMI_CODE_HOME"})
"""Where a launch onto a managed Kimi slot keeps the shell's own ``KIMI_CODE_HOME``."""
PLAIN_SLOT = -3
"""The plain ``kimi``'s reserved number, the owner's own ``~/.kimi-code``: below every managed
slot of any agent (Claude Code's plain is 1, Codex's 0; the suite's fakes hold -1 and -2)."""
SIGN_IN_ARGS = ("login",)
"""``kimi login``: its device-code sign-in, in the region the slot's marker names."""

REGION_MARKER = "region"
"""The file in a home whose text names the region a bare ``kimi login`` signs in to."""
KIMI_REGIONS: Mapping[str, str] = MappingProxyType({"global": "global", "china": "mainland-cn"})
"""rlx's region names (``claude_provider.REGIONS``) as Kimi Code CLI spells them."""

PROVIDER = "managed:kimi-code"
"""The ``config.toml`` provider a Kimi Code sign-in writes."""
DEFAULT_CREDENTIAL = "kimi-code"
_OAUTH_PREFIX = "oauth/"
_CREDENTIAL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
"""A credential's name as a file name of ``credentials/``: never a path or a dot file."""

ME_PATH = "/me"
"""Under the API base: who the login is. Fold onto ``claude_kimi.ME_PATH`` when #849 lands."""
WORKSPACES_PATH = "/workspaces"
"""Under the API base: the workspaces the login may be on, and the one it is on."""
FREE_LEVEL = 10
"""``/me``'s ``user_level`` for the Free plan (``user_level_name`` ``Free``, measured
2026-12-13): no Kimi Code on a personal workspace."""
_NO_KIMI_CODE = re.compile(r"\bdoes\s+not\s+have\s+access\s+to\s+kimi\s+code\b", re.IGNORECASE)
"""Kimi's words for a plan without Kimi Code, measured 2026-12-13 on both of its protocols: "Your
current subscription does not have access to Kimi Code right now. …" (``claude_kimi``'s
``plan_refused`` on main's line, #958, matches the same words: fold onto it when it lands)."""
UNNAMED_WORKSPACE = "Not set"
"""A Business workspace with a blank name, as Kimi Code names it
(``formatBusinessWorkspaceName``)."""
PERSONAL = "Personal"
"""How a listing names a login's personal workspace."""
PROFILE_FILE = ".aisquare-kimi-profile.json"
"""In the slot's home: what ``/me`` said of the login (:class:`Profile`), and for which login
(:meth:`KimiAccounts.login_fingerprint`). Never a token."""
PROFILE_MAX_AGE = timedelta(days=1)
"""How long a profile stands before a usage read asks ``/me`` again for the same login."""
_TIER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .+-]{0,23}")
"""A plan tier as the plan cell shows it (``Ultra``, ``Allegretto``): a word or two."""
_SHOWN_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,128}")
"""A name the Accounts page may show: one line of printable text."""

PENDING_IDENTITY = "Kimi Code account"
"""What a signed-in slot is called until a usage read asked ``/me`` who it is."""
LOGIN_REFUSED = "Kimi refused the slot's sign-in"
QUOTA_ERROR = "APIProviderQuotaExhaustedError"
"""The error Kimi Code names a quota it ran out of (``turn.ended``'s ``error.name``, a
``StopFailure``'s ``error_type``): a usage limit, never retried. ``APIProviderRateLimitError``
is a throttle it retries itself."""


def _string(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _read_bytes(path: Path) -> bytes | None:
    """The file's bytes; ``None`` when there is none. ``LoginUnreadable`` when it cannot be read."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise LoginUnreadable(f"its {path.name} cannot be read ({exc.strerror or exc})") from exc


def _json(raw: bytes | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# --- the login -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Provider:
    """The home's Kimi Code provider as ``config.toml`` names it."""

    api: str | None
    """Its API base (``https://api.kimi.ai/coding/v1``) when it is Kimi's; ``None`` when no
    sign-in wrote one, or it names a host that is not Kimi's (nothing of the login goes
    there)."""
    credential: str
    """The credential file's name under ``credentials/``, without ``.json``."""


def region(home: Path) -> str:
    """The rlx region (``global``, ``china``) the home's marker names; ``global`` without one."""
    try:
        said = (home / REGION_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return "global"
    return next((ours for ours, theirs in KIMI_REGIONS.items() if theirs == said), "global")


def write_region(home: Path, chosen: str) -> None:
    """Name ``chosen`` (``global``, ``china``) as the region a bare ``kimi login`` in ``home``
    signs in to: Kimi's own marker, the whole text of :data:`REGION_MARKER`. ``ValueError``
    for a region it has not; ``OSError`` when the home cannot be written."""
    if chosen not in KIMI_REGIONS:
        raise ValueError(f"no Kimi Code region {chosen!r}: {', '.join(KIMI_REGIONS)}")
    home.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(home / REGION_MARKER, KIMI_REGIONS[chosen] + "\n", owner_only=True)


def provider(home: Path) -> Provider:
    """The home's provider (:class:`Provider`): ``config.toml``'s ``managed:kimi-code`` when it
    can be read, else the region's own base and the default credential."""
    from aisquare.core.agent_adapters import claude_provider

    data: dict[str, Any] = {}
    with suppress(OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        data = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    providers = data.get("providers")
    entry = providers.get(PROVIDER) if isinstance(providers, dict) else None
    entry = entry if isinstance(entry, dict) else {}
    oauth = entry.get("oauth")
    key = _string(oauth.get("key")) if isinstance(oauth, dict) else None
    name = key.removeprefix(_OAUTH_PREFIX) if key and key.startswith(_OAUTH_PREFIX) else None
    credential = name if name and _CREDENTIAL_NAME.fullmatch(name) else DEFAULT_CREDENTIAL
    base = _string(entry.get("base_url"))
    if base is None:
        api: str | None = claude_provider.api_base(claude_provider.REGIONS[region(home)])
    else:
        api = base.rstrip("/") if claude_provider.kimi_region(base) is not None else None
    return Provider(api, credential)


def credentials_path(home: Path) -> Path:
    """The file the home's login is kept in: ``credentials/kimi-code.json`` by default."""
    return home / "credentials" / f"{provider(home).credential}.json"


@dataclass(frozen=True)
class Login:
    """The home's Kimi Code login, read: its tokens never shown (``repr``) or said."""

    access_token: str | None = field(repr=False)
    refresh_token: str | None = field(repr=False)
    expires_at: datetime | None
    revoked: bool
    api: str | None

    @property
    def usable(self) -> bool:
        """A login Kimi can go on with: not revoked, and a token to renew or to send."""
        return not self.revoked and bool(self.refresh_token or self.access_token)

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and self.expires_at <= now


def _expiry(raw: object) -> datetime | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or raw <= 0:
        return None
    seconds = raw / 1000 if raw > 10**11 else raw
    try:
        return datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def read_login(home: Path) -> tuple[Login | None, bytes | None]:
    """The home's login and the credential file's bytes as read, once; ``(None, None)`` with no
    file, ``(None, bytes)`` for one that holds no login. ``LoginUnreadable`` when it cannot be
    read."""
    found = provider(home)
    raw = _read_bytes(home / "credentials" / f"{found.credential}.json")
    data = _json(raw)
    if data is None:
        return None, raw
    login = Login(
        access_token=_string(data.get("access_token")),
        refresh_token=_string(data.get("refresh_token")),
        expires_at=_expiry(data.get("expires_at")),
        revoked=data.get("revoked_reason_code") not in (None, ""),
        api=found.api,
    )
    return login, raw


def login_fingerprint(account: ClaudeAccount) -> str | None:
    """A digest of the credential file as it stands while it holds a usable login, else
    ``None``: of the file's bytes, never a value read out of it. Kimi writes the file anew at
    each sign-in and each renewal, so either is a new login, as Codex's ``auth.json`` is."""
    login, raw = read_login(account.config_dir)
    if login is None or raw is None or not login.usable:
        return None
    return hashlib.sha256(raw).hexdigest()


def _login(account: ClaudeAccount) -> Login | None:
    try:
        login, _raw = read_login(account.config_dir)
    except LoginUnreadable:
        return None
    return login


def signed_in(account: ClaudeAccount) -> bool:
    login = _login(account)
    return login is not None and login.usable


def token_state(account: ClaudeAccount) -> str:
    """``ok`` while the login can be renewed (Kimi renews it in a session), ``expired`` once
    Kimi revoked it or it has nothing left to renew with, ``missing`` with none."""
    try:
        login, _raw = read_login(account.config_dir)
    except LoginUnreadable:
        return "unreadable"
    if login is None:
        return "missing"
    if login.revoked:
        return "expired"
    if login.refresh_token:
        return "ok"
    if login.access_token and not login.expired(datetime.now(UTC)):
        return "ok"
    return "expired"


# --- who it is: /me and /workspaces, kept as the slot's profile -------------------------------


@dataclass(frozen=True)
class Workspace:
    """One workspace a login may be on, as ``/workspaces`` lists it: what a person reads, and no
    business id (decision 104)."""

    kind: str
    """``personal`` or ``business``."""
    name: str
    """A Business workspace's name (:data:`UNNAMED_WORKSPACE` when blank), :data:`PERSONAL` for
    the personal one."""
    current: bool
    """The one the login's token is for."""
    disabled: bool = False
    """A Business workspace Kimi disabled (``STATUS_DISABLED``): no switch goes to it."""

    @property
    def business(self) -> bool:
        return self.kind == "business"

    def said(self) -> str:
        """``your personal workspace``, ``the Business workspace Acme``."""
        return f"the Business workspace {self.name}" if self.business else "your personal workspace"


@dataclass(frozen=True)
class Profile:
    """What ``/me`` and ``/workspaces`` said of a login, as :data:`PROFILE_FILE` keeps it: what a
    person reads, and no id (decision 104)."""

    name: str
    plan: str | None
    login: str
    """The :func:`profile_key` of the login it was read for."""
    read_at: datetime
    level: int | None = None
    """``/me``'s ``user_level`` (``10`` is Free: :data:`FREE_LEVEL`)."""
    workspaces: tuple[Workspace, ...] | None = None
    """Every workspace ``/workspaces`` listed (``()``: it listed none); ``None`` while it is
    unread: an answer that failed, or one Kimi Code's own reader would refuse, is no word that
    the login has no Business workspace."""
    refused_at: datetime | None = None
    """When a session on this login was refused Kimi Code in Kimi's words (:func:`note_turn`);
    a turn that then ends on the login, or a usage read whose windows Kimi answered, clears it."""

    @property
    def workspace(self) -> Workspace | None:
        """The workspace the login is on, when ``/workspaces`` said."""
        return next((found for found in self.workspaces or () if found.current), None)

    @property
    def free(self) -> bool:
        return self.level == FREE_LEVEL or (self.plan or "").casefold() == "free"


def profile_key(login: Login) -> str | None:
    """Which login a profile was read for: a digest of its refresh token (its access token's
    with none), never the token. Kimi renews the access token in its sessions and keeps the
    refresh token; a sign-in, the same account's or another's, brings a new one, so a profile
    read before it is not the new login's (:func:`identity`). So does a workspace switch, which
    trades the refresh token for the chosen workspace's. ``None`` with neither."""
    token = login.refresh_token or login.access_token
    if token is None:
        return None
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]


def _level(raw: object) -> int | None:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None


def _when_read(raw: object) -> datetime | None:
    text = _string(raw)
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _kept_workspaces(raw: object) -> tuple[Workspace, ...] | None:
    if not isinstance(raw, list):
        return None
    found: list[Workspace] = []
    for entry in raw:
        if not isinstance(entry, dict):
            return None
        kind, name = entry.get("kind"), _string(entry.get("name"))
        if kind not in ("personal", "business") or name is None:
            return None
        found.append(
            Workspace(kind, name, entry.get("current") is True, entry.get("disabled") is True)
        )
    return tuple(found)


def read_profile(account: ClaudeAccount) -> Profile | None:
    """The slot's profile as written, whichever login it was read for; ``None`` with none."""
    try:
        data = _json((account.config_dir / PROFILE_FILE).read_bytes())
    except OSError:
        return None
    if data is None:
        return None
    name, login, read_at = (
        _string(data.get("name")),
        data.get("login"),
        _when_read(data.get("read_at")),
    )
    if name is None or not isinstance(login, str) or read_at is None:
        return None
    return Profile(
        name,
        _string(data.get("plan")),
        login,
        read_at,
        level=_level(data.get("level")),
        workspaces=_kept_workspaces(data.get("workspaces")),
        refused_at=_when_read(data.get("refused_at")),
    )


def current_profile(account: ClaudeAccount) -> Profile | None:
    """The slot's profile while it is its login's (:func:`profile_key`): one read for an earlier
    login says nothing of this one, which reads :data:`PENDING_IDENTITY` until ``/me`` says."""
    login = _login(account)
    if login is None or not login.usable:
        return None
    found = read_profile(account)
    return found if found is not None and found.login == profile_key(login) else None


def profile_from(body: bytes, login: str, now: datetime) -> Profile | None:
    """What a ``/me`` answer's ``body`` says of the login, or ``None`` when it names no user (no
    ``user_id``): a name to show, the email, else the nickname, else :data:`PENDING_IDENTITY`,
    the plan tier (``user_level_name``) and its level (``user_level``). Nothing else of it is
    read or kept: not the id, which only tells the answer is a user's."""
    data = _json(body)
    if data is None:
        return None
    raw_id = data.get("user_id")
    if _string(raw_id) is None and not (isinstance(raw_id, int) and not isinstance(raw_id, bool)):
        return None
    shown = next(
        (
            text
            for text in (_string(data.get("email")), _string(data.get("nickname")))
            if text is not None and _SHOWN_NAME.fullmatch(text)
        ),
        PENDING_IDENTITY,
    )
    tier = _string(data.get("user_level_name"))
    plan = tier if tier is not None and _TIER_NAME.fullmatch(tier) else None
    return Profile(shown, plan, login, now, level=_level(data.get("user_level")))


def workspaces_from(body: bytes) -> tuple[Workspace, ...] | None:
    """The workspaces a ``/workspaces`` answer's ``body`` lists, by the rules of Kimi Code's own
    reader (``parseManagedWorkspacesPayload``, ``packages/oauth/src/managed-workspaces.ts``): an
    entry is ``business`` when its ``type`` says so or it carries a ``business`` object, which
    must hold a non-empty ``id`` and a ``name``; else ``personal`` when its ``type`` says so or it
    carries no ``business`` at all. At most one personal entry, one current entry, and one entry
    per business id. ``None`` for an answer that reader refuses. Nothing of it is kept but each
    entry's kind, name and state: never an id or a role (decision 104)."""
    data = _json(body)
    entries = data.get("workspaces") if data is not None else None
    if not isinstance(entries, list):
        return None
    found: list[Workspace] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            return None
        business = entry.get("business")
        current = entry.get("current") is True
        kind = entry.get("type")
        if kind == "business" or isinstance(business, dict):
            if not isinstance(business, dict):
                return None
            ident, raw_name = business.get("id"), business.get("name")
            if not isinstance(ident, str) or not ident or not isinstance(raw_name, str):
                return None
            if ident in seen:
                return None
            seen.add(ident)
            name = raw_name.strip()
            shown = name if name and _SHOWN_NAME.fullmatch(name) else UNNAMED_WORKSPACE
            disabled = business.get("status") == "STATUS_DISABLED"
            found.append(Workspace("business", shown, current, disabled))
        elif kind == "personal" or business is None:
            if any(not each.business for each in found):
                return None
            found.append(Workspace("personal", PERSONAL, current))
        else:
            return None
    if sum(each.current for each in found) > 1:
        return None
    return tuple(found)


def write_profile(account: ClaudeAccount, found: Profile) -> None:
    body: dict[str, Any] = {
        "name": found.name,
        "plan": found.plan,
        "login": found.login,
        "read_at": found.read_at.isoformat(),
    }
    if found.level is not None:
        body["level"] = found.level
    if found.workspaces is not None:
        body["workspaces"] = [
            {
                "kind": each.kind,
                "name": each.name,
                "current": each.current,
                "disabled": each.disabled,
            }
            for each in found.workspaces
        ]
    if found.refused_at is not None:
        body["refused_at"] = found.refused_at.isoformat()
    atomic.write_replacing(
        account.config_dir / PROFILE_FILE, json.dumps(body) + "\n", owner_only=True
    )


def identity(account: ClaudeAccount) -> ClaudeIdentity | None:
    """Who the slot is signed in as: its profile's name once ``/me`` was asked for this login,
    else :data:`PENDING_IDENTITY`, told apart from every other slot's by its number (a
    rate-limit wait is kept per login: ``services.claude_accounts``). No id: ``account_uuid``
    is ``None`` for a named one (decision 104). ``None`` with no usable login."""
    if not signed_in(account):
        return None
    found = current_profile(account)
    if found is not None and found.name != PENDING_IDENTITY:  # a name to show: an email or one
        return ClaudeIdentity(email=found.name)
    return ClaudeIdentity(email=PENDING_IDENTITY, account_uuid=f"kimi-slot:{account.slot}")


def plan(account: ClaudeAccount) -> str | None:
    """The plan tier ``/me`` named (``Ultra``, ``Allegretto``…), from the slot's profile for
    its login."""
    found = current_profile(account)
    return found.plan if found is not None else None


def workspace(account: ClaudeAccount) -> Workspace | None:
    """The workspace the slot's login is on, from its profile for its login; ``None`` until
    ``/workspaces`` said."""
    found = current_profile(account)
    return found.workspace if found is not None else None


def _refresh_profile(
    account: ClaudeAccount, login: Login, now: datetime, fetch: UsageFetch, *, force: bool = False
) -> None:
    """Ask ``/me`` and ``/workspaces`` when the profile is missing, a day old, or was read for
    another login (or ``force``: the person just switched in Kimi Code), and keep what they
    said. A refusal noted for the same login stands. Best effort: a ``/me`` that names no user,
    or a file that cannot be written, leaves the profile as it was. A ``/workspaces`` that would
    not answer keeps the list read before for the same login (the workspace is the login's
    token's, so the same login is on the same one), else leaves it unread (``None``)."""
    from aisquare.core.agent_adapters import claude_kimi

    stamp = profile_key(login)
    held = read_profile(account)
    same = held is not None and held.login == stamp
    fresh = same and held is not None and now - held.read_at < PROFILE_MAX_AGE
    if stamp is None or (fresh and not force) or login.api is None or login.access_token is None:
        return
    answer = claude_kimi.ask_api(login.api, ME_PATH, login.access_token, fetch=fetch)
    found = profile_from(answer.body, stamp, now) if answer.status == 200 else None
    if found is None:
        return
    listed = claude_kimi.ask_api(login.api, WORKSPACES_PATH, login.access_token, fetch=fetch)
    workspaces = workspaces_from(listed.body) if listed.status == 200 else None
    found = replace(
        found,
        workspaces=workspaces
        if workspaces is not None
        else (held.workspaces if same and held is not None else None),
        refused_at=held.refused_at if same and held is not None else None,
    )
    try:
        write_profile(account, found)
    except OSError:
        return


def _set_refused(account: ClaudeAccount, when: datetime | None) -> bool:
    """Note (``when``) or clear (``None``) a refusal of Kimi Code on the slot's login, in its
    profile; a login with no profile yet is given one that names no one until ``/me`` says.
    Whether the profile changed."""
    held = read_profile(account)
    if when is None and (held is None or held.refused_at is None):
        return False  # nothing to clear, read without the login: every turn's end asks
    login = _login(account)
    stamp = profile_key(login) if login is not None and login.usable else None
    if stamp is None:
        return False
    if held is None or held.login != stamp:
        if when is None:
            return False
        held = Profile(PENDING_IDENTITY, None, stamp, datetime.fromtimestamp(0, tz=UTC))
    if (held.refused_at is None) == (when is None):
        return False
    try:
        write_profile(account, replace(held, refused_at=when))
    except OSError:
        return False
    return True


def refused_words(message: str | None) -> bool:
    """Whether ``message`` is Kimi's refusal of Kimi Code to the plan (:data:`_NO_KIMI_CODE`)."""
    return bool(message and _NO_KIMI_CODE.search(message))


def note_turn(account: ClaudeAccount, failure: str | None, *, now: datetime) -> bool:
    """How a turn on the slot ended, from its hooks: ``failure`` is its ``StopFailure``'s words,
    ``None`` for a turn that ended (its ``Stop``). When Kimi said the plan has no Kimi Code
    (:func:`refused_words`), note it on the slot's login, so the slot reads as that
    (:func:`no_kimi_code`) and no automatic choice takes it until the login changes (a sign-in,
    a workspace switch), Kimi answers its usage, or a turn ends on it: a turn that ended is Kimi
    serving the login Kimi Code (an admin who added it to the seat since, say), and clears it.
    Any other failure changes nothing. Whether the turn was that refusal."""
    if failure is None:
        _set_refused(account, None)
        return False
    if not refused_words(failure):
        return False
    _set_refused(account, now)
    return True


@dataclass(frozen=True)
class NoKimiCode:
    """A login whose workspace has no Kimi Code (:func:`no_kimi_code`): why, and the fix."""

    why: str
    fix: str
    switch_to: tuple[str, ...] = ()
    """The Business workspaces the fix switches to, by name; ``()`` when the plan is the fix."""


def switch_steps(names: Sequence[str]) -> str:
    """The step in Kimi Code that puts the login on one of ``names``."""
    which = " or ".join(names) if names else "the workspace you want"
    return f"type /workspace, pick {which}, then leave it with /exit"


def no_kimi_code(account: ClaudeAccount, *, ref: str) -> NoKimiCode | None:
    """Whether the slot's login is on a workspace that has no Kimi Code, and what mends it:

    - Kimi refused a session on this login in its words for it (:func:`note_turn`), or the
      login is on its personal workspace and ``/me`` names its plan Free (:data:`FREE_LEVEL`).
      On a Business workspace the tier decides nothing (it is not proven to name the seat).
    - The fix is the switch, ``rlx accounts workspace {ref}``, when ``/workspaces`` lists a
      Business workspace it is not on; else the plan: a seat with Kimi Code from the Business
      workspace's admin, or a plan with it for a personal one. While ``/workspaces`` is unread,
      the fix names both: the switch where the account has a Business seat, else the plan.

    Each command it names is a shell's (``program.shell_advice``): asq, which names none, says
    to open a session on the account instead. ``None`` for any other login, and while nothing
    was read."""
    from aisquare.core import program

    found = current_profile(account)
    if found is None:
        return None
    on = found.workspace
    if found.refused_at is not None:
        why = 'Kimi said its plan "does not have access to Kimi Code"'
        if on is not None:
            why = f"{why} on {on.said()}"
    elif on is not None and not on.business and found.free:
        why = "it is on your personal workspace, whose plan is Free"
    else:
        return None
    switch = program.shell_advice(
        f"run `{program.word()} accounts workspace {ref}`, then in Kimi Code",
        app="open a session on this account, then in Kimi Code",
    )
    if found.workspaces is None:
        fix = (
            f"if the Kimi account has a Kimi Business seat, switch the login to that workspace: "
            f"{switch} {switch_steps(())}; else move the Kimi account to a plan that includes "
            "Kimi Code"
        )
        return NoKimiCode(why, fix)
    others = tuple(
        each.name
        for each in found.workspaces
        if each.business and not each.current and not each.disabled
    )
    if others:
        named = " or ".join(others)
        fix = (
            f"switch the login to your Business workspace {named}: {switch} {switch_steps(others)}"
        )
        return NoKimiCode(why, fix, others)
    if on is not None and on.business:
        fix = (
            f"ask the admin of {on.said()} for a seat that includes Kimi Code; once they have, a "
            "turn that ends on the login clears this: "
            + program.shell_advice(
                f"open it with `{program.word()} accounts run {ref}`",
                app="open a session on this account",
            )
            + " and send one prompt"
        )
    else:
        fix = "move the Kimi account to a plan that includes Kimi Code"
    return NoKimiCode(why, fix)


class KimiProfile:
    """The slot's :data:`PROFILE_FILE` (``agent_adapters.types.SlotProfile``): ``/me``'s name
    and plan tier and ``/workspaces``' workspaces for display, read again where a sign-in or a
    workspace switch landed (:meth:`refresh`), and a refusal of Kimi Code a session met, until a
    turn ends on the login (:meth:`note_turn`)."""

    files: tuple[str, ...] = (PROFILE_FILE,)

    def refresh(
        self, account: ClaudeAccount, *, now: datetime, fetch: UsageFetch, force: bool = False
    ) -> None:
        login = _login(account)
        if login is not None and login.usable and not login.expired(now):
            _refresh_profile(account, login, now, fetch, force=force)

    def workspace(self, account: ClaudeAccount) -> str | None:
        found = workspace(account)
        return found.name if found is not None else None

    def refused(self, account: ClaudeAccount, *, ref: str) -> PlanRefusal | None:
        found = no_kimi_code(account, ref=ref)
        if found is None:
            return None
        return PlanRefusal(short="no Kimi Code", why=found.why, fix=found.fix)

    def note_turn(self, account: ClaudeAccount, failure: str | None, *, now: datetime) -> bool:
        return note_turn(account, failure, now=now)


# --- usage ---------------------------------------------------------------------------------------


def _unread(cause: UsageCause, reason: str, now: datetime | None) -> ClaudeUsage:
    return ClaudeUsage(available=False, reason=reason, cause=cause, fetched_at=now)


def usage(account: ClaudeAccount, *, now: datetime | None, fetch: UsageFetch) -> ClaudeUsage:
    """The slot's windows from ``GET {base}/usages`` on its login, or why there are none.

    The access token goes to the provider's Kimi host alone (never to a ``base_url`` that
    names another), by ``claude_kimi.ask_api``, and into no reason. A login Kimi refused is
    ``token_rejected``, a revoked one too; one past its expiry is ``token_expired``, never
    sent: Kimi renews it in the slot's next session. An answered read also asks ``/me`` for
    the profile when it is due (:func:`_refresh_profile`)."""
    from aisquare.core.agent_adapters import claude_kimi

    moment = now or datetime.now(UTC)
    try:
        login, _raw = read_login(account.config_dir)
    except LoginUnreadable as exc:
        return _unread(UsageCause.read_failed, f"the slot's Kimi Code login {exc}", now)
    if login is None or not (login.refresh_token or login.access_token):
        return _unread(UsageCause.token_missing, "no Kimi Code sign-in in the slot", now)
    if login.revoked:
        return _unread(UsageCause.token_rejected, "Kimi revoked the slot's sign-in", now)
    if login.access_token is None or login.expired(moment):
        return _unread(UsageCause.token_expired, "the slot's Kimi Code token has expired", now)
    if login.api is None:
        return _unread(
            UsageCause.read_failed,
            f"the slot's {PROVIDER} provider names a host that is not Kimi's: nothing was sent",
            now,
        )
    answer = claude_kimi.ask_api(
        login.api, claude_kimi.USAGES_PATH, login.access_token, fetch=fetch
    )
    reading = claude_kimi.usage_from(
        answer,
        now=now,
        refused=UsageCause.token_rejected,
        refused_words=LOGIN_REFUSED,
        key=login.access_token,
    )
    if answer.reading == "answered":
        if reading.available and reading.windows:
            _set_refused(account, None)  # Kimi serves this login Kimi Code: no refusal stands
        _refresh_profile(account, login, moment, fetch)
        if not reading.available:
            return _no_kimi_code_reading(account, now) or reading
    return reading


def _no_kimi_code_reading(account: ClaudeAccount, now: datetime | None) -> ClaudeUsage | None:
    """An answered read with no windows on a login whose workspace has no Kimi Code
    (:func:`no_kimi_code`): that, with its fix, rather than a provider that keeps its figures."""
    from aisquare.core import claude_accounts

    ref = claude_accounts.ref_among(account, claude_accounts.all_managed_accounts())
    found = no_kimi_code(account, ref=ref)
    if found is None:
        return None
    return ClaudeUsage(
        available=False,
        reason=f"no Kimi Code: {found.why}",
        cause=UsageCause.plan_refused,
        fix=found.fix,
        fetched_at=now,
    )


# --- limits --------------------------------------------------------------------------------------


def _ended_turn(path: Path) -> dict[str, Any] | None:
    """The newest ``turn.ended`` record of the wire at ``path``, read back from its end."""
    from aisquare.core.agent_adapters.transcripts import lines_backwards, parse_line

    try:
        size = path.stat().st_size
        for _offset, raw in lines_backwards(path, size, budget=1 << 20):
            if b'"turn.ended"' not in raw:
                continue
            record = parse_line(raw)
            if record is not None and record.get("type") == "turn.ended":
                return record
    except OSError:
        return None
    return None


def quota_message(record: Mapping[str, Any]) -> str | None:
    """The quota message a failed ``turn.ended`` carries (its ``error.name`` is
    :data:`QUOTA_ERROR`, or its words are a Kimi limit's), else ``None``."""
    from aisquare.core.agent_adapters import claude_kimi

    error = record.get("error")
    if record.get("reason") != "failed" or not isinstance(error, dict):
        return None
    message = _string(error.get("message"))
    if error.get("name") == QUOTA_ERROR or claude_kimi.limit_window(message) is not None:
        return message or ""
    return None


def limit_from_transcript(path: Path, *, now: datetime | None = None) -> LimitNotice | None:
    """The quota the wire's newest turn ended on, as ``core.kimi_limit_notice`` reads Kimi's
    words (its window, and that window's bound for its reset: no reading here), or ``None``.
    The fallback of a ``StopFailure`` whose words name no window (``services.hooks``)."""
    from aisquare.core.claude_accounts import kimi_limit_notice

    record = _ended_turn(path)
    message = quota_message(record) if record is not None else None
    return kimi_limit_notice(message, now=now) if message else None


# --- folder trust ------------------------------------------------------------------------------

TRUST_DIR = "workspace-trust"
_SLUG_MAX = 40
_HASH_LENGTH = 12


def trust_key(root: str) -> str:
    """Kimi Code's name for the record of ``root``: ``wd_<slug>_<sha256(root)[:12]>``
    (``encodeWorkDirKey``, 2.9.0)."""
    normalized = root.replace("\\", "/").rstrip("/")
    name = normalized.rsplit("/", 1)[-1] or normalized
    slug = re.sub(r"^-+|-+$", "", re.sub(r"[^a-z0-9._-]+", "-", name.lower()))
    slug = re.sub(r"^-+|-+$", "", slug[:_SLUG_MAX])
    slug = "workspace" if slug in ("", ".", "..") else slug
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:_HASH_LENGTH]
    return f"wd_{slug}_{digest}"


class KimiFolderTrust:
    """Kimi Code's answers to the accounts slot's ``trust`` (``types.FolderTrust``): one
    ``workspace-trust/`` document per trusted root. Its trust question is asked of the folder a
    session starts in, recorded on the top of its git repository (the canonical root:
    ``claude_sharing.trust_scope``'s key), else on the folder itself; no record says no."""

    file_name = TRUST_DIR

    def scope(self, base: TrustScope) -> TrustScope:
        return TrustScope(base.folder, base.key, (base.key,))

    def read(self, account: ClaudeAccount) -> dict[str, bool]:
        folder = account.config_dir / TRUST_DIR
        found: dict[str, bool] = {}
        try:
            names = sorted(path for path in folder.iterdir() if path.is_file())
        except FileNotFoundError:
            return found
        except OSError as exc:
            raise SharingError(f"its {TRUST_DIR} cannot be read ({exc.strerror or exc})") from exc
        for path in names:
            try:
                data = _json(path.read_bytes())
            except OSError:
                continue
            root = _string(data.get("root")) if data is not None else None
            if root is not None and path.name == trust_key(root):
                found[root] = True
        return found

    def grant(self, account: ClaudeAccount, *keys: str) -> list[str]:
        held = self.read(account)
        written: list[str] = []
        for key in dict.fromkeys(keys):
            if held.get(key):
                continue
            body = json.dumps({"root": key, "trustedAt": int(time.time() * 1000)})
            try:
                (account.config_dir / TRUST_DIR).mkdir(parents=True, exist_ok=True)
                atomic.write_replacing(account.config_dir / TRUST_DIR / trust_key(key), body)
            except OSError as exc:
                raise SharingError(
                    f"its {TRUST_DIR} cannot be written ({exc.strerror or exc})"
                ) from exc
            written.append(key)
        return written


# --- the slot ------------------------------------------------------------------------------------


class KimiAccounts:
    """Kimi Code CLI's answers to the accounts slot (``agent_adapters.types.AgentAccounts``).

    ``install_command`` is the adapter's ``install_hint``, handed over where the adapter makes
    its slot: the one place the install line is spelled."""

    def __init__(self, install_command: str) -> None:
        self.install_command = install_command

    agent = AGENT
    home_env = HOME_VAR
    extra_env: tuple[str, ...] = ()
    home_paths: Mapping[str, str] = MappingProxyType({})
    plain_vars: Mapping[str, str] = PLAIN_VARS
    dir_name = "kimi-accounts"
    plain_slot = PLAIN_SLOT
    plain_label = "plain kimi"
    plain_runs = True
    network_usage = True
    legacy_slots = False
    noun = "Kimi Code"
    relogin = ""
    sign_out = "with /logout in a Kimi Code session"
    shares_settings = False
    share_parts: tuple[SharePart, ...] = ()
    memory: SharedMemory | None = None
    keychain_login = False  # its login is a file in its home
    plan_units: Mapping[str, float] = MappingProxyType({})
    reserves_for_person = False
    trust = KimiFolderTrust()
    project_answers: ProjectAnswers | None = None  # it asks about a folder itself

    def keychain_item(self, account: ClaudeAccount) -> str | None:
        return None

    def refresh_args(self) -> tuple[str, ...]:
        # None: Kimi renews its token in its own sessions, under its own lock, and its
        # `kimi login` over a login it refuses opens a browser (module docstring).
        return ()

    def sign_in_args(self) -> tuple[str, ...]:
        return SIGN_IN_ARGS

    sign_in_steps = "open the URL it prints, on any device, and enter the code it shows"

    def browser_sign_in_args(self) -> tuple[str, ...]:
        return ()  # its one sign-in is the device code, which offers the browser itself

    browser_sign_in_hint = ""

    sign_ins: tuple[SignIn, ...] = ()

    def sign_in_for(self, name: str | None, account: ClaudeAccount | None = None) -> SignIn | None:
        return None

    opt_in = True  # decision 100: never an automatic pick until the owner enables it
    limits_from_errors = True  # an idle slot's token is renewed by its next session alone
    regions: tuple[str, ...] = tuple(KIMI_REGIONS)  # global first: a new slot's unless told
    profile: SlotProfile | None = KimiProfile()  # /me's name and tier: Kimi's login names none

    def prepare_slot(self, home: Path, region: str | None) -> None:
        write_region(home, region or self.regions[0])

    def by_hand(
        self, home: Path, folder: Path, argv: Sequence[str], env: dict[str, str]
    ) -> AgentStart:
        from aisquare.core.agent_adapters.types import AgentStart

        return AgentStart(list(argv))

    def plain_home(self, home: Path, plain: Mapping[str, str]) -> Path:
        value = plain.get(HOME_VAR, "").strip()
        return paths.expand_user(Path(value)) if value else home / HOME_DIR

    def plain_in_use(self, home: Path, plain: Mapping[str, str]) -> bool:
        return False

    def config_dir(self, slot_dir: Path) -> Path:
        return slot_dir  # KIMI_CODE_HOME names the home itself

    def transcript_roots(self, config_dir: Path) -> tuple[Path, ...]:
        return (config_dir / "sessions",)  # sessions/wd_<slug>_<hash>/<id>/agents/*/wire.jsonl

    def launched_account(
        self, env: Mapping[str, str], accounts: Sequence[ClaudeAccount]
    ) -> ClaudeAccount | None:
        from aisquare.core.claude_accounts import account_in_home

        return account_in_home(AGENT, env, accounts)

    def identity(
        self, account: ClaudeAccount, *, env: Mapping[str, str] | None = None
    ) -> ClaudeIdentity | None:
        return identity(account)

    def signed_in(self, account: ClaudeAccount, *, fresh: bool = False) -> bool:
        return signed_in(account)  # its credential file, read afresh every time

    def subscription(self, account: ClaudeAccount) -> str | None:
        """The plan column's words: the tier ``/me`` named as a Kimi-backed Claude Code slot's
        reads (``Kimi Ultra``, ``claude_kimi.tier_label``), ``Kimi Code`` for a signed-in slot
        whose tier is not known yet, ``None`` for one with no sign-in (#112)."""
        from aisquare.core.agent_adapters import claude_kimi

        tier = plan(account)
        if tier is None and not signed_in(account):
            return None
        return claude_kimi.tier_label(tier)

    def pays_per_use(self, account: ClaudeAccount) -> bool:
        return False

    def token_state(self, account: ClaudeAccount) -> str:
        return token_state(account)

    def usage(
        self,
        account: ClaudeAccount,
        *,
        now: datetime | None,
        fetch: UsageFetch,
        fresh: bool = False,
    ) -> ClaudeUsage:
        return usage(account, now=now, fetch=fetch)

    def limit_from_transcript(
        self, path: Path, *, now: datetime | None = None
    ) -> LimitNotice | None:
        return limit_from_transcript(path, now=now)

    def failed_turn(self, path: Path) -> FailedTurn | None:
        return None  # its StopFailure reports every turn that failed (measured on 2.9.0)

    def login_fingerprint(self, account: ClaudeAccount) -> str | None:
        return login_fingerprint(account)
