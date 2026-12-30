"""opencode's account slots: each is a folder of its own with one sign-in in it (opencode 2.7.0).

- **The folder** is named by ``OPENCODE_CONFIG_DIR``, and by the variables of
  :data:`~aisquare.core.agent_adapters.opencode_home.HOME_PATHS`: opencode's settings, its
  database (sign-ins and sessions) and its data and state folders. The person's own opencode is
  another folder, which rlx starts no agent on (:attr:`OpencodeAccounts.plain_runs`).
- **Signing in** is opencode's own command, with one integration named, or it would offer every
  one it knows: ``auth login opencode --method device`` prints a link and a code; ``auth login
  <provider> --method key`` asks for the key itself, unseen, so no key passes through rlx.
- **Who is signed in** is read from the database (``opencode_home``).
- **Usage**: only OpenCode Go, a plan, tells what is left (``GET …/go/v1/usage``: five hours, a week
  and a month). Every other sign-in is paid for by use, with no limit to show: what it cost is
  added up from what opencode counted for each step of the sessions rlx ran on it
  (:func:`spend_of`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from aisquare.core import atomic, paths
from aisquare.core.agent_adapters import opencode_home, opencode_trust
from aisquare.core.agent_adapters.opencode_home import OPENCODE, Login, current
from aisquare.core.claude_accounts import FailedTurn, LimitNotice, LoginUnreadable
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_MINUTES,
    SESSION_WINDOW,
    WEEK_MINUTES,
    WEEK_WINDOW,
    ClaudeAccount,
    ClaudeIdentity,
    ClaudeUsage,
    SignIn,
    UsageCause,
    UsageSpend,
    UsageWindow,
)

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.types import (
        AgentStart,
        FolderTrust,
        ProjectAnswers,
        SharedMemory,
        SharePart,
        SlotProfile,
        UsageFetch,
    )

AGENT = opencode_home.AGENT
PLAIN_SLOT = -4
"""The person's own opencode's reserved number, below Kimi Code's -3."""

GO = "opencode-go"
"""The integration of an OpenCode Go key."""
PROVIDERS: Mapping[str, str] = MappingProxyType(
    {
        GO: "OpenCode Go",
        "anthropic": "Anthropic",
        "openai": "OpenAI",
        "google": "Google Gemini",
        "openrouter": "OpenRouter",
    }
)
"""The providers whose key the add menu offers, as a person reads them. opencode takes many more,
by the names it lists them under (``accounts add --agent opencode --provider <name>``)."""
ACCOUNT = "account"
"""The name of the sign-in with an OpenCode account, a new slot's unless told."""
_PROVIDER = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
"""A provider's name as opencode spells it; never a flag or a path."""

PUBLIC_SERVER = "https://opencode.ai"
GO_KEY_PATH = "/inference/go/v1/usage"
GO_ACCOUNT_PATH = "/zen/go/v1/usage"
"""Where a Go key's, and an OpenCode account's, usage is asked, on OpenCode's host."""
TIMEOUT_SECONDS = 10.0
MONTH_MINUTES = 30 * 24 * 60
_METERS = (
    ("rolling", SESSION_WINDOW, SESSION_MINUTES),
    ("weekly", WEEK_WINDOW, WEEK_MINUTES),
    ("monthly", MONTH_WINDOW, MONTH_MINUTES),
)

GO_FILE = ".aisquare-opencode-go.json"
"""In the slot's folder: whether OpenCode said this sign-in has a Go plan, and when."""
NO_GO_AGE = timedelta(hours=1)
"""How long a no stands before a usage read asks again: the person may have bought one."""
BASIS = (
    "an estimate, no bill: what opencode counted for the sessions rlx ran on this account, at "
    "the provider's list price"
)


def provider_name(integration: str) -> str:
    return "OpenCode" if integration == OPENCODE else PROVIDERS.get(integration, integration)


# --- signing in --------------------------------------------------------------------------------


WITH_ACCOUNT = SignIn(
    name=ACCOUNT,
    label="OpenCode account",
    args=("auth", "login", OPENCODE, "--method", "device"),
    steps="open the link it prints, on any device, and enter the code it shows",
)


def with_key(provider: str) -> SignIn:
    """The way to sign in with a key of ``provider``."""
    return SignIn(
        name=provider,
        label=f"{provider_name(provider)} key",
        args=("auth", "login", provider, "--method", "key"),
        steps="paste the key and press Enter. opencode keeps it; rlx never sees it",
    )


# --- who is signed in --------------------------------------------------------------------------


def _login(account: ClaudeAccount) -> Login | None:
    try:
        return current(account.config_dir)
    except LoginUnreadable:
        return None


def identity(login: Login) -> ClaudeIdentity:
    """Who a listing names: an OpenCode account's e-mail, a key by its provider."""
    if login.kind == "oauth":
        return ClaudeIdentity(
            email=login.email or "OpenCode account",
            organization=login.org,
            account_uuid=":".join(filter(None, (login.person, login.org_id))) or None,
        )
    held = hashlib.sha256((login.secret or login.id).encode("utf-8")).hexdigest()[:24]
    return ClaudeIdentity(
        email=f"{provider_name(login.integration)} key",
        account_uuid=f"{login.integration}:{held}",  # one key in two slots is one login
    )


def plan(login: Login, *, go: bool | None) -> str:
    """The plan column's words. ``go``: whether the sign-in has OpenCode Go, ``None`` where
    OpenCode was not asked yet."""
    if login.integration == GO or go:
        return PROVIDERS[GO]
    name = provider_name(login.integration)
    return name if login.kind == "oauth" and go is None else f"{name} · pay per use"


# --- OpenCode Go's usage -----------------------------------------------------------------------


def _asks(login: Login) -> tuple[str, dict[str, str]] | None:
    """The address that says what ``login`` has left of OpenCode Go, and the request's own
    headers; ``None`` for a sign-in no Go plan can be on, or for a server that is neither
    ``https`` nor this machine: a token goes nowhere it could be read on the way."""
    if login.integration == GO and login.kind == "key":
        return PUBLIC_SERVER + GO_KEY_PATH, {}
    if login.integration != OPENCODE or login.kind != "oauth" or login.org_id is None:
        return None
    server = urlsplit(login.server or PUBLIC_SERVER)
    if server.hostname == "console.opencode.ai":  # what sign-ins before August 2026 name
        server = urlsplit(PUBLIC_SERVER)
    if server.scheme != "https" and server.hostname not in ("127.0.0.1", "localhost", "::1"):
        return None
    origin = f"{server.scheme}://{server.netloc}"
    return origin + GO_ACCOUNT_PATH, {"x-opencode-org-id": login.org_id}


def _go_said(home: Path, login: Login) -> tuple[bool, datetime] | None:
    """What OpenCode said last of ``login``'s Go plan (:data:`GO_FILE`), and when."""
    with suppress(OSError, ValueError, KeyError, TypeError):
        said = json.loads((home / GO_FILE).read_text(encoding="utf-8"))
        if said["login"] == login.fingerprint:
            return said["go"] is True, datetime.fromisoformat(said["at"])
    return None


def _note_go(home: Path, login: Login, now: datetime, *, go: bool) -> None:
    held = _go_said(home, login)
    if go and held is not None and held[0]:
        return  # said already, and a yes has no age
    body = json.dumps({"login": login.fingerprint, "go": go, "at": now.isoformat()})
    with suppress(OSError):
        atomic.write_replacing(home / GO_FILE, body + "\n", owner_only=True)


def _by_use(home: Path, login: Login, now: datetime) -> bool:
    """Whether ``login`` is paid for by use: no Go plan can be on it, or OpenCode said lately
    that none is."""
    if _asks(login) is None:
        return True
    said = _go_said(home, login)
    return said is not None and not said[0] and now - NO_GO_AGE < said[1] <= now


def go_windows(body: bytes) -> tuple[UsageWindow, ...] | None:
    """The windows of a Go usage answer (``{"usage": {"rolling": {"status", "percent",
    "resetsAt"}, "weekly": …, "monthly": …}}``), ``None`` for any other. One OpenCode refuses
    requests on (``rate-limited``) is full, whatever its figure."""
    try:
        meters = json.loads(body)["usage"]
        return tuple(
            UsageWindow(
                name=name,
                minutes=minutes,
                used_percent=(
                    100.0
                    if meters[key]["status"] == "rate-limited"
                    else min(100.0, max(0.0, float(meters[key]["percent"])))
                ),
                resets_at=datetime.fromisoformat(meters[key]["resetsAt"]),
            )
            for key, name, minutes in _METERS
        )
    except (KeyError, TypeError, ValueError):
        return None


def _unread(cause: UsageCause, reason: str, now: datetime, **more: Any) -> ClaudeUsage:
    return ClaudeUsage(available=False, reason=reason, cause=cause, fetched_at=now, **more)


def usage(
    account: ClaudeAccount, *, now: datetime | None, fetch: UsageFetch, tz: tzinfo | None = None
) -> ClaudeUsage:
    """What the slot has left of OpenCode Go, else what it cost; or why neither can be said."""
    moment = now or datetime.now(UTC)
    home = account.config_dir
    try:
        login = current(home)
    except LoginUnreadable as exc:
        return _unread(UsageCause.read_failed, f"the slot's opencode sign-in: {exc}", moment)
    if login is None:
        return _unread(UsageCause.token_missing, "no opencode sign-in in the slot", moment)
    if not login.usable:
        return _unread(
            UsageCause.token_rejected,
            "OpenCode has ended the slot's sign-in",
            moment,
            needs_login=True,
        )
    asks = _asks(login)
    if asks is None or _by_use(home, login, moment):
        return _spent(home, moment, tz)
    if login.secret is None or login.expired(moment):
        return _unread(UsageCause.token_expired, "the slot's OpenCode token has expired", moment)
    status, body = _ask(*asks, login.secret, fetch)
    if status == 200:
        windows = go_windows(body)
        if windows is None:
            said = "OpenCode's usage answer is not one rlx can read"
            return _unread(UsageCause.bad_answer, said, moment)
        _note_go(home, login, moment, go=True)
        return ClaudeUsage(available=True, windows=windows, fetched_at=moment)
    if status == 403:  # no Go plan on this sign-in
        _note_go(home, login, moment, go=False)
        return _spent(home, moment, tz)
    if status == 401:
        return _unread(UsageCause.token_rejected, _refused(login), moment, fix=_refused_fix(login))
    if status == 429:
        said = "HTTP 429 from OpenCode's usage address: rate-limited"
        return _unread(UsageCause.rate_limited, said, moment, rate_limited=True)
    if status is None:
        said = f"could not reach OpenCode's usage address ({body.decode()})"
        return _unread(UsageCause.unreachable, said, moment)
    said = f"HTTP {status} from OpenCode's usage address"
    return _unread(UsageCause.http_error, said, moment)


def _refused(login: Login) -> str:
    what = "Go key" if login.kind == "key" else "sign-in"
    return f"OpenCode refused the slot's {what} (HTTP 401)"


def _refused_fix(login: Login) -> str | None:
    """A key is not renewed as a sign-in is: only another one helps."""
    return "press Log in and paste a key OpenCode takes" if login.kind == "key" else None


def _ask(
    url: str, headers: Mapping[str, str], secret: str, fetch: UsageFetch
) -> tuple[int | None, bytes]:
    """One ``GET`` with ``secret`` as its bearer: the answer's status and body, or ``None`` and
    the name of what kept it from coming. The secret is in neither."""
    import http.client  # here: it brings ssl, which a plain `rlx` start goes without

    from aisquare.core.version import __version__

    sent = {
        "Authorization": f"Bearer {secret}",
        "Accept": "application/json",
        "User-Agent": f"aisquare-cli/{__version__}",
        **headers,
    }
    try:
        answer = fetch(url, sent, TIMEOUT_SECONDS)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return None, type(exc).__name__.encode()
    return int(answer[0]), bytes(answer[1])


# --- what it cost ------------------------------------------------------------------------------


@dataclass
class _FileSpend:
    size: int
    changed: int
    days: dict[str, float] = field(default_factory=dict)


_FILES: dict[tuple[str, str], _FileSpend] = {}
"""What each journal said it cost, a day at a time, while it is as it was read."""
_FILES_LOCK = threading.Lock()


REQUESTS = frozenset({"step", "compaction", "usage"})
"""A journal's records of what was paid for: a turn's steps, each told once by its id, a summary of
the session, and its own side calls (its title)."""


def _file_spend(path: Path, tz: tzinfo | None) -> _FileSpend | None:
    try:
        found = path.stat()
        key = (str(path), str(tz))
        with _FILES_LOCK:
            held = _FILES.get(key)
        if held is not None and (held.size, held.changed) == (found.st_size, found.st_mtime_ns):
            return held
        lines = path.read_bytes().splitlines()
    except OSError:
        return None
    spent = _FileSpend(found.st_size, found.st_mtime_ns)
    steps: set[str] = set()
    for line in lines:
        if b'"cost"' not in line:
            continue
        with suppress(ValueError, KeyError, TypeError, AttributeError):
            said = json.loads(line)
            if said["type"] not in REQUESTS or said.get("id") in steps:
                continue
            if said["type"] == "step":
                steps.add(said["id"])
            day = datetime.fromisoformat(said["timestamp"]).astimezone(tz).date().isoformat()
            spent.days[day] = spent.days.get(day, 0.0) + float(said["cost"])
    with _FILES_LOCK:
        _FILES[key] = spent
    return spent


def spend_of(home: Path, *, now: datetime, tz: tzinfo | None = None) -> UsageSpend:
    """What the sessions in ``home`` cost today and this month, in the local zone (``tz`` for a
    test), as opencode counted it: the journals of the sessions and of their subagents."""
    local = now.astimezone(tz)
    today = local.date().isoformat()
    month = today[:7]
    first = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    spent = UsageSpend(today_usd=0.0, month_usd=0.0, basis=BASIS, counted=True)
    for path in (home / opencode_home.JOURNALS).glob("*.jsonl"):
        try:
            if path.stat().st_mtime < first:
                continue
        except OSError:
            continue
        found = _file_spend(path, tz)
        for day, cost in found.days.items() if found is not None else ():
            spent.month_usd += cost if day[:7] == month else 0.0
            spent.today_usd += cost if day == today else 0.0
    return spent


def _spent(home: Path, now: datetime, tz: tzinfo | None) -> ClaudeUsage:
    return ClaudeUsage(available=True, spend=spend_of(home, now=now, tz=tz), fetched_at=now)


# --- the slot ----------------------------------------------------------------------------------


class OpencodeAccounts:
    """opencode's answers to the accounts slot (``agent_adapters.types.AgentAccounts``).

    ``install_command`` is the adapter's ``install_hint``, the one place it is spelled."""

    def __init__(self, install_command: str) -> None:
        self.install_command = install_command

    agent = AGENT
    home_env = opencode_home.HOME_VAR
    extra_env: tuple[str, ...] = ()
    home_paths: Mapping[str, str] = opencode_home.HOME_PATHS
    plain_vars: Mapping[str, str] = opencode_home.PLAIN_VARS
    dir_name = "opencode-accounts"
    plain_slot = PLAIN_SLOT
    plain_label = "your own opencode"
    plain_runs = False
    network_usage = True
    legacy_slots = False
    noun = "opencode"
    relogin = ""
    sign_out = "with `opencode auth logout`"
    shares_settings = False
    share_parts: tuple[SharePart, ...] = ()
    memory: SharedMemory | None = None
    keychain_login = False  # its sign-ins are in its database
    plan_units: Mapping[str, float] = MappingProxyType({})
    reserves_for_person = False
    trust: FolderTrust | None = opencode_trust.PROJECTS
    project_answers: ProjectAnswers | None = opencode_trust.PROJECTS

    def keychain_item(self, account: ClaudeAccount) -> str | None:
        return None

    def refresh_args(self) -> tuple[str, ...]:
        # Every command of opencode's renews an expired OpenCode sign-in as it starts (2.7.0,
        # seen); this one says who is signed in, and ends.
        return ("auth", "list")

    sign_ins: tuple[SignIn, ...] = (WITH_ACCOUNT, *map(with_key, PROVIDERS))

    def sign_in_for(self, name: str | None, account: ClaudeAccount | None = None) -> SignIn | None:
        login = _login(account) if account is not None else None
        if login is not None:
            name = ACCOUNT if login.kind == "oauth" else login.integration
        if name in (None, ACCOUNT):
            return WITH_ACCOUNT
        return with_key(name) if _PROVIDER.fullmatch(name) else None

    def sign_in_args(self) -> tuple[str, ...]:
        return WITH_ACCOUNT.args

    sign_in_steps = WITH_ACCOUNT.steps

    def browser_sign_in_args(self) -> tuple[str, ...]:
        return ()  # the link its code goes with opens in any browser

    browser_sign_in_hint = ""

    opt_in = True  # never an automatic pick until the owner enables it, as Kimi Code's
    limits_from_errors = True  # a key has no usage to read, and an idle sign-in is renewed later
    regions: tuple[str, ...] = ()
    profile: SlotProfile | None = None  # its sign-in names the person, or is a provider's key

    def prepare_slot(self, home: Path, region: str | None) -> None:
        from aisquare.core.agent_adapters import opencode_launch

        opencode_launch.prepare_home(home, opencode_trust.kept(home))

    def by_hand(
        self, home: Path, folder: Path, argv: Sequence[str], env: dict[str, str]
    ) -> AgentStart:
        from aisquare.core.agent_adapters import opencode_launch

        return opencode_launch.by_hand(argv, env, home=home, folder=folder)

    def plain_home(self, home: Path, plain: Mapping[str, str]) -> Path:
        value = plain.get(self.home_env, "").strip()
        if value:
            return paths.expand_user(Path(value))
        return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / AGENT

    def plain_in_use(self, home: Path, plain: Mapping[str, str]) -> bool:
        """By its database: opencode makes every folder it has for a ``--version`` alone."""
        data = Path(plain.get("XDG_DATA_HOME") or home / ".local" / "share") / AGENT
        return (data / (plain.get("OPENCODE_DB") or opencode_home.DATABASE)).is_file()

    def config_dir(self, slot_dir: Path) -> Path:
        return slot_dir

    def transcript_roots(self, config_dir: Path) -> tuple[Path, ...]:
        return (config_dir / opencode_home.JOURNALS,)

    def launched_account(
        self, env: Mapping[str, str], accounts: Sequence[ClaudeAccount]
    ) -> ClaudeAccount | None:
        from aisquare.core.claude_accounts import account_in_home

        return account_in_home(AGENT, env, accounts)

    def identity(
        self, account: ClaudeAccount, *, env: Mapping[str, str] | None = None
    ) -> ClaudeIdentity | None:
        login = _login(account)
        return identity(login) if login is not None else None

    def signed_in(self, account: ClaudeAccount, *, fresh: bool = False) -> bool:
        login = _login(account)
        return login is not None and login.usable

    def subscription(self, account: ClaudeAccount) -> str | None:
        login = _login(account)
        if login is None:
            return None
        said = _go_said(account.config_dir, login)
        return plan(login, go=said[0] if said is not None else None)

    def pays_per_use(self, account: ClaudeAccount) -> bool:
        login = _login(account)
        if login is None or not login.usable:
            return False
        return _by_use(account.config_dir, login, datetime.now(UTC))

    def token_state(self, account: ClaudeAccount) -> str:
        """``ok`` for a key and for a sign-in opencode can renew, ``expired`` once OpenCode
        refused to."""
        try:
            login = current(account.config_dir)
        except LoginUnreadable:
            return "unreadable"
        if login is None:
            return "missing"
        return "ok" if login.usable else "expired"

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
        return None  # its failed turn says so itself, by opencode's own name for the error

    def failed_turn(self, path: Path) -> FailedTurn | None:
        return None  # the plugin reports every turn that failed

    def login_fingerprint(self, account: ClaudeAccount) -> str | None:
        login = current(account.config_dir)
        return login.fingerprint if login is not None and login.usable else None
