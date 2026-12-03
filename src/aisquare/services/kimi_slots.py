"""Kimi Code-backed Claude Code accounts: add one from a Kimi Code Console key, or refresh its key.

A Kimi slot is a managed Claude Code slot (``core.claude_accounts``) whose provider is Kimi
Code (``core.agent_adapters.claude_provider``, the seam every other module asks). Adding one
takes no sign-in session: the key is checked against Kimi first, and only a key Kimi takes
makes a slot. Then, in the new slot alone:

- the marker records the provider (region, base URL, model, the key's file);
- the key goes into a 0600 file beside it, and nowhere else;
- ``settings.json`` carries Kimi's Claude Code configuration and an ``apiKeyHelper`` that
  reads the file, so the key is in no settings file;
- ``.claude.json`` answers Claude Code's first-run questions (its onboarding), so the first
  session starts at the prompt: with a key helper and no ``ANTHROPIC_API_KEY`` there is no
  "use this API key?" question to answer, and no login screen;
- rlx's hooks are installed, as in any slot (``complete_sign_in``).

Anything that fails after the slot was made takes the slot away again: a refused key, or a
write that failed, leaves no slot behind.

Re-adding (``accounts add --kimi`` while a Kimi slot exists) or naming a slot refreshes that
slot's key, and its region or model when given, in place: the same number, the same hooks,
the same transcripts.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aisquare.core import atomic
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.models import ClaudeAccount, ClaudeAccountStatus
from aisquare.services import claude_accounts as accounts_service

CHECK_TIMEOUT_SECONDS = 15.0
"""How long one region's key check may take."""

ONBOARDED: Mapping[str, Any] = {"hasCompletedOnboarding": True}
"""What a Kimi slot's first ``.claude.json`` says: onboarding done, so Claude Code opens at its
prompt. Measured with Claude Code 2.1.335 (2026-12-03) in a scratch config dir: without it the
first session opens on the theme picker; with it and the key helper, straight at the prompt
(no API-key or login question). Folder trust is asked as on any slot, and shared to it as to
any slot (``core.claude_sharing``)."""

Fetch = Callable[[str, Mapping[str, str], float], tuple[int, bytes, Mapping[str, str]]]


class KimiError(accounts_service.AccountsError):
    """Why a Kimi account was not added or refreshed, in words for the terminal."""


class KeyRejected(KimiError):
    """Kimi answered that the key is not a Kimi Code key it takes."""


class KimiUnreachable(KimiError):
    """Kimi could not be asked: the network, TLS or Kimi itself failed."""


@dataclass(frozen=True)
class KimiAdded:
    """What :func:`add` did: the slot's status, and whether it was an existing slot refreshed."""

    status: ClaudeAccountStatus
    refreshed: bool


def _http_get(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes, Any]:
    return accounts_service._http_get(url, headers, timeout)


def clean_key(raw: str) -> str:
    """The key as typed or read: one token, whitespace around it dropped. :class:`KimiError`
    for an empty one, or one with whitespace or control characters inside: nothing to send."""
    key = raw.strip()
    if not key:
        raise KimiError("no key was given — paste the key from the Kimi Code Console")
    if any(ch.isspace() or not ch.isprintable() for ch in key):
        raise KimiError(
            "that is not one key: it has spaces, line breaks or control characters inside"
        )
    if not key.isascii():
        # A key is ASCII; a pasted one cut short ends in '…'. Said here, not by the HTTP
        # layer, which cannot put it in a header and read as a network failure.
        raise KimiError(
            "that is not a whole key: it has a character no key has (a '…' where it was "
            "cut short?) — copy it again from the Kimi Code Console"
        )
    return key


def check_key(key: str, region: str | None = None, *, fetch: Fetch | None = None) -> str:
    """The region whose Kimi Code endpoint takes ``key``: ``region`` alone when named, else
    the global one, then China's (``claude_provider.REGIONS``). One authenticated
    ``GET {base}/v1/models`` each. :class:`KeyRejected` when every region asked refuses it
    (401 or 403), :class:`KimiUnreachable` when none could say. The key is sent and never
    said: no message here quotes it."""
    get = fetch or _http_get
    regions = [region] if region is not None else list(provider_core.REGIONS)
    refused: list[str] = []
    failed: list[str] = []
    for name in regions:
        base = provider_core.REGIONS[name]
        url = base.rstrip("/") + "/v1/models"
        headers = {
            "Authorization": f"Bearer {key}",
            "x-api-key": key,
            "Accept": "application/json",
            "User-Agent": "rlx-accounts",
        }
        try:
            status, _body, _headers = get(url, headers, CHECK_TIMEOUT_SECONDS)
        except Exception as exc:  # urllib's URLError, a timeout, TLS: Kimi was not asked
            failed.append(f"{_host(base)}: {_reason(exc)}")
            continue
        if 200 <= status < 300:
            return name
        if status in (401, 403):
            refused.append(_host(base))
        else:
            failed.append(f"{_host(base)}: HTTP {status}")
    if refused and not failed:
        where = " and ".join(refused)
        raise KeyRejected(
            f"Kimi refused the key ({where}) — use a key from the Kimi Code Console "
            "(kimi.com/code/console or kimi.ai/code/console); a Kimi Open Platform key "
            "(platform.moonshot) does not work here"
        )
    said = "; ".join([*(f"{host}: refused the key" for host in refused), *failed])
    raise KimiUnreachable(f"the key could not be checked with Kimi ({said}) — nothing was added")


def _host(base: str) -> str:
    return base.split("//", 1)[-1].split("/", 1)[0]


def _reason(exc: Exception) -> str:
    reason = getattr(exc, "reason", None)
    return str(reason if reason is not None else exc) or type(exc).__name__


def kimi_accounts() -> list[ClaudeAccount]:
    """Every Kimi-backed slot, lowest first."""
    return [a for a in core.managed_accounts() if provider_core.is_kimi(a)]


def _target(slot: str | None, *, new: bool) -> ClaudeAccount | None:
    """The slot an add refreshes in place, or ``None`` for a new one: the slot named, else
    the one Kimi slot there is (re-adding replaces its key). Two or more and none named is
    refused: which one is the human's to say."""
    if slot is not None:
        account = accounts_service.resolve(slot)
        if not provider_core.is_kimi(account):
            raise KimiError(
                f"slot {account.slot} is not a Kimi account — its key cannot be replaced; "
                "add a Kimi account without --slot"
            )
        return account
    if new:
        return None
    existing = kimi_accounts()
    if len(existing) > 1:
        slots = ", ".join(str(a.slot) for a in existing)
        raise KimiError(
            f"there are several Kimi accounts (slots {slots}) — name the one whose key this "
            "replaces with --slot, or add another with --new"
        )
    return existing[0] if existing else None


def add(
    key: str,
    *,
    region: str | None = None,
    model: str | None = None,
    slot: str | None = None,
    new: bool = False,
    fetch: Fetch | None = None,
) -> KimiAdded:
    """Add a Kimi-backed Claude Code account from ``key``, or refresh one's key in place.

    The key is checked first (:func:`check_key`): nothing is made or changed before Kimi
    takes it. A new slot that fails to be written is taken away again. ``model`` is one of
    ``claude_provider.KIMI_MODELS`` (default ``k3.1-pro``; a refresh keeps the slot's)."""
    key = clean_key(key)
    if region is not None and region not in provider_core.REGIONS:
        raise KimiError(f"no Kimi region {region!r} — {' or '.join(provider_core.REGIONS)}")
    if model is not None and model not in provider_core.CONTEXT_WINDOWS:
        raise KimiError(f"no Kimi model {model!r} — {' or '.join(provider_core.KIMI_MODELS)}")
    target = _target(slot, new=new)
    found = check_key(key, region, fetch=fetch)
    if target is not None:
        current = provider_core.provider_of(target)
        kept = model or (current.model if current is not None else provider_core.DEFAULT_MODEL)
        write_slot(target, key, region=found, model=kept, onboard=False)
        return KimiAdded(status=accounts_service.complete_sign_in(target), refreshed=True)
    agent = provider_core.host_agent()
    if not accounts_service.install(agent).installed:
        raise accounts_service.not_installed(agent)
    account = core.create_account(agent)
    try:
        write_slot(account, key, region=found, model=model or provider_core.DEFAULT_MODEL)
        status = accounts_service.complete_sign_in(account)
    except BaseException:
        core.discard_account(account)
        raise
    return KimiAdded(status=status, refreshed=False)


def write_slot(
    account: ClaudeAccount, key: str, *, region: str, model: str, onboard: bool = True
) -> None:
    """Make ``account`` a Kimi slot, or bring one up to date: the key's file, the marker's
    provider, its settings (everything else in them kept, rlx's hooks among it) and, for a
    new slot (``onboard``), its first-run answers. The key first: a slot whose marker says
    Kimi always has its key."""
    record = provider_core.marker_record(region, model)
    key_path = account.config_dir / record["key_file"]
    provider_core.write_key(key_path, key)
    marker = account.config_dir / core.MARKER
    data = _json_object(marker)
    data[provider_core.MARKER_FIELD] = record
    atomic.write_replacing(marker, provider_core.dump(data))
    provider = provider_core.provider_of(account)
    if provider is None:  # just written: only a marker that cannot be read again
        raise KimiError(f"slot {account.slot}'s marker could not be read back after writing")
    settings = sharing.settings_path(account)
    if settings.is_symlink():
        settings.unlink()  # never write the key helper through a link into another file
    merged = provider_core.apply_settings(_json_object(settings), provider)
    atomic.write_replacing(settings, provider_core.dump(merged), keep_mode=False)
    if onboard:
        first = core.claude_json_path(account)
        answers = {**_json_object(first), **ONBOARDED}
        atomic.write_replacing(first, json.dumps(answers, indent=2) + "\n", owner_only=True)


def _json_object(path: Any) -> dict[str, Any]:
    try:
        loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise KimiError(f"{path} could not be read ({exc})") from exc
    if not isinstance(loaded, dict):
        raise KimiError(f"{path} holds no JSON object")
    return loaded
