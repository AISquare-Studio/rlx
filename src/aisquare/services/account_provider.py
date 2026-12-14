"""Where a launch's model traffic goes when its account is another provider's: a Kimi Code-backed
Claude Code slot in the fleet (task #94).

A Kimi slot is an ordinary Claude Code slot (``core.agent_adapters.claude_provider`` is the one
place that says a slot is Kimi-backed): the agent is still Claude Code, so spawn, tell, stop,
restart and resume, the hooks, the board and the captain hold on it unchanged. Four things do
not come with it, and this module answers each, for every launching seam alike:

- **Explainability tracing.** The proxy forwards to the Anthropic API. Measured on Claude Code
  2.1.335 against two local capture servers: the slot's ``settings.json`` ``env`` wins over
  the process environment's ``ANTHROPIC_BASE_URL``, so traffic still went to the slot's host,
  while the process environment's ``ANTHROPIC_CUSTOM_HEADERS`` was sent there too: tracing
  wired on a Kimi slot would hand the workspace key to Kimi. And a shell's ``ANTHROPIC_API_KEY``
  went to the slot's host as ``x-api-key``, beside the slot's own key. So tracing stands aside
  (:func:`tracing_refusal`, asked by ``explainability.wire_session``) and a launch onto a Kimi
  slot carries none of those variables (:func:`scrub`).
- **Remote Control**, which Claude Code refuses behind any host but the Anthropic API
  (:func:`remote_control_refusal`).
- **A direct call to the Anthropic API** from a Kimi session's environment (persona import's
  api engine): the SDK would follow the inherited base URL to Kimi with an Anthropic key, so
  it is refused (:func:`anthropic_api_refusal`).
- **Moving a session between providers.** A conversation's thinking is signed by the provider
  that wrote it and its model ids are that provider's: Kimi's would be refused by Anthropic,
  and an Anthropic id sent to Kimi falls back silently to another model. ``fleet switch`` is
  refused across providers (:func:`crossing`); a restart or a fork onto another provider's
  account starts fresh with a hand-off prompt (:func:`crosses`).

No value of a key, a token or a header is ever read into a message here: names and hosts only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from aisquare.core import claude_accounts as accounts_core
from aisquare.core import spawn
from aisquare.core.agent_adapters import claude_kimi, claude_modes, claude_provider
from aisquare.models import OWN_PROVIDER, ClaudeAccount, LaunchSpec

AGENT_OWN_PROVIDER = "Anthropic"
"""What prose calls the provider of every other Claude Code account."""
OWN_KEY = OWN_PROVIDER
"""What a session on its agent's own provider is recorded as (``LaunchSpec.provider``), beside
another provider's ``SlotProvider.name`` (``kimi``)."""


@dataclass(frozen=True)
class Routed:
    """An account whose model traffic goes to another provider than its agent's own."""

    account: ClaudeAccount
    provider: claude_provider.SlotProvider

    @property
    def label(self) -> str:
        """``Kimi Code`` (the seam's ``SlotProvider.label``)."""
        return self.provider.label

    @property
    def host(self) -> str:
        """``api.kimi.ai`` (the seam's ``SlotProvider.host``)."""
        return self.provider.host

    @property
    def name(self) -> str:
        """The account as the board names it (its alias, else ``account N``)."""
        return accounts_core.label(self.account)

    def where(self) -> str:
        """``account 8 runs on Kimi Code (api.kimi.ai)``."""
        return f"{self.name} runs on {self.label} ({self.host})"


def one_answer_each() -> AbstractContextManager[None]:
    """One "is this slot another provider's" answer a slot for what runs within, ``rlx launch``
    (``claude_provider.one_answer_each``): a launch on slots made a moment ago reads each
    marker once, as one on older slots does (#115, R2 S2)."""
    return claude_provider.one_answer_each()


def of_account(account: ClaudeAccount | None) -> Routed | None:
    """``account``'s other provider, or ``None`` for an account of its agent's own provider."""
    if account is None:
        return None
    provider = claude_provider.provider_of(account)
    return None if provider is None else Routed(account, provider)


def in_env(
    env: Mapping[str, str], agent: str | None = None, *, known: ClaudeAccount | None = None
) -> Routed | None:
    """The other provider of the account a launch with ``env`` runs on: the managed slot its
    agent's home variable names there (``agent``'s; for ``None``, that of the one agent whose
    slots a provider backs, ``claude_provider.host_agent``). ``known``, the account a caller
    already chose, answers for itself when it is that slot, so its alias names it."""
    each = claude_provider.host_agent() if agent is None else agent
    if not claude_provider.hosts(each):
        return None
    home = env.get(accounts_core.kind(each).home_env, "").strip()
    slot = accounts_core.managed_slot(Path(home).expanduser(), each) if home else None
    if slot is None:
        return None
    if known is not None and known.agent == each and known.slot == slot:
        return of_account(known)
    return of_slot(each, slot)


def of_home(agent: str, home: Path) -> Routed | None:
    """The other provider of ``agent``'s managed slot whose home is ``home``; ``None`` for any
    other home (the plain one, a folder of the user's) and for an agent no provider backs."""
    if not claude_provider.hosts(agent):
        return None
    return of_slot(agent, accounts_core.managed_slot(home.expanduser(), agent))


def of_slot(agent: str, slot: int | None) -> Routed | None:
    """The other provider of ``agent``'s slot ``slot``; ``None`` for its plain home (``None``
    or its plain slot), for a slot that is not there, and for an agent no provider backs."""
    if slot is None or not claude_provider.hosts(agent):
        return None
    found = next((a for a in accounts_core.managed_accounts(agent) if a.slot == slot), None)
    return of_account(found)


def provider_name(routed: Routed | None) -> str:
    """``Kimi Code`` for a routed account, ``Anthropic`` for the agent's own provider's."""
    return AGENT_OWN_PROVIDER if routed is None else routed.label


def tracing_refusal(env: Mapping[str, str] | None) -> str | None:
    """Why a launch with ``env`` is not traced, when its account is another provider's: the
    explainability proxy forwards to Anthropic, and the slot sends its traffic to its own host.
    ``None`` for every other launch, which the wiring judges as before."""
    routed = in_env(env) if env else None
    if routed is None:
        return None
    return (
        f"tracing is not on a {routed.label} account — {routed.where()}, not through the "
        "proxy; launching untraced"
    )


def anthropic_api_refusal(env: Mapping[str, str]) -> str | None:
    """Why a direct call to the Anthropic API is not made from ``env``: it carries a Kimi
    Code session's routing (:func:`inherited_routing`), whose base URL the Anthropic SDK
    follows, so the environment's Anthropic credential would go to Kimi. Refused, not
    re-routed (manager, task #94's reopen): ``None`` for any other environment. Names the
    variables carried, never their values."""
    carried = [name for name in inherited_routing(env) if name in env]
    if not carried:
        return None
    return (
        f"this environment carries a {claude_provider.LABEL} session's routing "
        f"({', '.join(carried)}) — not calling the {AGENT_OWN_PROVIDER} API from it, which would "
        f"send its {AGENT_OWN_PROVIDER} credentials to {claude_provider.LABEL}"
    )


def remote_control_refusal(routed: Routed | None) -> str | None:
    """Why Remote Control is not turned on for a launch on ``routed``; ``None`` for a launch on
    the agent's own provider, which the launch judges as before."""
    if routed is None:
        return None
    return (
        f"{routed.where()}, and Claude Code refuses Remote Control behind any host but the "
        "Anthropic API"
    )


def off_server_checks(argv: Sequence[str], routed: Routed | None) -> tuple[list[str], bool]:
    """``argv`` on ``routed`` kept out of the permission mode whose check is Anthropic's own
    (``agent_adapters.claude_modes``), and whether it changed. A launch on the agent's own
    provider is left as it is."""
    if routed is None:
        return list(argv), False
    return claude_modes.off_server_checks(argv)


@dataclass(frozen=True)
class OnProvider:
    """A launch's argv (the binary first) and the lines it says, as :func:`on_provider` left
    them."""

    argv: list[str]
    notes: tuple[str, ...]


def on_provider(
    argv: Sequence[str],
    env: dict[str, str],
    routed: Routed | None,
    *,
    agent: str,
    inherited: Mapping[str, str] | None = None,
) -> OnProvider:
    """THE provider rewrite of a launch's ``argv`` (the binary first) and ``env`` (in place),
    keyed on ``routed``, the slot the launch runs on as its environment says it
    (:func:`in_env`), never on the account a caller chose, which a launch in a Kimi pane has
    none of (R1 B4). Every launching seam calls it, ``rlx launch``, ``accounts run`` and
    persona import's manager engine alike, so none can miss a step:

    - :func:`scrub` (both ways: onto another provider's slot, the tracing routing and the
      logins Claude Code would prefer to its key; onto the agent's own, a Kimi session's
      routing inherited from its pane, told in ``inherited`` too, the environment the launch
      was started with, for an ``env`` that has lost its base URL already). Idempotent:
      ``rlx launch`` scrubs before its tracing wiring reads the environment, and this finds
      nothing more;
    - on another provider's slot, :func:`off_server_checks` (the permission mode whose check is
      Anthropic's own stands aside), then ``claude_kimi.launch_argv``: every ``--model`` a Kimi
      id or :class:`~aisquare.core.agent_adapters.claude_kimi.ModelRefused` before anything
      starts, every ``--effort`` on Kimi's scale, and thinking kept on a thinking-only model;
    - on another provider's slot, rlx's board commands allowed in its own settings.json
      (:func:`allow_board`), whatever ``[accounts] share_settings`` says: a spawn, restart,
      resume or switch onto a slot made before the add wrote them otherwise waited for a person
      at its first ``aisquare board`` (board #31421); and its key helper reading the key where
      its key file is now, which a home moved or copied since the add left naming the old place.

    An agent no provider backs is left as it is."""
    if not claude_provider.hosts(agent):
        return OnProvider(list(argv), ())
    notes: list[str] = []
    dropped = scrub(env, routed, inherited=inherited)
    if dropped:
        notes.append(scrub_note(routed, dropped))
    if routed is not None:
        notes.extend(allow_board(routed))
    if routed is None or not argv:
        return OnProvider(list(argv), tuple(notes))
    out, off_auto = off_server_checks(argv, routed)
    if off_auto:
        notes.append(auto_mode_note(routed))
    tail, mapped = claude_kimi.launch_argv(routed.provider, out[1:], env, slot=routed.account.slot)
    notes.extend(mapped)
    return OnProvider([out[0], *tail], tuple(notes))


def allow_board(routed: Routed) -> list[str]:
    """Make sure the slot a launch runs on allows rlx's board commands in its own settings.json
    (``claude_provider.board_rules``), and no longer the whole groups it once allowed
    (``claude_provider.retired_board_rules``: ``aisquare team:*`` let an agent run any program
    and write rlx's config, board #31501), idempotently: nothing written, and nothing said,
    when it is so. A line when it changed, naming the rules taken out, and one when it could
    not, which never stops the launch: its agent then asks before each. And a line naming what
    its own deny refuses of them (:func:`denied_board`): a deny is the owner's, never dropped,
    and Claude Code refuses what it covers whatever the allow says. First, that its key helper
    reads the key where it is now (:func:`keep_key_helper`), and a line when it did not."""
    from aisquare.core import claude_sharing

    notes = keep_key_helper(routed)
    rules = claude_provider.board_rules()
    retired = claude_provider.retired_board_rules()
    taken_out = claude_sharing.allowing(routed.account, retired)
    try:
        changed = claude_sharing.allow_rules(routed.account, rules, retired=retired)
    except (claude_sharing.SharingError, OSError) as exc:
        return [
            *notes,
            f"rlx's board commands are not allowed in {routed.name}'s settings.json ({exc}): "
            "its agent asks before each",
        ]
    if changed:
        commands = claude_provider.board_commands_said()
        notes.append(
            f"{routed.name} now allows rlx's board commands ({commands})"
            + (
                f"; {', '.join(taken_out)} taken out: the rest of those commands asks"
                if taken_out
                else ""
            )
        )
    denied = denied_board(routed.account)
    if denied:
        rules_said = ", ".join(denied)
        stopped = claude_provider.board_commands_said(_board_commands_caught(denied))
        notes.append(
            f"{routed.name}'s settings.json denies {rules_said}: its agent will not run what "
            f"that covers of rlx's board commands ({stopped})"
        )
    return notes


def keep_key_helper(routed: Routed) -> list[str]:
    """Make sure the slot a launch runs on reads its key where its key file is now: its
    settings.json's ``apiKeyHelper`` names the file by an absolute path, written at the add and
    at a re-key only, so a home moved or copied since left it naming the old place
    (``claude_provider.stale_key_helper``; K1R of #824, MINOR 8). Rewritten here, the rest of
    the file kept; nothing written, and nothing said, when it is right. A line when it changed,
    and one when it could not, which never stops the launch: its agent then finds no key at the
    old place, as before. A slot with no settings.json of its own, or one that is a link, is
    left alone (``claude_sharing.allow_rules`` says so of the link)."""
    from aisquare.core import atomic, claude_sharing

    target = claude_sharing.settings_path(routed.account)
    key_path = routed.provider.key_path
    try:
        if target.is_symlink() or not target.is_file():
            return []
        own = claude_sharing.read_settings(target, "its own settings.json")
        helper = claude_provider.stale_key_helper(own.get(claude_provider.KEY_HELPER), key_path)
        if helper is None:
            return []
        atomic.write_replacing(
            target, json.dumps({**own, claude_provider.KEY_HELPER: helper}, indent=2) + "\n"
        )
    except (claude_sharing.SharingError, OSError) as exc:
        return [
            f"{routed.name}'s settings.json still reads its key from where it was ({exc}): "
            f"its key file is {key_path} now"
        ]
    return [
        f"{routed.name}'s key is read from {key_path} now: its home moved or was copied since "
        "its key was written"
    ]


def denied_board(account: ClaudeAccount) -> list[str]:
    """The rules of ``account``'s own deny that refuse one of rlx's board commands
    (``claude_sharing.denying``)."""
    from aisquare.core import claude_sharing

    return claude_sharing.denying(account, claude_provider.board_rules())


def _board_commands_caught(denied: list[str]) -> list[str]:
    """Which of :data:`claude_provider.BOARD_COMMANDS` the ``denied`` rules catch."""
    from aisquare.core import claude_sharing

    rules = claude_provider.board_rules()
    return [
        command
        for command in claude_provider.BOARD_COMMANDS
        if any(
            claude_sharing.catches(rule, [r for r in rules if r.endswith(f" {command}:*)")])
            for rule in denied
        )
    ]


def auto_mode_note(routed: Routed) -> str:
    """The launch's one line for :func:`off_server_checks`."""
    return (
        f"{routed.where()}, and Claude Code's {claude_modes.SERVER_CHECKED_MODE} mode has each "
        f"action checked on Anthropic's own server — launching in {claude_modes.STAND_IN_MODE} "
        "mode instead"
    )


def scrub(
    env: dict[str, str], routed: Routed | None, *, inherited: Mapping[str, str] | None = None
) -> list[str]:
    """Drop from ``env``, in place, what a launch on ``routed`` must not carry, and return the
    names dropped (never their values). Both ways, as a launch's agent would otherwise send one
    provider's credential to the other's host:

    - onto another provider's account (``routed``): the tracing routing and headers
      (``core.spawn.TRACING_ENV_VARS``), whose headers Claude Code sends to the slot's host,
      and every login Claude Code would prefer to the slot's own key
      (``claude_provider.launch_drops``). A launch that chose the account has had those
      logins dropped already (``core.claude_accounts.apply_launch_env``); one that chose
      none leaves its environment as it found it (``AccountChoice``), so in a Kimi pane it
      runs on the slot the pane's home variable names, and this is the only drop;
    - onto the agent's own provider's (``None``): what a session on such a slot handed its
      children (:func:`inherited_routing`), so a launch from inside a Kimi pane, or in a tmux
      server one started, does not send an Anthropic login to Kimi or a Kimi id to Anthropic.
      ``inherited`` is the environment the launch was started with, for an ``env`` that has
      lost its base URL already: ``accounts run``'s (``claude_accounts.session_env``) drops it
      with the tracing variables, and the Kimi pane's model pins and logins stay.
    """
    if routed is None:
        names: tuple[str, ...] = inherited_routing(env, inherited=inherited)
    else:
        names = (*spawn.TRACING_ENV_VARS, *claude_provider.launch_drops(routed.account))
    dropped: list[str] = []
    for name in names:
        if name in env:  # gone once dropped, so a name both tuples carry is named once
            del env[name]
            dropped.append(name)
    return dropped


def inherited_routing(
    env: Mapping[str, str], *, inherited: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """The variables in ``env`` a session on another provider's slot handed its children: Claude
    Code puts its settings' ``env`` into its own environment, so every process a Kimi-backed
    session starts (a tool's shell, a hook, an ``rlx launch`` typed in its pane) carries the
    slot's base URL and model pins (measured on 2.1.335). Then the slot's whole settings block
    goes: base URL, model pins, effort and context window, and every login variable beside them
    (``claude_provider.LOGIN_OVERRIDES``), which in such an environment is meant for Kimi (a
    shell set up by hand from Kimi's own guide exports a Kimi key as ``ANTHROPIC_API_KEY``) and
    would otherwise reach the Anthropic API. Empty for any other environment.

    The base URL decides when there is one, ``env``'s, else ``inherited``'s (the environment a
    launch was started with, for an ``env`` that has lost it): a Kimi host's
    (``claude_provider.kimi_region``), which a Kimi slot's settings always set, names the block;
    any other is an operator's own gateway, whose model alias may read as a Kimi id
    (``ANTHROPIC_MODEL=kimi-k2``) and whose base URL, logins and cloud provider stay (#824's
    review, MINOR 5). With no base URL at all, a model variable naming a Kimi id
    (``claude_kimi.is_kimi_model``) marks it: a tmux server first started from a Kimi pane holds
    the pane's pins and key with its base URL stripped (``core.spawn.tmux_client_env``), and
    hands them to every window it opens (#824's re-review, A)."""
    base_url = env.get(claude_provider.BASE_URL_VAR, "").strip()
    if not base_url and inherited is not None:
        base_url = inherited.get(claude_provider.BASE_URL_VAR, "").strip()
    if base_url:
        kimi = claude_provider.kimi_region(base_url) is not None
    else:
        kimi = any(
            claude_kimi.is_kimi_model(env.get(name, "")) for name in claude_provider.MODEL_VARS
        )
    if not kimi:
        return ()
    return (
        claude_provider.BASE_URL_VAR,
        *claude_provider.MODEL_VARS,
        claude_provider.EFFORT_VAR,
        *claude_provider.WINDOW_VARS,
        *claude_provider.LOGIN_OVERRIDES,
    )


def scrub_note(routed: Routed | None, dropped: list[str]) -> str:
    """The one line a launch says for what :func:`scrub` dropped."""
    names = ", ".join(dropped)
    if routed is not None:
        return f"{routed.where()} — not passing {names} from this environment to it"
    return (
        f"this environment carries a {claude_provider.LABEL} session's routing "
        f"— not passing {names} to an {AGENT_OWN_PROVIDER} account"
    )


def recorded(agent: str, routed: Routed | None) -> str | None:
    """What a launch of ``agent`` on ``routed`` records as its session's provider
    (``LaunchSpec.provider``): another provider's name (``kimi``), :data:`OWN_KEY` on its
    agent's own, ``None`` for an agent no provider backs."""
    if not claude_provider.hosts(agent):
        return None
    return _provider_key(routed)


def ran_on(spec: LaunchSpec | None) -> str | None:
    """The provider ``spec`` recorded for its session (:func:`recorded`); ``None`` when it
    recorded none (an agent no provider backs, a spec from before), so its slot answers."""
    return None if spec is None else spec.provider


def runs_on(account: ClaudeAccount | None, *, ran_on: str | None = None) -> str:
    """The provider a session that was on ``account`` runs on, as THE crossing rule reads it
    (:func:`crosses`): the one its spawn recorded (``ran_on``), else ``account``'s (``None``:
    the plain home, or a slot since removed); :data:`OWN_KEY` for its agent's own."""
    return ran_on if ran_on is not None else _provider_key(of_account(account))


def crosses(
    agent: str,
    leaving: int | None,
    target: ClaudeAccount | None,
    *,
    ran_on: str | None = None,
) -> bool:
    """Whether a session of ``agent`` on slot ``leaving`` would move to another model provider
    on ``target`` (``None``: the plain home). ``ran_on``, the provider its spawn recorded
    (:func:`ran_on`), answers for the session over its slot: a Kimi slot removed since, or
    its number taken by another account, leaves a Kimi-written session Kimi's."""
    return _source_key(agent, leaving, ran_on) != _provider_key(of_account(target))


def crossing(
    agent: str, leaving: int | None, target: ClaudeAccount, *, ran_on: str | None = None
) -> str | None:
    """Why a session of ``agent`` on slot ``leaving`` cannot be switched to ``target``: another
    model provider's account. ``None`` when both are one provider's (``ran_on`` as for
    :func:`crosses`)."""
    if not crosses(agent, leaving, target, ran_on=ran_on):
        return None
    source_key = _source_key(agent, leaving, ran_on)
    label = _label(source_key)
    if source_key == OWN_KEY:
        on = f"it runs on an {AGENT_OWN_PROVIDER} account"
    else:
        source = of_slot(agent, leaving)
        still = source is not None and _provider_key(source) == source_key
        on = f"it runs on {label} ({source.name if still and source else _gone(leaving)})"
    target_name = accounts_core.label(target)
    return (
        f"{on} and {target_name} is {_article(provider_name(of_account(target)))} account: a "
        "session cannot move between model providers — its thinking is signed by the provider "
        "that wrote it and its model ids are that provider's. Switch it to another "
        f"{label} account, or stop it and spawn a new agent on {target_name} for its task"
    )


def crossing_note(
    agent: str,
    leaving: int | None,
    target: ClaudeAccount | None,
    *,
    who: str = "the replacement",
    ran_on: str | None = None,
) -> str:
    """What a restart or a fork onto another provider's account says: ``who`` starts fresh
    (``ran_on`` as for :func:`crosses`)."""
    source = _label(_source_key(agent, leaving, ran_on))
    destination = provider_name(of_account(target))
    return (
        f"the session ran on {source} and the account it moves to is {destination}'s: a "
        f"session does not move between model providers — {who} starts fresh with a hand-off "
        "prompt"
    )


def _source_key(agent: str, leaving: int | None, ran_on: str | None) -> str:
    """The provider a session ran on: the one its spawn recorded, else its slot's."""
    return ran_on if ran_on is not None else _provider_key(of_slot(agent, leaving))


def _provider_key(routed: Routed | None) -> str:
    return OWN_KEY if routed is None else routed.provider.name


def _label(key: str) -> str:
    """``Kimi Code`` for Kimi's key, else the agent's own provider as prose names it."""
    return claude_provider.LABEL if claude_provider.names_kimi(key) else AGENT_OWN_PROVIDER


def _gone(slot: int | None) -> str:
    return f"slot {slot}, since removed" if slot is not None else "a slot since removed"


def _article(word: str) -> str:
    return f"an {word}" if word[:1].lower() in "aeiou" else f"a {word}"
