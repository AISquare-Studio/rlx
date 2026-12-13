"""Kimi Code-backed Claude Code accounts: add one from a Kimi Code Console key, or refresh its key.

A Kimi slot is a managed Claude Code slot (``core.claude_accounts``) whose provider is Kimi
Code (``core.agent_adapters.claude_provider``, the seam every other module asks). Adding one
takes no sign-in session: the key is checked against Kimi first (:func:`check_key`, this
module's own), and only a key Kimi takes makes a slot. Then, in the new slot alone (the
add every provider shares, ``services.provider_slots``):

- the marker records the provider (region, base URL, model, the key's file);
- the key goes into a 0600 file beside it, and nowhere else;
- ``settings.json`` carries Kimi's Claude Code configuration and an ``apiKeyHelper`` that
  reads the file, so the key is in no settings file;
- ``.claude.json`` answers Claude Code's first-run questions (its onboarding), so the first
  session starts at the prompt: with a key helper and no ``ANTHROPIC_API_KEY`` there is no
  "use this API key?" question to answer, and no login screen;
- the plain claude's permissions (``allow``, ``ask``, ``deny``, ``additionalDirectories``)
  are merged into its ``settings.json`` (``core.claude_sharing.merge_permissions``): its
  sessions run in acceptEdits, so a shell command no rule covers would wait for a person,
  and its settings can never link to the plain claude's as an Anthropic slot's can, since
  they decide its login. ``accounts settings --sync`` and ``[accounts] share_settings`` merge
  them again;
- rlx's hooks are installed, as in any slot (``complete_sign_in``).

Anything that fails after the slot was made takes the slot away again: a refused key, or a
write that failed, leaves no slot behind.

Re-adding (``accounts add --kimi`` while a Kimi slot exists) or naming a slot refreshes that
slot's key, and its region or model when given, in place: the same number, the same hooks,
the same transcripts. A region or model not given is the slot's own: its region is the one
asked first, and its model is kept.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from aisquare.core.agent_adapters import claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.types import UsageFetch
from aisquare.models import ClaudeAccount
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import provider_slots

ONBOARDED: Mapping[str, Any] = provider_slots.ONBOARDED

KimiError = provider_slots.ProviderError
"""Why a Kimi account was not added or refreshed, in words for the terminal (every
provider's, ``services.provider_slots``)."""

KeyRejected = provider_slots.KeyRejected
"""Kimi answered that the key is not a Kimi Code key it takes."""

KimiUnreachable = provider_slots.Unreachable
"""Kimi could not be asked: the network, TLS or Kimi itself failed."""

KimiAdded = provider_slots.Added
"""What :func:`add` did: the slot's status, whether it was an existing slot refreshed, and
what could not be done beside it (the plain claude's permissions not merged in)."""


def clean_key(raw: str) -> str:
    """The key as typed or read: one token, whitespace around it dropped. :class:`KimiError`
    for an empty one, or one with whitespace or control characters inside: nothing to send."""
    return provider_slots.clean_key(raw, source=provider_core.KIMI_ROW.key_source)


def check_key(
    key: str,
    region: str | None = None,
    *,
    fetch: UsageFetch | None = None,
    first: str | None = None,
) -> str:
    """The region whose Kimi Code endpoint takes ``key``: ``region`` alone when named, else
    ``first`` (a refreshed slot's own region), then the others in their order, the global one
    before China's (``claude_provider.REGIONS``). One authenticated ``GET {base}/v1/models``
    each, the request every read of Kimi makes (``claude_kimi.ask``), read as each of them
    reads it (``KimiAnswer.reading``). :class:`KeyRejected` when every region asked refuses
    the key itself (a 401, or a 403 that is Kimi's own authentication error),
    :class:`KimiUnreachable` when none could say: no answer, an edge's 403, a 5xx. The key is
    sent and never said: no message here quotes it."""
    get = fetch or accounts_service.http_get
    regions = (
        [region]
        if region is not None
        else sorted(provider_core.REGIONS, key=lambda name: name != first)
    )
    refused: list[str] = []
    failed: list[str] = []
    for name in regions:
        answer = claude_kimi.ask(
            provider_core.REGIONS[name], claude_kimi.MODELS_PATH, key, fetch=get
        )
        reading = answer.reading
        if reading == "answered":
            return name
        if reading == "refused":
            refused.append(answer.host)
        elif answer.error is not None:  # the network, a timeout, TLS: Kimi was not asked
            failed.append(f"{answer.host}: {_reason(answer.error)}")
        else:
            failed.append(f"{answer.host}: HTTP {answer.status}")
    if refused and not failed:
        where = " and ".join(refused)
        raise KeyRejected(
            f"Kimi refused the key ({where}) — use a key from the Kimi Code Console "
            "(kimi.com/code/console or kimi.ai/code/console); a Kimi Open Platform key "
            "(platform.moonshot) does not work here"
        )
    said = "; ".join([*(f"{host}: refused the key" for host in refused), *failed])
    raise KimiUnreachable(f"the key could not be checked with Kimi ({said}) — nothing was added")


def _reason(exc: BaseException) -> str:
    reason = getattr(exc, "reason", None)
    return str(reason if reason is not None else exc) or type(exc).__name__


def kimi_accounts() -> list[ClaudeAccount]:
    """Every Kimi-backed slot, lowest first."""
    return provider_slots.provider_accounts(provider_core.KIMI)


def _target(slot: str | None, *, new: bool) -> ClaudeAccount | None:
    """The slot an add refreshes in place, or ``None`` for a new one
    (``provider_slots.target``): the slot named, else the one Kimi slot there is (re-adding
    replaces its key). Two or more and none named is refused: which one is the human's to
    say."""
    return provider_slots.target(provider_core.KIMI, slot, new=new)


def add(
    key: str,
    *,
    region: str | None = None,
    model: str | None = None,
    slot: str | None = None,
    new: bool = False,
    fetch: UsageFetch | None = None,
) -> KimiAdded:
    """Add a Kimi-backed Claude Code account from ``key``, or refresh one's key in place.

    The key is checked first (:func:`check_key`): nothing is made or changed before Kimi
    takes it. A new slot that fails to be written is taken away again
    (``provider_slots.make``). ``model`` is one of ``claude_provider.KIMI_MODELS`` (default
    ``k3.1-pro``; a refresh keeps the slot's)."""
    key = clean_key(key)
    if region is not None and region not in provider_core.REGIONS:
        raise KimiError(f"no Kimi region {region!r} — {' or '.join(provider_core.REGIONS)}")
    if model is not None and model not in provider_core.CONTEXT_WINDOWS:
        raise KimiError(f"no Kimi model {model!r} — {' or '.join(provider_core.KIMI_MODELS)}")
    target = _target(slot, new=new)
    current = provider_core.provider_of(target) if target is not None else None
    found = check_key(key, region, fetch=fetch, first=current.region if current else None)
    if target is not None:
        kept = model or (current.model if current is not None else provider_core.DEFAULT_MODEL)
    else:
        kept = model or provider_core.DEFAULT_MODEL
    # `write_slot` looked up at the call: a test stands in for it there.
    return provider_slots.make(
        target,
        lambda account, onboard: write_slot(
            account, key, region=found, model=kept, onboard=onboard
        ),
    )


def write_slot(
    account: ClaudeAccount, key: str, *, region: str, model: str, onboard: bool = True
) -> tuple[str, ...]:
    """Make ``account`` a Kimi slot, or bring one up to date (``provider_slots.write_slot``):
    the key's file, the marker's provider, its settings (everything else in them kept, rlx's
    hooks among it) with the plain claude's permissions merged in, and, for a new slot
    (``onboard``), its first-run answers. The key first: a slot whose marker says Kimi always
    has its key. What could not be done beside it, in words (the permissions not merged: the
    slot is made all the same)."""
    return provider_slots.write_slot(
        account, key, provider=provider_core.KIMI, region=region, model=model, onboard=onboard
    )
