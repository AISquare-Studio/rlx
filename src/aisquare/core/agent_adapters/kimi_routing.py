"""Which agent and which account run a Kimi model: decision 105 (manager, on #854).

A Kimi model id (``claude_kimi.is_kimi_model``: ``k3.1-pro``, ``kimi-code/k3.1-pro``…) is served
by two agents: Claude Code through a Kimi-backed slot (Route A, released in 0.10.3) and the
beta Kimi Code CLI. Both claim it (``AgentAdapter.claims_model``), so ``model_owner`` names
neither, as it named no agent for one before the CLI came. A bare ``--model k3.1-pro`` never
moves to the beta agent by itself. A launch that names a Kimi model and no agent
(:func:`agent_for`) runs:

1. Kimi Code CLI when the default agent is it (``[agents] default``; a role binding,
   ``--agent`` and a project default name the agent above this rung);
2. else Claude Code, when a Kimi-backed slot is enabled (not disabled, and opted in to
   automatic selection: ``accounts enable``);
3. else Kimi Code CLI, when one of its own slots is enabled (not disabled, and in automatic
   selection: ``auto_selectable``, which a Kimi Code CLI slot is in only once the owner opted
   it in, ``accounts enable``, decision 100);
4. else nowhere: a plain refusal (:func:`no_account`) naming the Kimi accounts here that are
   out of automatic selection and the command that enables one, or, with none, both ways to
   add one.

And never on an account that does not run it (:func:`runs_on`): a Kimi model runs on a
Kimi-backed Claude Code slot or a Kimi Code CLI one, never an Anthropic or a Codex account
(:func:`account_refusal`, :func:`agent_refusal`). An agent that runs others' models
(``capabilities.runs_others_models``) runs Kimi's by their provider's name where it is named: a
plan of Kimi's is one of its providers. Any other model is no concern of this module's: every
answer here is the one before it for those.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from aisquare.core import program as prog
from aisquare.core.agent_adapters.claude_kimi import auto_selectable, is_kimi_model
from aisquare.core.agent_adapters.claude_provider import is_kimi
from aisquare.core.agent_adapters.types import AgentAdapter
from aisquare.models import ClaudeAccount

ADD_KIMI_BACKED = ("accounts", "add", "--kimi")
"""Route A's command for a Kimi-backed Claude Code slot."""
ADD_KIMI_CLI = ("accounts", "add", "--agent", "kimi")
"""Kimi Code CLI's own slot (#111's accounts half)."""


def _claude_code() -> str:
    from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter

    return ClaudeCodeAdapter.id


def _kimi_cli() -> str:
    from aisquare.core.agent_adapters.kimi import KimiAdapter

    return KimiAdapter.id


def _cli_offered() -> bool:
    """Whether Kimi Code CLI is one this install offers (its experimental switch,
    ``agent_adapters.offered``): off, no launch is routed to it and no refusal names it."""
    from aisquare.core.agent_adapters import offered

    return offered(_kimi_cli())


def kimi_model(model: str | None) -> bool:
    """Whether ``model`` is a Kimi model, the one this module routes."""
    return bool(model) and is_kimi_model(str(model))


def _runs_any(agent: str) -> bool:
    """Whether ``agent`` runs others' models (``capabilities.runs_others_models``)."""
    from aisquare.core.agent_adapters import get_adapter

    try:
        return get_adapter(agent).capabilities.runs_others_models
    except ValueError:  # an agent this install does not know
        return False


def runs_on(account: ClaudeAccount, model: str | None) -> bool:
    """Whether ``account`` may run ``model``: any account any other model; a Kimi model only a
    Kimi-backed Claude Code slot (``claude_provider.is_kimi``: never another provider's, an
    Amazon Ergo slot), a Kimi Code CLI slot or one of an agent that runs others' models."""
    if not kimi_model(model):
        return True
    return account.agent == _kimi_cli() or is_kimi(account) or _runs_any(account.agent)


def home_runs(agent: str, model: str | None) -> bool:
    """Whether ``agent`` run on no slot (its own home, this shell's login) may run ``model``:
    Kimi Code CLI's runs a Kimi model, and one's that runs others' models; Claude Code's and
    Codex's are no Kimi account."""
    return not kimi_model(model) or agent == _kimi_cli() or _runs_any(agent)


def model_refusal(adapter: AgentAdapter, model: str | None) -> str | None:
    """Why the agent ``adapter`` cannot run ``model`` (Codex a Kimi model: it claims none,
    ``AgentAdapter.claims_model``); ``None`` where it can, and for every other model."""
    if model is None or not kimi_model(model) or adapter.claims_model(model):
        return None
    return agent_refusal(adapter.label, model)


def _enabled_kimi_backed(account: ClaudeAccount) -> bool:
    return (
        account.agent == _claude_code()
        and not account.disabled
        and is_kimi(account)
        and auto_selectable(account)
    )


def _enabled_kimi_cli(account: ClaudeAccount) -> bool:
    return account.agent == _kimi_cli() and not account.disabled and auto_selectable(account)


def _kimi_account(account: ClaudeAccount) -> bool:
    """Whether ``account`` runs Kimi models, enabled or not: a Kimi-backed Claude Code slot or
    a Kimi Code CLI one."""
    return account.agent == _kimi_cli() or (account.agent == _claude_code() and is_kimi(account))


def agent_for(model: str, *, default: str | None, accounts: Iterable[ClaudeAccount]) -> str:
    """The agent a launch that names the Kimi model ``model`` and no agent runs (the module's
    rule, 1 to 3); ``ValueError`` with :func:`no_account`'s words where nothing runs it."""
    if default == _kimi_cli():
        return _kimi_cli()
    listed = list(accounts)
    if any(_enabled_kimi_backed(account) for account in listed):
        return _claude_code()
    native = _cli_offered()
    if native and any(_enabled_kimi_cli(account) for account in listed):
        return _kimi_cli()
    raise ValueError(
        no_account(
            model,
            [a for a in listed if _kimi_account(a) and (native or a.agent != _kimi_cli())],
        )
    )


def _slots(numbers: Sequence[int]) -> str:
    """``slot 2``, ``slots 2 and 5``, ``slots 2, 5 and 7``."""
    if len(numbers) == 1:
        return f"slot {numbers[0]}"
    named = [str(number) for number in numbers]
    return f"slots {', '.join(named[:-1])} and {named[-1]}"


def no_account(model: str, off: Sequence[ClaudeAccount] = ()) -> str:
    """The refusal of a Kimi model no enabled account here runs: the Kimi accounts ``off``
    automatic selection (disabled, or never opted in) named, with the command that enables
    one (``accounts enable``, which does both); with none, both ways to add one."""
    head = f"{model!r} is a Kimi model, and no enabled account here runs one: "
    if off:
        slots = [account.slot for account in off]
        first = str(slots[0])
        one = len(slots) == 1
        return (
            head
            + f"{_slots(slots)} {'runs' if one else 'run'} Kimi models but "
            + f"{'is' if one else 'are'} out of automatic selection — "
            + prog.shell_advice(
                f"{prog.words('accounts', 'enable', first)}"
                + ("" if one else " (or another of them)")
                + (
                    f", or name it with --account {first}"
                    if one
                    else ", or name one with --account"
                ),
                app=(
                    "turn it on in Accounts (Enable), or choose it as the Account"
                    if one
                    else "turn one on in Accounts (Enable), or choose one as the Account"
                ),
            )
        )
    if not _cli_offered():  # its experimental switch is off: the one way here is Route A's
        return (
            head
            + "Claude Code runs it on a Kimi-backed slot — "
            + prog.shell_advice(
                f"add one ({prog.words(*ADD_KIMI_BACKED)}, then {prog.word()} accounts enable "
                "<slot>), or name another model",
                app="add one (the ▾ beside + Add, then Kimi Code, on the Accounts page), or "
                "choose another Model",
            )
        )
    return (
        head
        + "Claude Code runs it on a Kimi-backed slot, Kimi Code CLI (experimental) on a slot of "
        "its own — "
        + prog.shell_advice(
            f"add one ({prog.words(*ADD_KIMI_BACKED)}, then {prog.word()} accounts enable "
            f"<slot>; or {prog.words(*ADD_KIMI_CLI)}), or name another model",
            app="add one (the ▾ beside + Add, on the Accounts page), or choose another Model",
        )
    )


def account_refusal(account: ClaudeAccount, model: str) -> str:
    """Why ``account``, which a flag, a role binding or a project default named, cannot run the
    Kimi model ``model``."""
    where = (
        "a Kimi-backed Claude Code slot or a Kimi Code CLI one"
        if _cli_offered()
        else "a Kimi-backed Claude Code slot"
    )
    return (
        f"slot {account.slot} is not a Kimi account, and {model!r} is a Kimi model: it runs "
        f"on {where}, never on another provider's "
        "account — "
        + prog.shell_advice(
            "name one with --account, or another model",
            app="choose a Kimi account, or another Model",
        )
    )


def agent_refusal(label: str, model: str) -> str:
    """Why the agent ``label`` names cannot run the Kimi model ``model`` (Codex)."""
    runs = (
        "Claude Code runs one on a Kimi-backed slot, Kimi Code CLI (experimental) on its own"
        if _cli_offered()
        else "Claude Code runs one on a Kimi-backed slot"
    )
    return f"{label} does not run Kimi models ({model!r}): {runs} — " + prog.shell_advice(
        "pass --agent, or name another model", app="choose another Agent"
    )
