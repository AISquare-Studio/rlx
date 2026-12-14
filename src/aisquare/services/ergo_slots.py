"""Amazon Ergo Claude Code accounts: add one from an Amazon Bedrock API key, or refresh its key.

An Ergo slot is a managed Claude Code slot whose provider is Amazon Ergo on Amazon Bedrock
(``core.agent_adapters.claude_provider``'s second row), reached through rlx's own local bridge
(``services.provider_bridge``): Bedrock serves no Anthropic Messages API for Ergo. Adding one
takes no sign-in session. The key (a long-term Bedrock API key, made in the Bedrock console
for one AWS Region) is checked with Bedrock first, in the Region and on the inference profile
the person chose (:func:`check_key`), and only a key Bedrock takes makes a slot; then the add
every provider shares (``services.provider_slots``) writes it, the slot's settings naming its
bridge.

Re-adding (``accounts add --ergo`` while one Ergo slot exists) or naming a slot (``--slot``)
replaces that slot's key in place, and its Region or profile when given: the same number, the
same hooks, the same transcripts. A Region or profile not given is the slot's own (a new
slot's: ``us-west-2`` and the global profile).
"""

from __future__ import annotations

from aisquare.core.agent_adapters import claude_ergo
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.models import ClaudeAccount
from aisquare.services import provider_bridge, provider_slots

ErgoError = provider_slots.ProviderError
KeyRejected = provider_slots.KeyRejected
ErgoUnreachable = provider_slots.Unreachable
ErgoAdded = provider_slots.Added


def clean_key(raw: str) -> str:
    """The key as typed or read (``provider_slots.clean_key``), in Bedrock's words."""
    return provider_slots.clean_key(raw, source=provider_core.ERGO_ROW.key_source)


def ergo_accounts() -> list[ClaudeAccount]:
    """Every Ergo slot, lowest first."""
    return provider_slots.provider_accounts(provider_core.ERGO)


def route(
    region: str | None, profile: str | None, current: ClaudeAccount | None
) -> tuple[str, str]:
    """The AWS Region and profile an add uses: each as given (a profile by its name, ``us``, or
    its id, ``us.amazon.ergo-1.0``), else the refreshed slot's own, else the defaults
    (``us-west-2``, ``global``). :class:`ErgoError` for a Region or profile
    that cannot serve Ergo (``claude_provider.ergo_misfit``), before any request."""
    own = provider_core.provider_of(current) if current is not None else None
    chosen_region = (region or "").strip().lower() or (
        own.region if own is not None else provider_core.ERGO_DEFAULT_REGION
    )
    given = (profile or "").strip().lower()
    chosen_profile = (
        provider_core.ergo_profile(given)
        or given
        or (
            (own.profile or provider_core.ERGO_DEFAULT_PROFILE)
            if own is not None
            else provider_core.ERGO_DEFAULT_PROFILE
        )
    )
    misfit = provider_core.ergo_misfit(chosen_region, chosen_profile)
    if misfit is not None:
        raise ErgoError(misfit)
    return chosen_region, chosen_profile


def check_key(key: str, region: str, profile: str) -> tuple[str, ...]:
    """Ask Bedrock whether ``key`` works for Ergo's ``profile`` in ``region`` (the bridge's own
    check, one tiny streamed request: ``provider_bridge.check_key``), before anything is made;
    what to say beside the add when it does (a throttle still proves the key; a short-term key
    ends soon). :class:`KeyRejected` when Bedrock refuses the key (``KeyCheck.key_refused``,
    under whatever status) or its permissions (401, 403), :class:`ErgoUnreachable` when it
    could not be asked, :class:`ErgoError` for any other refusal (the Region or profile); each
    in AWS's own words, then what they mean (``claude_ergo.key_check_words``). The key is sent
    and never said."""
    try:
        found = provider_bridge.check_key(key, region, profile)
    except provider_bridge.BridgeDown:
        raise
    except ValueError as exc:  # the bridge's own refusal to send it: nothing was sent
        raise ErgoError(f"{exc} — nothing was sent, nothing was added") from None
    notes = claude_ergo.key_notes(key)
    if claude_ergo.key_check_taken(found.status, found.code, found.message):
        return (claude_ergo.THROTTLED_AT_ADD, *notes)  # the key read, its quota spent
    if found.ok:
        return notes
    said = claude_ergo.key_check_words(
        found.status,
        found.code,
        found.message,
        region=region,
        profile=profile,
        key_refused=found.key_refused,
    )
    if found.status is None:
        raise ErgoUnreachable(said)
    if found.key_refused or found.status in (401, 403):
        # The bridge's reading of the key first: Bedrock refuses a malformed or expired key
        # under a 400 too, and that is the key's to fix, not the Region's or profile's.
        raise KeyRejected(said)
    raise ErgoError(said)


def add(
    key: str,
    *,
    region: str | None = None,
    profile: str | None = None,
    slot: str | None = None,
    new: bool = False,
) -> ErgoAdded:
    """Add an Amazon Ergo Claude Code account from a Bedrock API ``key``, or refresh one's key
    in place. The key is checked first (:func:`check_key`): nothing is made or changed before
    Bedrock takes it. A new slot that fails to be written (its bridge that would not start
    among it) is taken away again (``provider_slots.make``)."""
    key = clean_key(key)
    target = provider_slots.target(provider_core.ERGO, slot, new=new)
    chosen_region, chosen_profile = route(region, profile, target)
    said = check_key(key, chosen_region, chosen_profile)
    model = provider_core.ERGO_PROFILES[chosen_profile]

    def write(account: ClaudeAccount, onboard: bool) -> tuple[str, ...]:
        notes = provider_slots.write_slot(
            account,
            key,
            provider=provider_core.ERGO,
            region=chosen_region,
            model=model,
            onboard=onboard,
        )
        return (*said, *notes)

    return provider_slots.make(target, write)
