"""What a provider-backed Claude Code slot answers, by its provider: one door for every caller.

``claude_provider`` says whether a slot is another provider's and which (its table's row);
``claude_kimi`` and ``claude_ergo`` answer what is each provider's own (models and effort,
usage or spend, limits, the doctor's checks). A caller that holds an account or a slot's
provider asks here, and never branches on a provider's name itself: a third row is then a row
of the table and a module of its own, not a hunt through every caller.
"""

from __future__ import annotations

from datetime import datetime

from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_ergo, claude_kimi
from aisquare.core.agent_adapters import claude_provider as provider_core
from aisquare.core.agent_adapters.claude_provider import ModelRules, SlotProvider
from aisquare.core.agent_adapters.types import UsageFetch
from aisquare.models import ClaudeAccount, ClaudeUsage


def rules(provider: SlotProvider) -> ModelRules:
    """The provider's model and effort rules (``claude_kimi.RULES``, ``claude_ergo.RULES``)."""
    return claude_ergo.RULES if provider.name == provider_core.ERGO else claude_kimi.RULES


def launch_argv(
    provider: SlotProvider, args: list[str], env: dict[str, str], *, slot: int | None = None
) -> tuple[list[str], tuple[str, ...]]:
    """A launch's ``args`` (its argv after the binary) and ``env`` as the provider's slot runs
    them (``claude_provider.map_launch_args`` with its :func:`rules`;
    ``claude_provider.ModelRefused`` before anything starts), with what the launch says of the
    change. A shell's ``MAX_THINKING_TOKENS=0`` is dropped for a model that only answers with
    thinking on (K3.1 Pro; Ergo, which always reasons)."""
    if provider.name == provider_core.KIMI:
        return claude_kimi.launch_argv(provider, args, env, slot=slot)
    out, chosen = provider_core.map_launch_args(args, provider, rules(provider), slot=slot)
    dropped = claude_kimi.drop_thinking_off(env)
    notes = (
        *chosen.notes,
        *(f"{name} dropped: {chosen.model} answers only with thinking on" for name in dropped),
    )
    return out, notes


def refusal(account: ClaudeAccount, models: list[str | None]) -> str | None:
    """Why ``account``'s provider cannot run one of ``models``; ``None`` when it can, or for an
    account of Anthropic's."""
    return claude_kimi.refusal(account, models) or claude_ergo.refusal(account, models)


def usage(account: ClaudeAccount, *, now: datetime | None, fetch: UsageFetch) -> ClaudeUsage | None:
    """``account``'s reading by its provider's own reader (Kimi's windows, Ergo's spend);
    ``None`` for an account of Anthropic's, whose reader is Claude Code's."""
    found = claude_kimi.account_usage(account, now=now, fetch=fetch)
    if found is not None:
        return found
    return claude_ergo.account_usage(account, now=now)


def plan_label(account: ClaudeAccount) -> str | None:
    """What a provider-backed slot's plan cell reads: Kimi's tier (``claude_kimi.plan_label``),
    or ``Amazon Ergo · pay per token`` for Ergo (``claude_ergo.PLAN``); ``None`` for an account
    of Anthropic's."""
    provider = provider_core.provider_of(account)
    if provider is None:
        return None
    if provider.name == provider_core.ERGO:
        return claude_ergo.PLAN
    return claude_kimi.plan_label(account)


def key_file_reason(provider: SlotProvider) -> str:
    """Why the slot has no key to send, in its provider's words."""
    if provider.name == provider_core.ERGO:
        return claude_ergo.key_file_reason(provider)
    return claude_kimi.key_file_reason(provider)


def no_key(provider: SlotProvider) -> str:
    """``no Kimi Code key in the slot``, ``no Amazon Bedrock key in the slot``."""
    return claude_ergo.NO_KEY if provider.name == provider_core.ERGO else claude_kimi.NO_KEY


def rekey_fix(provider: SlotProvider, slot: int | None) -> str:
    """The one way to give the slot a good key, at a shell or in asq."""
    if provider.name == provider_core.ERGO:
        return claude_ergo.rekey_fix(slot)
    return claude_kimi.rekey_fix(slot)


def enabled_note(account: ClaudeAccount) -> str | None:
    """What enabling a slot that waits for its owner's opt-in also did (it put it in automatic
    selection), said after "enabled": a provider-backed one's, or that of an agent whose slots
    all wait (``AgentAccounts.opt_in``). ``None`` for any other."""
    provider = provider_core.provider_of(account)
    if provider is None:
        if not core.kind(account.agent).opt_in:
            return None
        return f"it runs on {core.agent_label(account.agent)}, and is now in automatic selection"
    if provider.name == provider_core.KIMI:
        return claude_kimi.ENABLED_NOTE
    return f"it runs on {provider.spec.service}, and is now in automatic selection"


def is_provider_model(model: str | None) -> bool:
    """Whether ``model`` is another provider's id (Kimi's, Ergo's): off every model ladder, as
    a provider-backed slot runs its own for every rung."""
    return claude_kimi.is_kimi_model(model) or provider_core.is_ergo_model(model)
