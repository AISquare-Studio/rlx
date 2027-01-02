"""Claude Code accounts as ``asq`` and ``aisquare accounts`` see them.

``core.claude_accounts`` owns the directories. This module answers the
questions around them — is Claude Code installed, who is signed in where, how
much of each account's limits is used — and runs the two flows that change the
machine: a sign-in (a real Claude Code session in the account's own directory,
watched until its login lands) and a removal.

**The sign-in is Claude Code's own.** There is no non-interactive login in
Claude Code (``claude setup-token`` mints a CI token, which is a different
thing), so signing an account in means starting ``claude`` with that account's
``CLAUDE_CONFIG_DIR`` and letting its first-run flow send the user to the
browser. The UI does that in a tmux window it renders and watches; the
terminal command does it as a foreground child and looks afterwards. Either
way the login "landed" when the directory holds what a signed-in Claude Code
writes there (on macOS, with the token in its Keychain item) —
:func:`sign_in_landed` — and nothing here ever writes those files. What the
accounts SHARE is the exception, and touches no login: a folder's trust entry
(each agent's in its own file, ``AgentAccounts.trust``: ``.claude.json``,
``core.claude_sharing``; a Codex ``config.toml``, ``core.codex_sharing``), and
(opt-in) ``settings.json`` as a link to the plain claude's (:func:`share_for_launch`).

**Usage is best effort, on purpose.** The percentages come from the endpoint
Claude Code's own ``/usage`` reads (``core.USAGE_URL``), called with the access
token the account's stored login holds (``core.stored_login``: the credentials
file, or on macOS the login Keychain). It is not a documented API: it
answered on 2026-09-09 with Claude Code 2.1.266 and its shape is recorded in
``tests/test_claude_accounts.py``, and the day it changes an account's row says
``usage unavailable`` with the reason while everything else on the page keeps
working. It is never called from a hook or on any path a session pays for.

**Codex accounts are slots on the same ladder** (``core.claude_accounts``), and
every question here takes the slot's agent into account: a launch's account
must be its role's agent's (:func:`choose` refuses a Claude slot for a Codex
role, naming both), the machine and project defaults are one PER AGENT, the
headroom pick compares one agent's accounts, and a Codex account's usage is
read OFFLINE from its own sessions' rollouts (``core.codex_accounts``) — no
request is ever made for it. Its sign-in is ``codex login`` in the slot's
``CODEX_HOME`` (a *Log in* over an ``auth.json`` still there waits for new tokens:
:func:`login_fingerprint`), its folder trust is shared between Codex slots, and its
arrangement lives in ``agent_account`` (store v29).
**A stale token is its agent's to refresh, never this module's.** Claude Code's access token
lasts hours and only Claude Code renews it, from the refresh token beside it; exchanged
here, that would rotate under every session running on the account. So when a read finds
the token expired or refused (a 401), :func:`read_usage` has the agent refresh it — its
own headless run, on the account's directory, with no window and no model request
(``AgentAccounts.refresh_args``: Claude Code's ``core.TOKEN_REFRESH_ARGS``) — and reads
again; once more a minute later; and only then does the row ask for a log-in. Meanwhile it
shows the last good reading (:func:`_refresh_stale`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar

from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import paths, places, tls
from aisquare.core import program as prog
from aisquare.core.agent_adapters import (
    claude_provider,
    get_adapter,
    kimi_routing,
    recorded_adapter,
    stage_mark_of,
)
from aisquare.core.agent_adapters.types import (
    AgentAdapter,
    AgentStart,
    FolderTrust,
    ProjectAnswers,
    SharePart,
    held_secrets,
    trusted_by,
)
from aisquare.core.config import AccountsSettings, FleetSettings, load_config, save_config
from aisquare.core.harness import model_family
from aisquare.core.names import name_key
from aisquare.core.spawn import untraced_env
from aisquare.core.store import ContextStore, store_session
from aisquare.core.tmux import TmuxServer, WindowInfo
from aisquare.models import (
    CLOSED_STATUSES,
    MONTH_WINDOW,
    SESSION_MINUTES,
    SESSION_WINDOW,
    WEEK_WINDOW,
    AccountProvider,
    AccountsOverview,
    ClaudeAccount,
    ClaudeAccountRecord,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    ClaudeUsage,
    FleetAgent,
    HeadroomLevel,
    HeadroomSummary,
    PlanRefusal,
    ProjectInfo,
    StatuslineSession,
    StatuslineSite,
    TeamTask,
    UsageCause,
    UsageSample,
    UsageTrend,
    UsageWindow,
    WeekReset,
    session_and_week,
)
from aisquare.services import account_provider
from aisquare.services import agents as agents_service
from aisquare.services import settings as settings_service
from aisquare.statusline import FLEET_FILE as STATUSLINE_FLEET_FILE

SIGN_IN_SESSION = "asq-accounts"
"""The fleet server's tmux session that hosts sign-in windows (one window per attempt)."""

AGENT = "claude-code"
"""The agent name ``aisquare agents`` knows Claude Code by."""

Fetch = Callable[
    [str, Mapping[str, str], float],
    tuple[int, bytes] | tuple[int, bytes, Mapping[str, str]],
]
"""``(url, headers, timeout) -> (status, body[, headers])``: how :func:`usage` reaches the
network. The answer's headers are optional, so a fetch that has none to give (a test's
fake) still works; :func:`http_get` gives them, for ``Retry-After``."""

_T = TypeVar("_T")

AccountKey = tuple[str, int]
"""Which account a reading, a pick, a hold, a fair-share count, a signed-in answer or a limit
mark is about: its agent and its number. One ladder numbers every agent's accounts, but a
rollback to 0.9.2 can add a Claude Code account in a Codex account's number
(``shared_numbers``), and by the number alone either one answered for the other (#106)."""


def account_key(account: ClaudeAccount) -> AccountKey:
    """``account``'s :data:`AccountKey`: its agent and its number."""
    return (account.agent, account.slot)


def agent_account(agent: FleetAgent) -> AccountKey | None:
    """The :data:`AccountKey` of the account a fleet agent runs on: its recorded number, under
    the coding agent it runs (a record from before adapters names none: Claude Code's).
    ``None`` for an agent that names no account."""
    if agent.account_slot is None:
        return None
    adapter = recorded_adapter(agent.agent)
    return (adapter.id if adapter is not None else agent.agent or AGENT, agent.account_slot)


def _by_number(keyed: Mapping[AccountKey, _T]) -> dict[int, _T]:
    """``keyed`` by number alone, for the fields that name an account by its number (0.9.2's
    ``accounts usage --summary --json``): in a number two agents share (a 0.9.2 rollback's),
    the account of the agent whose numbers they are, Claude Code's (``legacy_slots``)."""
    found: dict[int, _T] = {}
    for (agent, slot), value in keyed.items():
        if slot not in found or core.kind(agent).legacy_slots:
            found[slot] = value
    return found


def _apart(accounts: Sequence[ClaudeAccount]) -> list[list[ClaudeAccount]]:
    """``accounts`` as reads each of whose accounts has a number of its own: every one in one
    read where no two share a number (every machine but a 0.9.2 rollback's: one round, as
    always), else one read per agent, each in the order given. One agent's accounts never
    share a number."""
    listed = list(accounts)
    if len({account.slot for account in listed}) == len(listed):
        return [listed] if listed else []
    agents = dict.fromkeys(account.agent for account in listed)
    return [[account for account in listed if account.agent == agent] for agent in agents]


def by_account(
    accounts: Sequence[ClaudeAccount], read: Callable[[Sequence[ClaudeAccount]], Mapping[int, _T]]
) -> dict[AccountKey, _T]:
    """What ``read`` answers for each of ``accounts``, by its :data:`AccountKey`.

    ``read`` answers by number (``cached_usage``, ``read_usage`` and the cache beneath them,
    one reading per number), so it is given reads in which each number is one account's
    (:func:`_apart`): within one, the number IS the account. An account it gives no answer
    for has none here."""
    found: dict[AccountKey, _T] = {}
    for batch in _apart(accounts):
        answers = read(batch)
        for account in batch:
            if account.slot in answers:
                found[account_key(account)] = answers[account.slot]
    return found


class AccountsError(RuntimeError):
    """A reason the caller shows; never a traceback."""


class NoSuchAccount(AccountsError):
    pass


class ClaudeNotInstalled(AccountsError):
    """The agent the account belongs to is not installed (Claude Code, or Codex)."""


class AgentTooOld(ClaudeNotInstalled):
    """It is, in a release rlx starts nothing on (``core.agents.too_old``)."""


def _shown(agent: str) -> str:
    """``opencode (experimental)``: an agent's label with its release stage's mark."""
    return core.agent_label(agent) + stage_mark_of(agent)


class HeldOut(NoSuchAccount):
    """No account a launch may take by itself, while a provider-backed slot (Kimi's, Ergo's) the
    owner has not opted into automatic selection could run it. A :class:`NoSuchAccount`, so
    every caller that stops a launch on a missing account stops this one the same way.

    Its message is a launch's, whose surface takes ``--account`` (``rlx launch``, ``fleet
    spawn``; asq's Account field). :meth:`for_role` is a surface's with no such flag, whose
    account comes from the role's binding (persona import's manager engine): R1's S6."""

    def __init__(self, held: Sequence[ClaudeAccount]) -> None:
        self.held = tuple(held)
        first = ref_for(self.held[0])
        which = "it" if len(self.held) == 1 else "one"
        super().__init__(
            self._head()
            + prog.shell_advice(
                f". Name {which}: --account {first}, or opt it in: {prog.word()} accounts "
                f"enable {first}",
                app=f". Choose {which} as the Account, or press Enable on its row on the "
                "Accounts page, and rlx picks it by itself too",
            )
        )

    def _head(self) -> str:
        slots = ", ".join(str(account.slot) for account in self.held)
        one = len(self.held) == 1
        labels = [  # each kind as the add menu names it, a beta one's mark on it
            found.spec.shown
            for account in self.held
            if (found := claude_provider.provider_of(account)) is not None
        ]
        label = " / ".join(dict.fromkeys(labels)) or _shown(self.held[0].agent)
        return (
            f"no account to run on by itself: {label} "
            f"{'slot' if one else 'slots'} {slots} {'is' if one else 'are'} out of automatic "
            "selection until opted in"
        )

    def for_role(self, role: str) -> str:
        """The message for a surface that runs ``role`` on its binding's account and takes no
        ``--account``: bind the role to the slot, or opt the slot in."""
        first = ref_for(self.held[0])
        return self._head() + prog.shell_advice(
            f". Bind {role} to it: {prog.word()} team bind {role} --account {first}, or opt it "
            f"in: {prog.word()} accounts enable {first}",
            app=". Press Enable on its row on the Accounts page",
        )


class WrongAgent(NoSuchAccount):
    """A reference names an account of another agent than the one launching: ``account``."""

    def __init__(self, message: str, *, account: ClaudeAccount | None = None) -> None:
        super().__init__(message)
        self.account = account


class ModelElsewhere(NoSuchAccount):
    """The launch's model runs on none of the accounts its rungs could take: a Kimi model named
    with an Anthropic or a Codex account, or with no enabled Kimi one (decision 105,
    ``kimi_routing``). A :class:`NoSuchAccount`, so every caller that stops a launch on a missing
    account stops this one the same way."""


class AmbiguousAccount(NoSuchAccount):
    """A slot number two agents' accounts hold (0.9.2, after a rollback, numbers its own
    accounts by Claude Code's slots alone): refused, never one picked silently (#100).
    ``ref`` is what was typed, which ``--json`` refusals carry.

    ``accounts`` are the accounts it names, each another agent's, where naming the agent
    names one of them (a number, an email signed in on both): ``team bind`` advises
    ``--agent`` with them (#100's reopen 4, B4). ``reason`` is the message less its advice.
    An alias two accounts hold carries none: an agent named beside it narrows nothing."""

    def __init__(
        self,
        message: str,
        *,
        ref: str | None = None,
        accounts: Sequence[ClaudeAccount] = (),
        reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.ref = ref
        self.accounts = tuple(accounts)
        self.reason = reason if reason is not None else message


def ambiguity_in(exc: BaseException | None) -> AmbiguousAccount | None:
    """The :class:`AmbiguousAccount` behind ``exc``, itself or in its causes: a launch and a
    spawn re-raise it as their own errors, whose ``--json`` refusal says so as ``accounts``
    does (``ambiguous_account``; #100's reopen 2, E2)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, AmbiguousAccount):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


def _now() -> datetime:
    return datetime.now(tz=UTC)


# --- what is on this machine ----------------------------------------------------------


def install(agent: str = AGENT) -> ClaudeInstall:
    """Whether the agent's binary is on PATH, and which version its install layout names
    (``AgentAdapter.layout_version``: no process is started). An agent whose older releases
    are refused is asked itself where the layout does not say (``core.agents.release_of``)."""
    adapter = get_adapter(agent)
    found = shutil.which(adapter.binary)
    if found is None:
        return ClaudeInstall(installed=False)
    if not adapter.capabilities.refuses_older:
        return ClaudeInstall(installed=True, binary=found, version=adapter.layout_version(found))
    return ClaudeInstall(
        installed=True,
        binary=found,
        version=agent_core.release_of(agent, found),
        too_old=agent_core.too_old(agent, found),
    )


def startable(agent: str) -> str:
    """``agent``'s program, for a session about to be opened on it: refused where it is not
    installed, or too old."""
    found = install(agent)
    if not found.installed or found.binary is None:
        raise not_installed(agent)
    if found.too_old is not None:
        raise AgentTooOld(found.too_old)
    return found.binary


def describe(account: ClaudeAccount) -> ClaudeAccountStatus:
    """Everything about one slot that can be read without leaving the machine.

    A token the Keychain would not show (locked, refused) is ``unreadable``: neither a
    missing one, which would offer a log-in that cannot help, nor one to use.
    """
    return describe_all([account])[0]


def describe_all(
    accounts: Sequence[ClaudeAccount], *, store: ContextStore | None = None
) -> list[ClaudeAccountStatus]:
    """:func:`describe` for each of ``accounts``, signed in as :func:`signed_in_slots` says, in
    one look at the store (``store``, when the caller has one open), which also says every
    login read here for the processes that cannot read it. A slot whose Keychain is locked
    here reads as the Mac's asq last saw it: signed out (``token_state`` ``missing``), or its
    token expired (``expired``). Each slot's login, token and plan are its agent's to read
    (``core.kind``: its adapter's accounts slot)."""
    from aisquare.core import agents as agent_core

    signed: set[AccountKey] = set()
    expired: set[AccountKey] = set()
    for batch in _apart(accounts):  # each account by its own login, not its number's (#106)
        slots, logins = _signed_logins(batch, say=True, store=store)
        signed |= {account_key(account) for account in batch if account.slot in slots}
        expired |= {account_key(account) for account in batch if account.slot in logins.expired}
    statuses: list[ClaudeAccountStatus] = []
    for account in accounts:
        home = core.agent_config_dir(account)
        context = agent_core.inspect_context(account.agent, home, read_documents=False)
        _readiness, detail = agent_core.integration_readiness(account.agent, home)
        kind = core.kind(account.agent)
        login = core.stored_login(account)
        identity = core.identity(account)
        state = kind.token_state(account)
        key = account_key(account)
        if identity is not None and login.problem == "locked" and key not in signed:
            state = "missing"  # locked here, and seen signed out by the Mac's asq
        elif key in expired:
            state = "expired"  # locked here, and the token the Mac saw has expired
        statuses.append(
            ClaudeAccountStatus(
                account=account,
                label=core.label(account),
                identity=identity,
                signed_in=key in signed,
                token_state=state,
                subscription=kind.subscription(account),
                hooks_installed=_hooks_installed(account),
                detail=" ".join(filter(None, [detail, *context.notes])),
                provider=_provider_shown(account),
                workspace=kind.profile.workspace(account) if kind.profile is not None else None,
                refused=_refused(account, accounts),
                pays_per_use=bool(kind.sign_ins) and kind.pays_per_use(account),
            )
        )
    return statuses


def _refused(
    account: ClaudeAccount, accounts: Iterable[ClaudeAccount] | None = None
) -> PlanRefusal | None:
    """Whether the slot's login is on a plan or workspace its agent's service will not serve it
    on (``SlotProfile.refused``: a Kimi Code CLI login whose workspace has no Kimi Code), its
    fix naming the slot as a command does among ``accounts``; ``None`` for an agent that keeps
    no profile."""
    kept = core.kind(account.agent).profile
    if kept is None:
        return None
    return kept.refused(account, ref=ref_for(account, accounts))


def _provider_shown(account: ClaudeAccount) -> AccountProvider | None:
    """A provider-backed slot's provider (Kimi's, Ergo's), as a listing shows it
    (``claude_provider``), with whether
    an automatic pick may take it (``core.auto_selectable``); ``None`` for every other slot,
    which costs no read past the provider's."""
    provider = claude_provider.provider_of(account)
    if provider is None:
        return None
    return provider.public().model_copy(update={"automatic": core.auto_selectable(account)})


def _hooks_installed(account: ClaudeAccount) -> bool:
    """Whether aisquare runs in this slot: the one shared answer, which never raises.

    So a slot reads as the doctor's row and ``agents status`` read it, and a
    settings.json that cannot be read is "not installed" rather than a crash: the one
    "connected?" answer (``core.agents.connected``, the plugin route included). An agent
    that runs a hook only once it is trusted (``capabilities.requires_hook_trust``) is read
    by its hooks file alone, every hook in it (``core.agents.hooks_installed``: Codex's
    ``hooks.json``, which Codex then asks the operator to trust once): its plugin's hooks
    are trusted apart from them.
    """
    return core.hooks_in(account)


def overview() -> AccountsOverview:
    """The install plus every slot in priority order, offline. Usage is a separate, slower question.

    "Offline" still holds: the registry is a local SQLite read. A store that
    cannot be opened costs the ARRANGEMENT (order, aliases, disabled flags)
    and never the listing — see :func:`list_accounts`. ``installs`` has every
    agent an account can be added of here (``core.agents_to_add``: one behind a switch, opencode,
    only where it is installed, has a slot or is ticked in Settings);
    Claude Code's is ``claude`` too, as it always was.

    The registry's read and the logins' rows (:func:`describe_all`) share ONE store
    session: asq reads the overview on its two-second tick, and over SSH the rows of the
    slots locked there opened a second session each time their memo lapsed (tester's
    reopen of #18, seq 5229).
    """
    installs = {agent: install(agent) for agent in core.agents_to_add()}
    try:
        with store_session() as store:
            accounts = _arranged(store)
            statuses = describe_all(accounts, store=store)
    except sqlite3.Error:  # as `list_accounts` fails open: the listing, without the arrangement
        accounts = core.list_accounts()
        statuses = describe_all(accounts)
    core.forget_unlisted_identities(accounts)
    return AccountsOverview(
        claude=installs.get(AGENT) or install(),
        accounts=statuses,
        installs=installs,
        own=core.own_homes(installs),
    )


# --- the registry: alias, priority order, default, disabled (#145) ------------------------------
#
# The directories under ~/.rlx/accounts/claude say WHICH accounts exist and
# who is signed in (core.claude_accounts). What no directory can say is how the
# operator ARRANGED them — which one a launch should pick when nothing more
# specific says, in what order to try them, what to call them — and that lives
# in the ``claude_account`` table (core.store, v15). This section is the only
# code that reads or writes it, and :func:`choose` is the only place a launch's
# account is decided (pinned by tests/test_one_account_resolver.py).
#
# The two records are reconciled on every read, directories winning: a slot
# with no row gets one at the end of the order, a row whose directory is gone is
# dropped. There is no "migration" step because there is nothing to migrate —
# every existing machine is the "no rows yet" case, and the first read arranges
# its slots in slot order, which is exactly the order they were listed in before.

PROJECT_ACCOUNT_KEY = "claude_account"
"""The ``project_setting`` key holding a project's default account (a slot number)."""


def project_account_key(agent: str = AGENT) -> str:
    """The ``project_setting`` key of ``agent``'s project default: one per agent, Claude
    Code's the one it always was (``AgentAccounts.legacy_slots``)."""
    return PROJECT_ACCOUNT_KEY if core.kind(agent).legacy_slots else f"{agent}_account"


ChoiceSource = Literal["flag", "role binding", "project default", "headroom", "preferred"]


class AccountsUnreadable(AccountsError):
    """The registry could not be read — the store is damaged or locked.

    Raised only by the WRITERS (``set_default`` and friends), where refusing is
    the honest answer. The readers fail open: they return the directories'
    view with a note, because a launch and a listing must survive a wedged
    ``context.db`` (tests/test_launch_survives_a_damaged_store.py).
    """


@dataclass(frozen=True)
class AccountChoice:
    """What :func:`choose` decided: an account and WHY, or no decision at all.

    ``account is None`` means nothing chose — no flag, no binding, no project
    default and no enabled, signed-in account to prefer — and the caller must
    leave the launch environment exactly as it found it. It is
    deliberately distinct from "slot 1 was chosen": an EXPLICIT slot 1 restores
    this shell's own variables over a role binding's (``core.apply_launch_env``),
    which a silent default must never do to a binding someone wrote by hand.
    """

    account: ClaudeAccount | None
    source: ChoiceSource | None
    notes: list[str] = field(default_factory=list)
    """What was skipped or could not be read on the way down the ladder — for
    the launch line's dim notes, never a reason to refuse."""
    why: str = ""
    """Why the balanced pick chose the account (``fair share 3/5 · resets Sat · low tier``,
    :func:`balanced_pick`); ``""`` when another rung did."""

    def describe(self) -> str:
        """``account 2`` for a flag; ``work · preferred (rank 1)`` when the order decided;
        ``slot 3 · the man (fair share 3/5 · resets Sat · low tier)`` when the balanced pick
        did."""
        if self.account is None:
            return ""
        name = core.label(self.account)
        if self.source == "flag":
            return name
        if self.source == "preferred":
            return f"{name} · preferred (rank {self.account.position})"
        if self.why:
            return f"{pick_name(self.account)} ({self.why})"
        return f"{name} · {self.source}"


def _arranged(store: ContextStore) -> list[ClaudeAccount]:
    """Every slot on disk, folded with its registry row, in the ONE priority order.

    Reconciles as it reads (see the section comment): rows are created for new
    slots and dropped for vanished ones, so the table can never describe an
    account that is not there. Each agent's rows keep its own ranking
    (``claude_account``, ``agent_account``), and :func:`_ranked` lays all of them
    in one order across agents (store v45): ``position`` is the place in it.
    """
    promoted = _promote_retired_defaults(store)
    listed = core.list_accounts()
    # A rank whose slot has no registry row is an orphan: a removed slot's, whose number the
    # next account took, with its place (review r40 of #113, finding 2). The ranks are read
    # before the rows: every writer writes a slot's row before its rank, so a rank seen here
    # whose row is not seen after it is one no row stands behind, never a row another
    # reader made meanwhile (asked the other way round, a reader that read the rows before
    # another made them dropped that reader's ranks, and the order it wrote back put a Codex
    # account first: CI on b3920f7b).
    #
    # And a rank whose slot's row was made after the ranks were written is one too: 0.9.2,
    # which keeps no ranks, removed that account and made a row for the one added in its
    # number, so an upgrade read the new account at the removed one's place, rank 1 and the
    # machine default among them (r41 of #113, finding 1). Both rows carry their making time
    # on every version; the ranks their writing time from this one on.
    #
    # Keyed by agent and slot: a number two agents' accounts hold (0.9.2, which numbers by
    # Claude Code's slots alone, added one in a Codex account's number) has its rank read as
    # the older account's, the one it was written for, and the newer one is unranked, last,
    # so the machine default never moves to it (seq 11271, #100).
    unranked = _unranked_holders(store)
    # A number another agent's account holds is kept from 0.9.2 on every read, for the Codex
    # accounts an earlier build of this release made before it reserved them (#100's reopen, A).
    for account in listed:
        core.reserve_number(account)
    arranged: list[ClaudeAccount] = []
    for agent in core.account_agents():
        mine = [a for a in listed if a.agent == agent]
        if core.kind(agent).legacy_slots:
            arranged.extend(_arranged_claude(store, mine))
        else:
            arranged.extend(_arranged_agent(store, agent, mine))
    return _ranked(store, arranged, promoted, unranked=unranked)


def _unranked_holders(store: ContextStore) -> set[tuple[str, int]]:
    """The accounts, by agent and slot, whose number's rank is not theirs (:func:`_ranked`):
    read before the rows are folded (:func:`_arranged` says why)."""
    ranks, written = store.account_ranks_written()
    holders: dict[int, list[tuple[datetime, str]]] = {}
    for agent in core.account_agents():
        rows = (
            store.claude_accounts()
            if core.kind(agent).legacy_slots
            else store.agent_accounts(agent)
        )
        for record in rows:
            holders.setdefault(record.slot, []).append((record.created_at, agent))
    unranked: set[tuple[str, int]] = set()
    for slot in ranks:
        found = sorted(holders.get(slot, []))
        if not found:  # no row behind the rank: any account in the number is a new one
            unranked.update((agent, slot) for agent in core.account_agents())
            continue
        if written is not None:
            unranked.update((agent, slot) for at, agent in found if at > written)
            found = [(at, agent) for at, agent in found if at <= written]
        unranked.update((agent, slot) for _, agent in found[1:])
    return unranked


def shared_numbers(accounts: Sequence[ClaudeAccount]) -> list[list[ClaudeAccount]]:
    """The numbers two or more agents' accounts hold among ``accounts``, each with its holders
    in order (0.9.2, after a rollback, numbers its own by Claude Code's alone)."""
    by_slot: dict[int, list[ClaudeAccount]] = {}
    for account in accounts:
        by_slot.setdefault(account.slot, []).append(account)
    return [held for held in by_slot.values() if len(held) > 1]


def _refuse_a_shared_numbers_rank(store: ContextStore, accounts: Sequence[ClaudeAccount]) -> None:
    """A place in the one order is a number's (``account_rank`` keys it by slot), so the
    account that shares its number with the one whose place it is cannot be given a place:
    written, the place went to the other account, under a receipt that named this one (#100's
    reopen, C). Refused, naming why and the commands that give it a number of its own."""
    unranked = _unranked_holders(store)
    arranged = _arranged(store)
    for account in accounts:
        others = [
            other
            for other in arranged
            if other.slot == account.slot and other.agent != account.agent
        ]
        if not others or (account.agent, account.slot) not in unranked:
            continue
        agent_flag = "" if core.kind(account.agent).legacy_slots else f" --agent {account.agent}"
        raise AccountsError(
            f"{core.agent_label(account.agent)}'s account {account.slot} shares its number with "
            f"{core.agent_label(others[0].agent)}'s, whose place in the order it is: it is listed "
            "last and cannot be moved or made the default."
            + prog.shell_advice(
                " To give it a number of its own: "
                f"{prog.word()} accounts remove {core.qualified_ref(account)}, then "
                f"{prog.word()} accounts add{agent_flag}",
                app=" To give it a number of its own: Remove it, then add it again.",
            )
        )


def _promote_retired_defaults(store: ContextStore) -> list[int]:
    """Fold a machine default an older build flagged into the order, once (#8 on the board).

    Rank 1 IS the machine default now, for every agent's accounts: a flag Claude Code's
    registry (``claude_account.is_default``) or another agent's (``agent_account``, store
    v43) still carries moves its slot to the top of that agent's own order and is cleared.
    The slots moved are returned for :func:`_ranked`, which puts them ahead of their
    agent's other accounts in the one order too.
    """
    promoted: list[int] = []
    for agent in core.account_agents():
        slot = (
            store.promote_retired_claude_account_default()
            if core.kind(agent).legacy_slots
            else store.promote_retired_agent_account_default(agent)
        )
        if slot is not None:
            promoted.append(slot)
    return promoted


def default_agent() -> str:
    """The user's coding agent (``[agents] default``), else the built-in default; never raises."""
    try:
        chosen = load_config().agents.default
    except Exception:
        chosen = None
    return chosen if chosen in core.account_agents() else AGENT


def _ranked(
    store: ContextStore,
    arranged: Sequence[ClaudeAccount],
    promoted: Sequence[int] = (),
    *,
    unranked: Iterable[tuple[str, int]] = (),
) -> list[ClaudeAccount]:
    """``arranged`` (each agent's slots in its own order) in the one order across agents.

    The ranked slots by their rank, then any slot with none (added by a build before
    store v45, or just now) after them, each agent's in its own order. A store that has
    ranked nothing yet (one coming from v44 or older) is seeded with the user's coding
    agent's accounts first and every other agent's after, as they were listed, so the
    order starts where the user's agent already led (owner, PR #113): an unpinned launch that
    order alone decided keeps its agent, one a setting below it decided (``[agents] default``,
    ``AISQUARE_CODING_AGENT``) may not. ``promoted`` are the slots a retired default flag
    just moved to the top of their own agent's order (:func:`_promote_retired_defaults`);
    each goes ahead of that agent's first account in the order, so the account a launch of
    that agent took before is the one it takes after.
    Written only when it changed.

    Once any rank exists the per-agent ``position`` columns are not read again: they are what
    an older build writes when it reorders a store it shares with this one, and that reorder
    is dropped, not merged (review r23 of #113, nit). The ranks are the one order.

    ``unranked`` are the accounts, by agent and slot, whose number's rank is not theirs
    (:func:`_arranged`): one whose row was made after the ranks were written, an account a
    build that keeps no ranks added in a removed one's number (review r40 of #113, finding 2;
    r41, finding 1), and the newer of two agents' accounts in one number (#100). Each goes
    last, after every ranked account, where 0.9.2 put a new account; read by its number, it
    would have taken the other's place, rank 1 and the machine default among them.
    """
    stored = store.account_ranks()
    skip = set(unranked)

    def keeps_its_rank(account: ClaudeAccount) -> bool:
        return account.slot in stored and (account.agent, account.slot) not in skip

    if stored:
        known = sorted((a for a in arranged if keeps_its_rank(a)), key=lambda a: stored[a.slot])
        order = [*known, *(a for a in arranged if not keeps_its_rank(a))]
        for slot in promoted:
            mover = next((a for a in order if a.slot == slot), None)
            if mover is None:
                continue
            order.remove(mover)
            at = next((i for i, a in enumerate(order) if a.agent == mover.agent), len(order))
            order.insert(at, mover)
    else:
        first = default_agent()
        order = sorted(arranged, key=lambda a: a.agent != first)
    slots = [a.slot for a in order]
    # The first mention of a number is its rank, as `rank_accounts` writes it.
    if stored != {slot: rank for rank, slot in enumerate(dict.fromkeys(slots), start=1)}:
        store.rank_accounts(slots)
    return [a.model_copy(update={"position": rank}) for rank, a in enumerate(order, start=1)]


def _arranged_agent(
    store: ContextStore, agent: str, listed: Sequence[ClaudeAccount]
) -> list[ClaudeAccount]:
    """:func:`_arranged_claude`, for another agent's slots and its own table."""
    on_disk = {account.slot: account for account in listed}
    rows = {record.slot: record for record in store.agent_accounts(agent)}
    for slot in sorted(on_disk):
        if slot not in rows:
            rows[slot] = store.upsert_agent_account(agent, slot, on_disk[slot].config_dir)
    vanished = [slot for slot in rows if slot not in on_disk]
    if vanished:
        store.delete_agent_accounts(agent, vanished)
        rows = {record.slot: record for record in store.agent_accounts(agent)}
    return [
        on_disk[record.slot].model_copy(
            update={
                "alias": record.alias,
                "position": record.position,
                "disabled": record.disabled,
            }
        )
        for record in sorted(rows.values(), key=lambda r: (r.position, r.slot))
    ]


def _arranged_claude(store: ContextStore, listed: Sequence[ClaudeAccount]) -> list[ClaudeAccount]:
    """Claude Code's slots folded with ``claude_account``, as :func:`_arranged` always did."""
    on_disk = {account.slot: account for account in listed}
    rows: dict[int, ClaudeAccountRecord] = {
        record.slot: record for record in store.claude_accounts()
    }
    for slot in sorted(on_disk):
        if slot not in rows:
            rows[slot] = store.upsert_claude_account(slot, on_disk[slot].config_dir)
    vanished = [slot for slot in rows if slot not in on_disk]
    if vanished:
        # One delete for all of them, so the order is renumbered once (the store
        # closes the gaps), and the rows read before it are stale: re-read rather
        # than hand back positions with a hole where a pruned slot was.
        store.delete_claude_accounts(vanished)
        rows = {record.slot: record for record in store.claude_accounts()}
    arranged = [
        on_disk[record.slot].model_copy(
            update={
                "alias": record.alias,
                "position": record.position,
                "disabled": record.disabled,
            }
        )
        for record in sorted(rows.values(), key=lambda r: (r.position, r.slot))
    ]
    return arranged


def _read_registry(
    project: ProjectInfo | None = None, *, agent: str = AGENT
) -> tuple[list[ClaudeAccount], str | None, int | None]:
    """The arranged list, the reason the registry was not read, and ``project``'s default slot.

    One store open for both, behind one fail-open: the project-default rung
    used to open a second session of its own with no ``sqlite3.Error`` guard,
    so a store going unreadable between the two opens raised out of ``choose``
    and out of ``launch`` (review of #205, third round).
    """
    try:
        with store_session() as store:
            accounts = _arranged(store)
            raw = (
                store.project_setting(project.id, project_account_key(agent))
                if project is not None
                else None
            )
    except sqlite3.Error as exc:
        return core.list_accounts(), f"accounts registry unreadable ({exc})", None
    return accounts, None, core.slot_number(raw) if raw is not None else None


def _read_arranged() -> tuple[list[ClaudeAccount], str | None]:
    """The arranged list, or the plain directories plus the reason the registry was not read."""
    accounts, note, _slot = _read_registry()
    return accounts, note


def _read_for_handover() -> tuple[list[ClaudeAccount] | None, str | None]:
    """:func:`_read_arranged` for a hand-over: ``None`` for the list, with why, when the slot
    directories could not even be listed (an ``OSError``), which raised out of the worker
    with nothing on the board (review of #259, round 15). One read for the hook's question
    (:func:`somewhere_to_hand_over`) and the worker's pick (:func:`choose_for_handover`),
    so the two agree."""
    try:
        return _read_arranged()
    except OSError as exc:
        return None, f"accounts unreadable ({exc})"


def list_accounts() -> list[ClaudeAccount]:
    """The accounts in priority order, each carrying its alias, rank and disabled flag.

    Fails open to ``core.list_accounts()`` — slot order, no arrangement — when
    the store cannot be opened, so the Accounts page and ``accounts list`` keep
    working on a machine whose ``context.db`` is wedged; ``doctor`` is where
    that state is reported.
    """
    accounts, _note = _read_arranged()
    return accounts


def resolve(ref: str | int, *, agent: str | None = None) -> ClaudeAccount:
    """A slot by number, by alias, or by the email it is signed in as.

    The three spellings cannot collide: a slot is all digits, an email has an
    ``@``, and an alias is never all digits and has no ``@``
    (``core.normalise_alias``). Lookups are case-insensitive, an alias's
    included: ``Work`` is stored as typed and ``--account work`` finds it. ``agent``
    is the agent the account is FOR: an account of another one is refused
    (:class:`WrongAgent`), and an email signed in on both is read as that agent's.
    """
    accounts, note = _read_arranged()
    return _resolve_in(accounts, ref, note=note, agent=agent)


def _resolve_in(
    accounts: Sequence[ClaudeAccount],
    ref: str | int,
    *,
    note: str | None = None,
    agent: str | None = None,
) -> ClaudeAccount:
    """:func:`resolve` against an arranged list already in hand.

    ``choose`` reads the registry ONCE and resolves the flag and the binding
    against that read; before, every rung reopened the store and re-ran the
    reconcile upsert, two or three times per launch (review of #205, finding 12).

    The same person is often signed in to Claude Code AND Codex with one email,
    so an email matches ``agent``'s account first, and with no ``agent`` one
    signed in on two agents is refused as ambiguous rather than guessed.
    """
    account = _find_in(accounts, ref, note=note, agent=agent)
    if agent is not None and account.agent != agent:
        raise WrongAgent(
            account=account,
            message=f"{_named(account)} (slot {account.slot}) is "
            f"{core.with_article(core.agent_label(account.agent))} account, and this launch runs "
            f"{core.agent_label(agent)} — name {core.with_article(core.agent_label(agent))} account"
            + prog.shell_advice(f" (see: {prog.word()} accounts)"),
        )
    return account


def _whose(agent: str | None, accounts: Sequence[ClaudeAccount]) -> str:
    """``Claude`` / ``Codex`` in a not-found message (``AgentAccounts.noun``): the agent
    asked for, else the word of the one agent a machine has accounts of, as every message
    here always said of Claude's; ``such`` with several."""
    if agent is None:
        agents = {a.agent for a in accounts}
        if len(agents) > 1:
            return "such"
        agent = next(iter(agents), AGENT)
    return core.kind(agent).noun


def _signed_in_as(
    accounts: Sequence[ClaudeAccount], email: str, agent: str | None
) -> ClaudeAccount | None:
    """The first account signed in as ``email`` — ``agent``'s before any other's.

    Read lazily, first match wins, as it always was: a ``.claude.json`` can be
    tens of MB, and a lookup stops at the account it finds. Only with no
    ``agent`` on a machine with several agents' accounts is every agent's first
    match read, and two are refused as ambiguous.
    """

    if email == claude_provider.IDENTITY_BEFORE.lower():
        email = claude_provider.IDENTITY.lower()

    def matches(account: ClaudeAccount) -> bool:
        identity = core.identity(account)
        return identity is not None and identity.email.lower() == email

    if agent is not None or len({a.agent for a in accounts}) <= 1:
        ordered = sorted(accounts, key=lambda a: a.agent != agent) if agent else accounts
        return next((account for account in ordered if matches(account)), None)
    first: dict[str, ClaudeAccount] = {}
    for account in accounts:
        if account.agent not in first and matches(account):
            first[account.agent] = account
    if len(first) > 1:
        reason = f"{email!r} is signed in to " + " and ".join(
            f"{core.agent_label(a.agent)} (slot {a.slot})" for a in first.values()
        )
        raise AmbiguousAccount(
            ref=email,
            message=reason
            + " — name one as "
            + " or ".join(core.qualified_ref(a) for a in first.values())
            + prog.shell_advice(f"; see: {prog.word()} accounts"),
            accounts=list(first.values()),
            reason=reason,
        )
    return next(iter(first.values()), None)


def _find_in(
    accounts: Sequence[ClaudeAccount],
    ref: str | int,
    *,
    note: str | None,
    agent: str | None,
) -> ClaudeAccount:
    text = str(ref).strip()
    whose = _whose(agent, accounts)
    qualified = core.qualified_slot(text)
    if qualified is not None:
        # `codex:5`: exactly that agent's account in that number (#100's reopen, D).
        owner, slot = qualified
        account = next((a for a in accounts if (a.agent, a.slot) == qualified), None)
        if account is None:
            plain = core.find_account(slot)
            if plain is not None and not plain.managed and plain.agent == owner:
                return plain
            raise NoSuchAccount(
                f"no {core.kind(owner).noun} account in slot {slot}"
                + prog.shell_advice(f" — see: {prog.word()} accounts")
            )
        return account
    number = core.slot_number(text)
    if number is not None:
        matches = [a for a in accounts if a.slot == number]
        if agent is not None and len(matches) > 1:
            matches = [a for a in matches if a.agent == agent] or matches
        if len(matches) > 1:
            raise _two_in_one_number(text, matches)
        account = matches[0] if matches else None
        if account is None:
            # An agent's plain home that is not one of the accounts yet
            # (``core.plain_home_counts``), named by its number: the home it names.
            plain = core.find_account(number)
            if plain is not None and not plain.managed and agent in (None, plain.agent):
                return plain
            raise NoSuchAccount(
                f"no {whose} account in slot {text}"
                + prog.shell_advice(f" — see: {prog.word()} accounts")
            )
        return account
    wanted = text.lower()
    if "@" not in wanted:
        by_alias = [a for a in accounts if _same_alias(a.alias, text)]
        if len(by_alias) > 1:  # two accounts an older build let take one name: neither picked
            raise AmbiguousAccount(
                ref=text,
                message=f"{text!r} names "
                + " and ".join(core.qualified_ref(a) for a in by_alias)
                + " — name one as such, and give one another alias"
                + prog.shell_advice(f"; see: {prog.word()} accounts"),
            )
        if by_alias:
            return by_alias[0]
    found = _signed_in_as(accounts, wanted, agent)
    if found is not None:
        return found
    if "@" in wanted:
        raise NoSuchAccount(
            f"no {whose} account is signed in as {text!r}"
            + prog.shell_advice(f" — see: {prog.word()} accounts")
        )
    detail = f" ({note})" if note else ""
    raise NoSuchAccount(
        f"no {whose} account is called {text!r} — not a slot, an alias or a signed-in email"
        f"{detail}" + prog.shell_advice(f"; see: {prog.word()} accounts")
    )


def _two_in_one_number(number: str, accounts: Sequence[ClaudeAccount]) -> AmbiguousAccount:
    """The refusal of a bare number two agents' accounts hold, naming each and how to name
    one (#100)."""

    def named_for_the_refusal(account: ClaudeAccount) -> str:
        identity = core.identity(account)
        who = account.alias or (identity.email if identity is not None else "not signed in")
        return f"{core.agent_label(account.agent)}'s account {account.slot} ({who})"

    each = " and ".join(named_for_the_refusal(account) for account in accounts)
    names = " or ".join(core.qualified_ref(account) for account in accounts)
    reason = (
        f"slot {number} is two accounts, {each}: 0.9.2, used after this release, numbers its "
        "own accounts by Claude Code's alone"
    )
    return AmbiguousAccount(
        f"{reason}. Name one as {names}" + prog.shell_advice(f"; see: {prog.word()} accounts"),
        ref=number,
        accounts=accounts,
        reason=reason,
    )


def _same_alias(alias: str | None, typed: str) -> bool:
    """Whether ``typed`` names ``alias``: an alias keeps its case and its variation selectors,
    and is matched without either (``core.names.name_key``), so ``work`` U+FE00 is ``work``."""
    return alias is not None and name_key(alias) == name_key(typed.strip())


def slot_labels(store: ContextStore | None = None) -> dict[int, str]:
    """Slot → the label the Accounts page and the launch line use (the alias when one is set).

    For the surfaces that know an agent only by its slot — the agent header,
    ``fleet ls`` — so an aliased account reads ``work`` everywhere rather than
    ``account 2`` on two of them (review of #205, finding 10). Fails open to
    ``{}``: a label is a courtesy, and every caller falls back to ``account N``.
    ``store`` is a caller's own open handle — a hook rendering the board while it
    holds one must not open a second connection under its own pending write.
    """
    try:
        accounts = _arranged(store) if store is not None else list_accounts()
        return {account.slot: core.label(account) for account in accounts}
    except Exception:
        return {}


def display_name(account: ClaudeAccount, identity: ClaudeIdentity | None) -> str:
    """What a person reads an account as (the 0.10.2 UX audit's Q1, "accounts named by email"):
    the alias the operator gave it, else the email it is signed in as, else its built-in
    name (``plain claude``, ``account 3``: :func:`core.label`).

    Display only. The board text hooks inject into agents, a launch line and ``fleet ls``
    keep :func:`slot_labels`: an agent names an account by it in its own commands
    (``--to "account 3"``), and an email in the injected text would put a person's address
    in every agent's prompt. ``identity`` is the account's signed-in identity
    (``ClaudeAccountStatus.identity``, or ``core.identity``).

    A provider's slot with no alias is named by its kind, as the add menu names it, where its
    login's words do not say the kind: ``Amazon Ergo``, never ``Amazon Bedrock key``, the
    key it signs in with (RP3c tester, seq 12455; the Accounts page, the agent header, the
    board and *Move to* alike, reviewer-fu2's NIT 5). ``Claude Code on Kimi`` says it already."""
    if account.alias:
        return account.alias
    if identity is not None and identity.email:
        return _kind_of_login(identity.email) or identity.email
    return core.label(account)


def name_apart(account: ClaudeAccount) -> str:
    """:func:`display_name` of ``account``, with its number where another account of its agent
    reads the same, as two API keys of one provider do: ``Anthropic key · account 3``."""

    def named(one: ClaudeAccount) -> str:
        try:
            who = core.identity(one)
        except Exception:
            who = None
        return display_name(one, who)

    name = named(account)
    try:
        others = [one for one in list_accounts() if account_key(one) != account_key(account)]
    except Exception:  # the number is a courtesy
        others = []
    if any(one.agent == account.agent and named(one) == name for one in others):
        return f"{name} · {core.slot_name(account.slot)}"
    return name


def _kind_of_login(words: str) -> str | None:
    """The kind of provider whose slots read as ``words`` where an email would be
    (``Provider.identity``), when those words do not name it: ``Amazon Ergo`` for
    ``Amazon Bedrock key``; ``None`` for ``Claude Code on Kimi`` and for an email."""
    for row in claude_provider.PROVIDERS.values():
        if row.identity == words and row.label not in words:
            return row.label
    return None


def display_labels(statuses: Iterable[ClaudeAccountStatus] | None = None) -> dict[int, str]:
    """Slot → :func:`display_name`, for the surfaces a person reads an account on (the
    Accounts page, the agent header, the account picker): :func:`slot_labels`' shape, so a
    surface can take either. From ``statuses`` when the caller holds them (the shell's
    ``AccountsOverview.accounts``: no reading at all), else read here, each account's
    identity from its home (``core.identity``: Claude Code's ``.claude.json``, which can be
    large, so not for a hot path). Fails open as :func:`slot_labels` does: ``{}`` when the
    accounts cannot be listed, and a slot whose identity cannot be read by its built-in
    name."""
    if statuses is not None:
        return {
            status.account.slot: display_name(status.account, status.identity)
            for status in statuses
        }
    try:
        accounts = list_accounts()
    except Exception:
        return {}
    labels: dict[int, str] = {}
    for account in accounts:
        try:
            identity = core.identity(account)
        except Exception:
            identity = None
        labels[account.slot] = display_name(account, identity)
    return labels


def display_labels_by_account(statuses: Iterable[ClaudeAccountStatus]) -> dict[AccountKey, str]:
    """:func:`display_labels` of ``statuses`` by :data:`AccountKey`: the names a surface that
    lists every agent's accounts (the Accounts page's fleet line) gives them, so a Claude Code
    account and a Codex account in one number are each named as their own row is."""
    return {account_key(s.account): display_name(s.account, s.identity) for s in statuses}


def slot_of(config_dir: str | Path) -> int | None:
    """Which slot a Claude config directory IS: a managed slot's number, 1 for the plain
    claude's directory, ``None`` for a directory the CLI does not own (a hand-made layout).

    A Codex home answers the same way — a managed Codex slot's number, or 0 for the
    plain codex's home — since one ladder numbers both agents' slots.

    A reader, not a decider: ``services.team.session_account`` records the
    directory a session runs under from its transcript path, and this turns it
    back into the slot a hand-over (#146) is leaving.

    The plain claude's directory is ``core.default_config_dir``, which knows a
    process that runs under one of OUR slots. Every hook of an agent on a
    managed slot does, with ``CLAUDE_CONFIG_DIR`` naming that slot, and read
    straight the variable made an aliased slot 1 ``.claude`` on the board
    those hooks render (review of #205, fifth round).
    """
    managed = core.managed_slot(config_dir, None)
    if managed is not None:
        return managed
    try:
        for agent in core.account_agents():
            if Path(config_dir).resolve() == core.plain_home(agent).resolve():
                return core.kind(agent).plain_slot
    except (OSError, RuntimeError):  # RuntimeError: a symlink loop, on 3.11 and 3.12
        return None
    return None


def _role_binding_ref(role: str | None) -> tuple[str | None, str | None]:
    """The account reference ``role``'s binding names, or the reason the config was unreadable."""
    if role is None:
        return None, None
    try:
        return settings_service.role_account_bindings().get(role), None
    except Exception as exc:  # a broken config.toml costs the binding, never the launch
        unread = "presets" if prog.in_app() else "role bindings"
        return None, f"{unread} unreadable ({type(exc).__name__}: {exc})"


def _bound_to(role: str | None) -> str:
    """The role binding ``role``'s rung of :func:`choose` reads, as its notes and its refusal
    name it: ``role binding for 'coder'`` at a shell, where ``team bind`` makes one; where
    asq shows them, ``coder's preset``, as its Spawn dialog, its account picker and App
    settings' *Presets* call it (the 0.10.2 UX audit's Q15; reviewer #4442 on #71)."""
    return f"{role}'s preset" if prog.in_app() else f"the role binding for {role!r}"


def _rung(role: str | None) -> str:
    """Why a note's account was on the ladder at all, after its name: ``bound to coder`` at a
    shell, ``coder's preset`` in asq (:func:`_bound_to`)."""
    return f"{role}'s preset" if prog.in_app() else f"bound to {role}"


def _named(account: ClaudeAccount) -> str:
    """``account`` in a note of :func:`choose`'s: by :func:`core.label` at a shell, as a launch
    line and an agent's own commands name it; where asq shows the note (a spawn's toast, the
    Spawn dialog), by :func:`display_name`, its email, as the dialog's Account field names it
    (Q1). The identity is read only for a note, a rung skipped: never on a launch's way."""
    if not prog.in_app():
        return core.label(account)
    try:
        identity = core.identity(account)
    except Exception:  # an unreadable login costs the email, never the note
        identity = None
    return display_name(account, identity)


def choose(
    explicit: str | None = None,
    *,
    role: str | None = None,
    project: ProjectInfo | None = None,
    exclude: Iterable[int] = (),
    spread: bool | None = None,
    fetch: Fetch | None = None,
    agent: str = AGENT,
    pick: AgentPick | None = None,
    family: str | None = None,
    max_age: float | None = None,
    task_id: str | None = None,
    model: str | None = None,
) -> AccountChoice:
    """THE account resolver: which Claude account a launch runs under, and why.

    ``agent`` is the launching role's agent (Claude Code unless said): every rung
    answers with an account OF THAT AGENT. A flag or binding naming another
    agent's account is refused naming both (:class:`WrongAgent`); the project
    and machine defaults are that agent's own, and headroom compares only its
    accounts.

    The ladder, top rung wins::

        --account <ref>            the flag (a slot, alias or email)
        team bind <role> --account the role's binding
        accounts default --project the project's default
        accounts order / move      the preferred account: the first enabled,
                                   signed-in one in priority order (rank 1) —
                                   unless the role's binding sets
                                   CLAUDE_CONFIG_DIR by hand, which keeps it
        (nothing)                  the launch environment is left untouched

    ``launch``, ``fleet spawn`` and App settings all ask here and nowhere
    else — tests/test_one_account_resolver.py pins that — because the whole
    point of a default is that every surface agrees on it.

    A rung that names an account which DOES NOT EXIST raises
    :class:`NoSuchAccount` naming the rung: a binding to a removed slot must
    stop the launch, not quietly run it somewhere else (the same rule
    ``resolve_binary`` applies to a missing executable). A rung that names a
    DISABLED account is skipped with a note and the ladder continues — disabled
    means "never pick this one for me", and the operator can still name it on
    the flag, which is why the flag rung does not check. A registry or config
    that cannot be read costs its rung and leaves a note, never the launch.

    One rung is optional (#146): with ``[accounts] pick = "headroom"`` — or
    ``spread=True``, which a hand-over passes — the preferred account gives way to
    :func:`headroom_choice`, the account with room in both of its windows,
    ``exclude`` naming the slot a hand-over is leaving. When no account's usage
    can be read, the preferred account decides exactly as before. Like the preferred
    account, a launch's headroom pick leaves a binding that sets
    ``CLAUDE_CONFIG_DIR`` by hand alone; a hand-over's still moves it. A launch reads
    usage through the cache, a minute deep (:data:`PICK_MAX_AGE_SECONDS`); a
    hand-over (``spread=True``) reads it live.

    ``pick`` is the launch's agent rung's answer (:func:`agent_pick`): it chose the agent,
    and the account it found first under the line is weighed again by the balanced pick
    among that agent's accounts (the agent rung's readings, from the cache: no second
    request), so a limit mark it could not see (it ran before the model was known) shuts
    that account here as it would any; every rung above it still wins.

    ``family`` is the launch's model family (``services.fleet.spawn_runs``), for the
    headroom rung's per-family weeks and limit marks (#277). ``max_age`` is how deep a
    launch's headroom rung reads the cache, :data:`PICK_MAX_AGE_SECONDS` when unsaid: a
    form that only SHOWS the pick reads the shared five minutes (:func:`launch_default`).

    The headroom rung is the balanced pick (#35, :func:`balanced_pick`), no longer the first
    account under the line: each account's capacity left, its fair share of the live fleet,
    and the tier of the agent being launched (``role``, and ``task_id``, the task it is
    spawned for: one another open task ``--needs`` makes a coder ``high``). It decides among
    the agent rung's agent's accounts, so an account ``pick`` chose by the order across agents
    is weighed again, by the same readings (the cache serves them, a minute deep).

    ``exclude`` is honoured on EVERY rung: a binding or a project default that
    names the account being left is skipped with a note and the ladder goes on,
    so a hand-over on a machine that arranged its accounts does not re-pick the
    account it is leaving (review of #205, finding 2). The registry and the
    ``[accounts]`` settings are read once per call (finding 12).

    ``model`` is the model the launch runs, where it names one. A Kimi model runs only on a
    Kimi-backed Claude Code slot or a Kimi Code CLI one (``kimi_routing.runs_on``, decision 105):
    a flag, a role binding or a project default naming another account is refused
    (:class:`ModelElsewhere`), the automatic rungs weigh only the accounts that run it, and
    where none is left the launch is refused rather than run on this shell's own login. Any
    other model chooses exactly as none does.
    """
    skip = frozenset(exclude)  # once: an iterator would be spent by its first reader
    accounts, registry_note, project_slot = _read_registry(project, agent=agent)
    if explicit is not None:
        flagged = _resolve_in(accounts, explicit, note=registry_note, agent=agent)
        return AccountChoice(_running(flagged, model, None), "flag")
    notes: list[str] = []
    bound, note = _role_binding_ref(role)
    if note is not None:
        notes.append(note)
    if bound:
        try:
            account: ClaudeAccount | None = _resolve_in(
                accounts, bound, note=registry_note, agent=agent
            )
        except NoSuchAccount as exc:
            if registry_note is None or isinstance(exc, WrongAgent):
                raise NoSuchAccount(f"{_bound_to(role)} names account {bound!r}: {exc}") from exc
            # The fallback list carries no aliases, so an alias binding cannot be
            # checked while the registry is unreadable: that costs this rung and
            # leaves a note — never the launch, which is the bar
            # tests/test_launch_survives_a_damaged_store.py holds (review of
            # #205, second round).
            account = None
            notes.append(
                f"{_bound_to(role)} names account {bound!r}, which cannot be "
                f"resolved while the {registry_note} — skipped"
            )
        if account is None:
            pass
        elif account.disabled:
            notes.append(f"{_named(account)} ({_rung(role)}) is disabled — skipped")
        elif account.slot in skip:
            notes.append(f"{_named(account)} ({_rung(role)}) is the account being left — skipped")
        else:
            return AccountChoice(
                _running(account, model, f"{_bound_to(role)} names account {bound!r}"),
                "role binding",
                notes,
            )
    if registry_note is not None:
        notes.append(registry_note)
        _refuse_the_persons_own(agent, f"the {registry_note}")
        return AccountChoice(None, None, notes)
    if project is not None:
        slot = project_slot
        if slot is not None:
            preferred = next((a for a in accounts if a.slot == slot and a.agent == agent), None)
            if preferred is None:
                raise NoSuchAccount(
                    f"the default account of {project.root.name or project.id} is slot {slot}, "
                    "which no longer exists"
                    + prog.shell_advice(f" — see: {prog.word()} accounts default --project")
                )
            if preferred.disabled:
                notes.append(f"{_named(preferred)} (project default) is disabled — skipped")
            elif preferred.slot in skip:
                notes.append(
                    f"{_named(preferred)} (project default) is the account being left — skipped"
                )
            else:
                where = f"the default account of {project.root.name or project.id}"
                return AccountChoice(_running(preferred, model, where), "project default", notes)
    # The rungs below are SILENT defaults: neither may restore this shell's variables over
    # a `team bind <role> --env CLAUDE_CONFIG_DIR=…` someone wrote by hand, which is what
    # applying an account does (core.apply_launch_env). That binding launched on its own
    # directory before rank 1 was the default, and still does (review of #406, M1), whether
    # rank 1 or a headroom pick would have chosen (#9). A flag, an account binding or a
    # project default still win over it, and so does a hand-over, whose whole point is to
    # move the agent elsewhere: any ``spread`` is one (choose_for_handover reads headroom
    # itself, then falls back here with ``spread=False``).
    hand_written = _binding_names_a_directory(role, agent)
    if hand_written and spread is None:
        return AccountChoice(None, None, notes)
    settings = accounts_settings()
    by_headroom = spread if spread is not None else settings.by_room
    if by_headroom:
        # A hand-over reads live; a launch through the cache, a minute deep unless told. The
        # agent rung's account (``pick``) is the first of the order under the line: the
        # balanced pick weighs that agent's accounts again, from the readings the rung took.
        depth = PICK_MAX_AGE_SECONDS if max_age is None else max_age
        own = auto_pickable(
            [a for a in accounts if a.agent == agent and kimi_routing.runs_on(a, model)]
        )
        decision = headroom_decision(
            own,
            switch_at=settings.switch_at,
            exclude=skip,
            fetch=fetch,
            max_age=depth if spread is None else None,
            family=family,
            prefer=settings.order,
            balance=balance_for(role, task_id, accounts=own),
            known=pick.readings if pick is not None and spread is None else None,
        )
        picked, more = decision.account, decision.notes
        if spread is None:
            # The default rung since 0.8.1, so every machine walks it: one with no account
            # to pick from (an API key, no login yet) is not told so on every launch. A
            # hand-over that finds none still says it.
            more = [note for note in more if note != _NOTHING_TO_PICK]
        notes.extend(more)
        if picked is not None:
            return AccountChoice(picked, "headroom", notes, why=decision.why)
    if hand_written:  # a hand-over that found no room: rank 1 is still a silent default
        return AccountChoice(None, None, notes)
    # Rank 1 of the one order, among this launch's agent's accounts: with the agent left
    # to the order it is the top account's agent, so the launch's agent and rank 1 agree.
    preferred = preferred_account(
        [a for a in accounts if a.agent == agent and kimi_routing.runs_on(a, model)], skip, notes
    )
    if preferred is not None:
        return AccountChoice(preferred, "preferred", notes)
    if spread is None:  # a launch, not a hand-over's fallback, which says "not moved" itself
        _refuse_held_only(accounts, agent, skip)
        if model is not None and not kimi_routing.home_runs(agent, model):
            # This shell's own login is no Kimi account: never a Kimi model on it.
            raise ModelElsewhere(kimi_routing.no_account(model))
        _refuse_the_persons_own(agent, _none_to_run_on(accounts, agent))
    return AccountChoice(None, None, notes)


def _refuse_the_persons_own(agent: str, why: str) -> None:
    """Raise :class:`NoSuchAccount` for a launch that no account was chosen for, of an agent rlx
    starts on its accounts alone (``AgentAccounts.plain_runs``): it would run on the person's
    own home. Nothing for any other agent."""
    if core.kind(agent).plain_runs:
        return
    raise NoSuchAccount(f"{why}, and rlx starts no agent on {core.kind(agent).plain_label}")


def _none_to_run_on(accounts: Sequence[ClaudeAccount], agent: str) -> str:
    """Why no account of ``agent`` was chosen, and what to do about it."""
    name = core.agent_label(agent)
    if any(account.agent == agent for account in accounts):
        return f"no {name} account is signed in and enabled" + prog.shell_advice(
            f" ({prog.word()} accounts shows them)", app=" (the Accounts page shows them)"
        )
    return f"there is no {name} account yet" + prog.shell_advice(
        f" ({prog.word()} accounts add --agent {agent} makes one)",
        app=" (the Accounts page makes one)",
    )


def _running(account: ClaudeAccount, model: str | None, rung: str | None) -> ClaudeAccount:
    """``account``, which ``rung`` named (``None``: the flag), when it runs ``model``
    (``kimi_routing.runs_on``); :class:`ModelElsewhere` naming both when it does not."""
    if kimi_routing.runs_on(account, model):
        return account
    said = kimi_routing.account_refusal(account, str(model))
    raise ModelElsewhere(said if rung is None else f"{rung}: {said}")


def _refuse_held_only(accounts: Sequence[ClaudeAccount], agent: str, skip: Iterable[int]) -> None:
    """Raise :class:`HeldOut` when the only accounts of ``agent`` that could run this launch
    are Kimi-backed slots out of automatic selection: the launch would otherwise run on this
    shell's own login, which no one chose either. Nothing when there is none."""
    left = set(skip)
    held = [
        account
        for account in accounts
        if account.agent == agent
        and not account.disabled
        and account.slot not in left
        and not core.auto_selectable(account)
    ]
    if not held:
        return
    signed = signed_in_slots(held)
    held = [account for account in held if account.slot in signed]
    if not held:
        return
    raise HeldOut(held)


@dataclass(frozen=True)
class LaunchDefault:
    """What a launch with no ``--account`` runs under, for a form to show before it launches
    (the Spawn dialog's Account field, #12 on the board): :func:`choose`'s answer, and why
    it chose nothing when that is a binding's directory rather than this shell's."""

    choice: AccountChoice
    bound_directory: bool = False
    """Nothing was chosen because the role's binding sets its agent's directory by hand
    (Claude Code's ``CLAUDE_CONFIG_DIR``, Codex's ``CODEX_HOME``), which the launch keeps
    (#9): it runs on that directory, not on this shell's."""


def launch_default(
    role: str | None,
    *,
    project: ProjectInfo | None = None,
    family: str | None = None,
    agent: str = AGENT,
    pick: AgentPick | None = None,
    model: str | None = None,
) -> LaunchDefault:
    """:func:`choose` with no flag, as ``fleet spawn`` asks it for ``role`` in ``project``.

    For showing, not launching: its headroom rung reads the shared cache five minutes deep
    (:data:`USAGE_MAX_AGE_SECONDS`, the status line's depth), so a form that shows it sends
    no request the status line would not. The launch itself reads a minute deep and can
    pick another account when a window moved since. ``agent`` and ``pick`` are the launch's
    agent and its agent rung's answer (:func:`agent_pick`), and ``model`` the model it runs, as
    ``choose`` takes them. Raises :class:`NoSuchAccount` as the launch would.
    """
    choice = choose(
        None,
        role=role,
        project=project,
        agent=agent,
        pick=pick,
        family=family,
        max_age=USAGE_MAX_AGE_SECONDS,
        model=model,
    )
    return LaunchDefault(choice, choice.account is None and _binding_names_a_directory(role, agent))


def _binding_names_a_directory(role: str | None, agent: str = AGENT) -> bool:
    """Whether ``role``'s binding sets ``agent``'s directory itself (``env`` or ``env_files``):
    Claude Code's ``CLAUDE_CONFIG_DIR`` or scratch directory, Codex's ``CODEX_HOME``.

    An unreadable config names nothing: the binding is not applied either, so the
    preferred rung is all that is left to decide (``harness.resolve_profile``).
    """
    if role is None:
        return False
    try:
        profile = load_config().team.profiles.get(role)
    except Exception:  # a broken config.toml costs the binding, never the launch
        return False
    if profile is None:
        return False
    return any(
        var in profile.env or var in profile.env_files
        for var in core.account_vars(core.kind(agent))
    )


def _leaving_account(
    accounts: Sequence[ClaudeAccount], leaving: Iterable[int], agent: str
) -> ClaudeAccount | None:
    """The ``agent`` account in ``leaving`` among ``accounts``; ``None`` when that slot is none
    of ``agent``'s (a move across agents starts afresh, and a number of another agent's would
    name the wrong slot)."""
    left = set(leaving)
    return next((a for a in accounts if a.agent == agent and a.slot in left), None)


def same_provider(
    accounts: Sequence[ClaudeAccount],
    leaving: Iterable[int],
    *,
    agent: str,
    ran_on: str | None = None,
) -> list[ClaudeAccount]:
    """``accounts`` a session of ``agent`` leaving the slot in ``leaving`` may move to: those it
    would not cross to another model provider on, by THE crossing rule
    (``account_provider.crosses``), which ``fleet switch``, a restart and a fork ask too. So a
    Kimi-backed session goes only to a Kimi-backed slot, and an Anthropic one never to one: a
    session's thinking is signed by the provider that wrote it.

    ``ran_on``, the provider the session's spawn recorded (``account_provider.ran_on``), answers
    for it over its slot, as it does for the switch: after a forced removal the slot's number
    may name another account, an Anthropic one, and a Kimi-written session is Kimi's all the
    same (the hard reviewer's SF1 on #744). All of ``accounts`` when neither says: no
    ``ran_on``, and the slot none of ``agent``'s (:func:`_leaving_account`)."""
    gone = _leaving_account(accounts, leaving, agent)
    if gone is None and ran_on is None:
        return list(accounts)
    slot = gone.slot if gone is not None else None
    return [a for a in accounts if not account_provider.crosses(agent, slot, a, ran_on=ran_on)]


def _runs_elsewhere(gone: ClaudeAccount | None, ran_on: str | None) -> bool:
    """Whether the session leaving ``gone`` runs on another provider than its agent's own (a
    Kimi-backed one), read as :func:`same_provider` reads it (``account_provider.runs_on``)."""
    return account_provider.runs_on(gone, ran_on=ran_on) != account_provider.OWN_KEY


def auto_pickable(accounts: Sequence[ClaudeAccount]) -> list[ClaudeAccount]:
    """``accounts`` an automatic pick may take, in their order: every pick that is no one's
    choice (headroom, the order's rank 1, a hand-over, ``fleet switch`` without ``--to``) asks
    this. Left out, as a disabled one is, while a flag, a binding or a default still run it:

    - a provider-backed slot (Kimi's, Ergo's) the owner has not opted in
      (``core.auto_selectable``);
    - a provider-backed slot whose key its provider refused, or whose plan (a Kimi plan without
      Kimi Code; :func:`key_refused`): every request on it would fail, so it is never room,
      until its key is re-added or its provider answers it again;
    - a Kimi Code CLI slot whose login is on a workspace with no Kimi Code (:func:`_refused`),
      until the login is switched, signed in again or Kimi answers its usage."""
    allowed = [
        account
        for account in accounts
        if core.auto_selectable(account) and _refused(account, accounts) is None
    ]
    if not any(claude_provider.is_provided(account) for account in allowed):
        return allowed  # no store read for a machine with no provider-backed slot
    refused = refused_keys()
    return [account for account in allowed if not key_refused(account, refused)]


REFUSED_CAUSES: frozenset[UsageCause] = frozenset({UsageCause.key_refused, UsageCause.plan_refused})
"""The readings of a provider-backed slot every request on which would fail: its key refused,
or its plan (a Kimi plan without Kimi Code). Never room, and out of every automatic choice."""

KEY_REFUSED_PREFIX = "provider_key_refused:"
"""Store meta ``provider_key_refused:<slot>``: a provider-backed slot whose key its provider
refused, or whose plan (:data:`REFUSED_CAUSES`, recorded by :func:`read_usage`), holding that
key's fingerprint (``core.provider_fingerprint``, never the key). Kept across processes, so the
hook that asks :func:`somewhere_to_hand_over` without a request knows it too. A re-added key
has another fingerprint and is judged afresh; an answer the provider gives the key clears
it."""


def refused_keys() -> dict[int, str]:
    """Every recorded key refusal (:data:`KEY_REFUSED_PREFIX`), slot → fingerprint; ``{}``
    when the store cannot be read."""
    try:
        with store_session() as store:
            rows = store.list_meta(KEY_REFUSED_PREFIX)
    except sqlite3.Error:
        return {}
    found: dict[int, str] = {}
    for name, digest in rows.items():
        with contextlib.suppress(ValueError):
            found[int(name.removeprefix(KEY_REFUSED_PREFIX))] = digest
    return found


def key_refused(account: ClaudeAccount, refused: Mapping[int, str] | None = None) -> bool:
    """Whether ``account``'s provider refused the key it holds now, or the plan it is on
    (:data:`REFUSED_CAUSES`; ``refused``: a read of :func:`refused_keys` to share, else one is
    made)."""
    found = refused_keys() if refused is None else refused
    digest = found.get(account.slot)
    return digest is not None and digest == core.provider_fingerprint(account)


def _remember_refusals(
    store: ContextStore, accounts: Sequence[ClaudeAccount], readings: Mapping[int, ClaudeUsage]
) -> None:
    """Record a provider-backed slot's refused key, and forget it once the key is answered
    (:data:`KEY_REFUSED_PREFIX`), in :func:`read_usage`'s one store session."""
    for account in accounts:
        reading = readings.get(account.slot)
        if reading is None:
            continue
        digest = core.provider_fingerprint(account)
        if digest is None:
            continue
        name = f"{KEY_REFUSED_PREFIX}{account.slot}"
        if reading.cause in REFUSED_CAUSES:
            store.set_meta(name, digest)
        elif reading.available or reading.cause is UsageCause.not_reported:
            store.delete_meta(name)  # the key it holds now was answered: no refusal stands


def preferred_account(
    accounts: Sequence[ClaudeAccount], skip: Iterable[int] = (), notes: list[str] | None = None
) -> ClaudeAccount | None:
    """The machine default: the first enabled, signed-in account in priority order.

    There is no separate default to pick (#8 on the board): rank 1 IS the
    default, and an account that cannot run a launch — disabled, or with no
    login — hands the place to the next. One in ``skip`` (the account a
    hand-over is leaving) is passed over with a note, said as the rungs above
    say it (review of #205, fourth round).

    A Kimi-backed slot no automatic pick may take (:func:`auto_pickable`: not opted in, or
    its key refused) is passed over as a disabled one is, rank 1 included: an order that came
    from creation is no choice of the owner's (manager's decision, board seq 31237).
    ``--account``, a role binding, a default or ``accounts enable`` run it.
    """
    signed = signed_in_keys(accounts)
    pickable = {account_key(account) for account in auto_pickable(accounts)}
    for account in accounts:
        if account.disabled or account_key(account) not in signed:
            continue
        if (account.agent, account.slot) not in pickable:  # held out, or its key refused
            continue
        if account.slot in skip:
            if notes is not None:
                notes.append(
                    f"{_named(account)} (preferred, rank {account.position}) is the "
                    "account being left — skipped"
                )
            continue
        return account
    return None


# --- arranging: the writers ---------------------------------------------------------------------
#
# Every writer resolves its reference FIRST (a bad name is a usage error, not a
# half-applied change), then opens the store once. They raise AccountsError
# subclasses with a sentence — never a traceback — because the CLI and the page
# both show the message as-is.


def set_default(
    ref: str | None, *, project: ProjectInfo | None = None, agent: str | None = None
) -> ClaudeAccount | None:
    """Make ``ref`` ``project``'s default and return it (``None`` clears) — or, with no
    project, move ``ref`` to rank 1 of the one order, which is what the machine default is.

    A project default is stored as the SLOT NUMBER, resolved now: the project
    table is ours, and a number cannot go stale the way a typed alias could.
    ``remove`` clears every project default that names the slot it removes. The
    machine's cannot be cleared: some account is always first in the order.

    A project's default is PER AGENT: ``ref``'s account sets its own agent's, and a clear
    clears ``agent``'s (Claude Code's unless named). Given both, ``ref`` must be an
    account of ``agent``. The machine's is one, whatever agent rank 1 is.
    """
    if project is None and ref is None:
        raise AccountsError(
            "the machine default is rank 1 of the priority order and cannot be cleared — "
            "reorder instead"
            + prog.shell_advice(f": {prog.word()} accounts move <slot|alias|email> top")
        )
    account = resolve(ref, agent=agent) if ref is not None else None
    if account is not None:
        _take_on(account)
    whose = account.agent if account is not None else agent or AGENT
    if account is not None and account.disabled:
        # Accepted silently, the default was a rung `choose` skipped on every
        # launch, and only doctor said so (review of #205, third round).
        raise AccountsError(
            f"{core.label(account)} (slot {account.slot}) is disabled, so no launch would "
            "pick it — enable it first"
            + prog.shell_advice(f": {prog.word()} accounts enable {ref_for(account)}")
        )
    # Rank 1 is what an automatic pick takes first, which a Kimi-backed slot not opted in
    # never is: naming it the machine's default is the owner's opt-in (manager's call, board
    # seq 31309; decision 31237 lists an explicit default), so it is opted in, as `accounts
    # enable` would, once the order says it is rank 1: a write the store refused leaves it as
    # it was (hard reviewer's N3 on #744). `accounts move <it> top` opts nothing in.
    opt_in = (
        account is not None
        and project is None
        and (not core.auto_selectable(account) or core.enabled_before(account))
    )
    if opt_in and account is not None:
        _refuse_a_damaged_mark(account)  # before the order is written, which would stay changed
    try:
        with store_session() as store:
            # The row must exist before it can be the default.
            arranged = {each.slot for each in _arranged(store)}
            if project is not None:
                if account is None:
                    # A delete, which needs no row: registering the directory first
                    # brought a forgotten project back (review of #168, round 2).
                    store.clear_project_setting(project.id, project_account_key(whose))
                else:
                    # Choosing the account a project launches under is choosing the
                    # project (#139): it is listed from now on, as after a `context
                    # add --project` there. Clearing that choice adds nothing.
                    store.onboard_project(project)
                    store.set_project_setting(
                        project.id, project_account_key(whose), str(account.slot)
                    )
            elif account is not None:
                # The rank writers ignore an unknown slot, so a slot removed since
                # resolve() would print "moved to rank 1" over an order nothing changed.
                if account.slot not in arranged:
                    raise KeyError(account.slot)
                _refuse_a_shared_numbers_rank(store, [account])
                _rank_first(store, [account])
    except KeyError as exc:
        raise NoSuchAccount(_vanished(account, whose)) from exc
    except sqlite3.Error as exc:
        raise AccountsUnreadable(f"the accounts registry cannot be written ({exc})") from exc
    if opt_in and account is not None:
        _opt_in(account, True)
    return account


def _vanished(account: ClaudeAccount | None, agent: str = AGENT) -> str:
    """The store refused a slot the reconcile had just seen: removed underneath us. Worded
    by the slot's own agent (``AgentAccounts.noun``), as every not-found message here is."""
    slot = account.slot if account is not None else "?"
    noun = core.kind(account.agent if account is not None else agent).noun
    return (
        f"no {noun} account in slot {slot} any more — it was removed meanwhile"
    ) + prog.shell_advice(f"; see: {prog.word()} accounts")


def project_default(project: ProjectInfo, *, agent: str = AGENT) -> ClaudeAccount | None:
    """The account ``project`` defaults to, or ``None`` when it has none (or it vanished).

    One guarded store open for the slot and the list it is looked up in
    (:func:`_read_registry`, as ``choose`` reads them): it took two, the second
    with a directory scan of its own (review of #205, fourth round). An
    unreadable store reads as no default, as it always did.
    """
    accounts, _note, slot = _read_registry(project, agent=agent)
    if slot is None:
        return None
    return next((a for a in accounts if a.slot == slot and a.agent == agent), None)


def machine_default(agent: str | None = None) -> ClaudeAccount | None:
    """What a launch runs under when nothing more specific says: :func:`preferred_account`.

    Rank 1 of the one order, whatever agent it is; ``agent`` asks for that agent's own
    (its first account in the order that can run a launch), as a launch pinned to it takes.
    """
    accounts, note = _read_arranged()
    if note is not None:
        return None
    return preferred_account(
        [a for a in accounts if agent is None or a.agent == agent] if agent else accounts
    )


def set_alias(ref: str, alias: str | None) -> ClaudeAccount:
    """Name a slot (``None`` unnames it). The name must be free and well-formed.

    Free whatever its case: the store's unique index compares the stored
    text, and ``Work`` beside ``work`` would be two slots that ``--account
    work`` cannot tell apart, so another slot's name in any case is taken.
    """
    account = resolve(ref)
    _take_on(account)
    normalised = core.normalise_alias(alias, slot=account.slot) if alias is not None else None
    try:
        with store_session() as store:
            arranged = _arranged(store)
            if normalised is not None and any(
                (other.agent, other.slot) != (account.agent, account.slot)
                and _same_alias(other.alias, normalised)
                for other in arranged
            ):
                # Every agent's slots are arranged here: one name, one account, across all.
                raise AccountsError(
                    f"the alias {normalised!r} is already taken"
                    + prog.shell_advice(f" — see: {prog.word()} accounts")
                )
            try:
                if core.kind(account.agent).legacy_slots:
                    store.set_claude_account_alias(account.slot, normalised)
                else:
                    store.set_agent_account_alias(account.agent, account.slot, normalised)
            except sqlite3.IntegrityError as exc:
                raise AccountsError(
                    f"the alias {normalised!r} is already taken"
                    + prog.shell_advice(f" — see: {prog.word()} accounts")
                ) from exc
            except KeyError as exc:
                raise NoSuchAccount(_vanished(account)) from exc
            return next(
                a for a in _arranged(store) if (a.agent, a.slot) == (account.agent, account.slot)
            )
    except sqlite3.Error as exc:
        raise AccountsUnreadable(f"the accounts registry cannot be written ({exc})") from exc


def set_disabled(ref: str, disabled: bool) -> ClaudeAccount:
    """Take a slot out of (or back into) automatic selection. It stays usable by name.

    Enabling a Kimi-backed slot is also the owner's opt-in to automatic selection, which a new
    one is held out of (``core.auto_selectable``); disabling it withdraws that too."""
    account = resolve(ref)
    _take_on(account)
    _opt_in(account, not disabled)
    try:
        with store_session() as store:
            _arranged(store)
            try:
                if core.kind(account.agent).legacy_slots:
                    store.set_claude_account_disabled(account.slot, disabled)
                else:
                    store.set_agent_account_disabled(account.agent, account.slot, disabled)
            except KeyError as exc:
                raise NoSuchAccount(_vanished(account)) from exc
            return next(
                a for a in _arranged(store) if (a.agent, a.slot) == (account.agent, account.slot)
            )
    except sqlite3.Error as exc:
        raise AccountsUnreadable(f"the accounts registry cannot be written ({exc})") from exc


def _opt_in(account: ClaudeAccount, on: bool) -> None:
    """``claude_kimi.set_auto``, and an enable it could not record refused, naming the file: the
    account would be called enabled, and no automatic pick would take it."""
    from aisquare.core.agent_adapters import claude_kimi

    try:
        recorded = claude_kimi.set_auto(account, on)
    except (OSError, ValueError) as exc:
        raise AccountsError(f"slot {account.slot}'s marker cannot be written ({exc})") from exc
    if on and not recorded and core.needs_opt_in(account):
        raise _damaged_mark(account)


def _damaged_mark(account: ClaudeAccount) -> AccountsError:
    marker = claude_provider._marker(account)
    # Without its marker a slot rlx made is no account any more; the plain home's is made anew.
    cure = "" if account.managed else "; delete that file, then enable the account again"
    return AccountsError(f"slot {account.slot} is not enabled: {marker} is damaged{cure}")


def _refuse_a_damaged_mark(account: ClaudeAccount) -> None:
    """Refuse what would enable ``account`` where its marker holds no JSON object (:func:`_opt_in`
    could not record it). One that is not there yet, or cannot be read, is the write's to say."""
    try:
        claude_provider.read_marker(claude_provider._marker(account))
    except OSError:
        return
    except ValueError as exc:
        raise _damaged_mark(account) from exc


def hooks_missing_note(account: ClaudeAccount) -> str | None:
    """That no agent starts in ``account``'s home, enabled or not, until rlx's hooks are in it: a
    home of the person's own, which no launch connects (``fleet``'s launch refuses it). At a shell
    the command that installs them; in the app, where no page connects every such home, an account
    of rlx's own, which its sign-in connects, and this one disabled, or a pick still takes it and
    is refused. ``None`` where a launch has nothing to refuse."""
    home = account.config_dir
    if account.managed or not get_adapter(account.agent).capabilities.hooks_before_launch:
        return None
    if agent_core.hooks_disabled(account.agent, home) or not home.is_dir():
        return None
    try:
        if agent_core.connected(account.agent, home):
            return None
    except Exception:  # a settings file that cannot be read holds no hooks (``core.hooks_in``)
        pass
    return f"rlx's hooks are not in {home}, and no agent starts there without them" + (
        prog.shell_advice(
            f" — run: {agents_service.config_dir_command('connect', account.agent, home)}",
            app=". Disable this one and add "
            f"{core.with_article(core.agent_label(account.agent))} account on the Accounts page "
            "instead: rlx puts them in that one itself",
        )
    )


def reorder(refs: Sequence[str]) -> list[ClaudeAccount]:
    """Put ``refs`` first, in that order; everything else keeps its relative order after them.

    One registry read for every reference, one store open for the write: each
    ``resolve`` used to reopen the store and rescan the directories, N times
    per ``↑`` (review of #205, third round).
    """
    accounts, note = _read_arranged()
    order = [_resolve_in(accounts, ref, note=note) for ref in refs]
    if [account for account in order if _take_on(account)]:
        accounts, note = _read_arranged()
        order = [_resolve_in(accounts, ref, note=note) for ref in refs]
    _refuse_with_the_store(order)
    return _write_order(order)


def _refuse_with_the_store(accounts: Sequence[ClaudeAccount]) -> None:
    """:func:`_refuse_a_shared_numbers_rank` in a store of its own."""
    try:
        with store_session() as store:
            _refuse_a_shared_numbers_rank(store, accounts)
    except sqlite3.Error as exc:
        raise AccountsUnreadable(f"the accounts registry cannot be read ({exc})") from exc


def _take_on(account: ClaudeAccount) -> bool:
    """Arranging an agent's plain home that is not one of the accounts yet (an alias, a
    place in the order, a default, disabled) is adding it: aisquare takes it on
    (``core.take_on_plain_home``), and it is listed from now on (``core.plain_home_counts``).
    Whether it had to."""
    if account.managed or core.plain_home_counts(account):
        return False
    core.take_on_plain_home(account.agent)
    return True


def _write_order(order: Sequence[ClaudeAccount]) -> list[ClaudeAccount]:
    """``order``'s slots first, in that order, in the one order across agents (the rest
    keep theirs after them), and each agent's of them first in its own ranking."""
    try:
        with store_session() as store:
            _rank_first(store, order)
            return _arranged(store)
    except sqlite3.Error as exc:
        raise AccountsUnreadable(f"the accounts registry cannot be written ({exc})") from exc


def _rank_first(store: ContextStore, order: Sequence[ClaudeAccount]) -> None:
    """:func:`_write_order` in a store already open: what :func:`set_default` moves to rank 1."""
    current = _arranged(store)
    wanted = [a.slot for a in order]
    store.rank_accounts([*wanted, *(a.slot for a in current if a.slot not in wanted)])
    for agent in dict.fromkeys([AGENT, *(a.agent for a in order)]):
        slots = [a.slot for a in order if a.agent == agent]
        if core.kind(agent).legacy_slots:
            store.order_claude_accounts(slots)
        elif slots:
            store.order_agent_accounts(agent, slots)


Direction = Literal["up", "down", "top", "bottom"]


def move(ref: str, direction: Direction) -> list[ClaudeAccount]:
    """Move one slot a step (or all the way) in the priority order — one read, one write.

    In the one order across agents: a Codex account moves past a Claude account as past
    another Codex one, and the agent of the account on top is the agent a launch that
    nothing pins runs (:func:`agent_pick`).
    """
    accounts, note = _read_arranged()
    account = _resolve_in(accounts, ref, note=note)
    if _take_on(account):
        accounts, note = _read_arranged()
        account = _resolve_in(accounts, ref, note=note)
    _refuse_with_the_store([account])
    order = list(accounts)
    index = next(
        at for at, a in enumerate(order) if (a.agent, a.slot) == (account.agent, account.slot)
    )
    order.pop(index)
    if direction == "up":
        order.insert(max(index - 1, 0), account)
    elif direction == "down":
        order.insert(min(index + 1, len(order)), account)
    elif direction == "top":
        order.insert(0, account)
    else:
        order.append(account)
    return _write_order(order)


def forget_arrangement(slot: int, account: ClaudeAccount | None = None) -> None:
    """Drop a removed slot's row and every project default that named it.

    Best effort, after the directory is already gone: a registry that cannot
    be written leaves rows the next read prunes anyway (``_arranged``), and a
    project default pointing at a missing slot is reported by ``choose`` and
    ``doctor`` rather than silently honoured.
    """
    # Two agents' accounts can hold one number (0.9.2 added one in a Codex account's, #100):
    # removing one leaves the other's row, its project defaults and, while it is listed, its
    # rank and readings.
    agents = [account.agent] if account is not None else list(core.account_agents())
    still = account is not None and any(
        each.slot == slot and each.agent != account.agent for each in core.list_accounts()
    )
    with contextlib.suppress(sqlite3.Error), store_session() as store:
        if any(core.kind(agent).legacy_slots for agent in agents):
            store.delete_claude_account(slot)
        # Its place in the one order too: left, the next `accounts add` took this number and
        # this place with it (review r40 of #113, finding 2).
        ranks = store.account_ranks()
        if slot in ranks and not still:
            store.rank_accounts(
                [kept for kept in sorted(ranks, key=ranks.__getitem__) if kept != slot]
            )
        for agent in agents:
            if not core.kind(agent).legacy_slots:
                store.delete_agent_accounts(agent, [slot])
            key = project_account_key(agent)
            for project_id, value in store.project_settings(key).items():
                if value == str(slot):
                    store.clear_project_setting(project_id, key)
        if not still:
            # The readings too: keyed on the slot alone, they would rate the next
            # occupant's first window against this login's history (third round).
            store.delete_usage_samples(slot)
            store.set_ui_state(_BACKOFF_KEY.format(slot=slot), None)  # its wait (F1 of #400)
            store.set_ui_state(_FAMILY_KEY.format(slot=slot), None)  # and its family weeks
            store.set_ui_state(_TOKEN_REFRESH_KEY.format(slot=slot), None)  # a token's refresh
        # And the login last seen in its Keychain item: the next occupant's is its own.
        gone = account if account is not None else core.find_account(slot)
        seen = _seen_key(gone) if gone is not None else None
        if seen is not None:  # one whose login is in no item it names has no such row
            store.set_ui_state(seen, None)


# --- usage ------------------------------------------------------------------------------


def http_get(
    url: str, headers: Mapping[str, str], timeout: float
) -> tuple[int, bytes, Mapping[str, str]]:
    """THE GET an account's provider is asked with: Anthropic's usage endpoint, and Kimi's
    (``claude_kimi.ask``: its usage read, the doctor's ``--live`` and the add command's key
    check). An HTTP error status is an answer, not an exception; the network's and TLS's
    failures raise (``OSError``). The answer's headers come back too: a 429's ``Retry-After``
    says how long to wait (F1 of #400). A test stubs this one name."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with tls.urlopen(request, timeout=timeout) as response:
            return int(response.status), bytes(response.read()), dict(response.headers.items())
    except urllib.error.HTTPError as exc:
        sent = dict(exc.headers.items()) if exc.headers is not None else {}
        return int(exc.code), bytes(exc.read() or b""), sent


_FAMILIES = core.MODEL_FAMILY_NAMES
"""The model families a per-family window or limit can name (``opus``, ``sonnet``…)."""

UNKNOWN_FAMILY = "unknown"
"""The ``family`` a pick weighs for an agent of AISquare's model ladders whose model is not on
record (:func:`session_family`): every family's week and limit mark counts for it, the fullest
week the one that blocks (:func:`family_week`, :meth:`LimitMark.blocks`). Weighed as no family
at all, an agent whose session never reported its model was moved onto an account whose Opus
week was spent, and refused on its first request. Never a window's name."""


def session_family(agent: str | None, model: str | None) -> str | None:
    """The model family a pick weighs for a session of ``agent`` running ``model`` (#277): for
    an agent of AISquare's model ladders (``capabilities.model_ladders``: Claude Code), its
    model's family (``harness.model_family``), else :data:`UNKNOWN_FAMILY`: no model on record,
    or one of no family; ``None`` for an agent whose models are its own, whose accounts keep no
    family weeks. ``agent`` ``None`` is the default agent's (``recorded_adapter``)."""
    adapter = recorded_adapter(agent)
    if adapter is None or not adapter.capabilities.model_ladders:
        return None
    return model_family(model) or UNKNOWN_FAMILY


def family_week(reading: ClaudeUsage, family: str | None) -> tuple[str, float] | None:
    """The family week that counts for an agent of ``family``, by name, and its percent USED:
    that family's; for :data:`UNKNOWN_FAMILY` the fullest ``reading`` has, the one that refuses
    it whichever family it runs (a tie goes to the first name, so the answer is one). ``None``
    for no family, or no such week read."""
    if family is None:
        return None
    weeks = reading.family_week_percent
    if family == UNKNOWN_FAMILY:
        if not weeks:
            return None
        name = max(sorted(weeks), key=lambda each: weeks[each])
        return name, weeks[name]
    own = weeks.get(family)
    return None if own is None else (family, own)


# --- why there is no reading, and what to do about it --------------------------------------------
#
# Every reading with nothing to show carries a cause (`UsageCause`) and the fix for it,
# stamped in ONE place, `unreadable_usage`; the fixes are the one table `USAGE_FIXES`. The
# Accounts page shows the two on hover over its '!', and `accounts usage` beside the
# reason: neither works out the cause or the fix from the reason's words.


def _log_in(agent: str | None = None, slot: int | None = None) -> str:
    """How a slot of ``agent`` (Claude Code's when ``None``) is signed in: *Log in* on its
    row, or in a terminal ``aisquare accounts run <slot>`` with the agent's own sign-in
    command after it (``AgentAccounts.sign_in_args``: Codex's ``login --device-auth``, as the
    doctor's accounts row says it), else with what to type once its TUI opens (``relogin``: Claude
    Code's ``/login``). Never another agent's remedy (SCOPE #113 091, item 17), nor another way
    than ``slot``'s own, for an agent with several (``core.sign_in_of``)."""
    accounts = core.kind(agent or core.AGENT)
    account = core.find_account(slot, agent) if accounts.sign_ins and slot is not None else None
    sign_in = core.sign_in_of(account).args if account is not None else accounts.sign_in_args()
    run = "{program} accounts run {slot}"
    if sign_in:
        run = " ".join((run, *sign_in))
    elif accounts.relogin:
        run = f"{run}, then {accounts.relogin}"
    return f"press Log in (in a terminal: {run})"


def _refresh_token(agent: str | None = None) -> str:
    """How a slot of ``agent`` whose token expired or was refused gets a fresh one: the agent
    refreshes it in a session on that slot."""
    return (
        "press Log in, or open a session on this account ({program} accounts run {slot}): "
        f"{core.agent_label(agent or core.AGENT)} refreshes the token"
    )


def _refreshing(agent: str | None = None) -> str:
    """What to do while ``agent``'s quiet refresh of a slot's stale token runs (Claude Code's
    when ``None``): nothing yet, it is the agent's own (``AgentAccounts.refresh_args``)."""
    return (
        f"none needed yet, {core.agent_label(agent or core.AGENT)} refreshes the token "
        "{at}(Log in is offered if that fails)"
    )


_LOG_IN = _log_in()
_REFRESH_TOKEN = _refresh_token()
_SIGN_IN_FIXES: dict[UsageCause, Callable[[str | None], str]] = {
    UsageCause.not_signed_in: _log_in,
    UsageCause.token_missing: _log_in,
    UsageCause.token_expired: _refresh_token,
    UsageCause.token_rejected: _refresh_token,
    UsageCause.token_refreshing: _refreshing,
}
"""The causes whose fix names the agent: its sign-in, its token refresh (:func:`usage_fix`)."""
_THEN_REFRESH_IN_APP = "then ↻ Refresh usage"
_THEN_REFRESH = f"{_THEN_REFRESH_IN_APP} (or --refresh)"

USAGE_FIXES: dict[UsageCause, str | None] = {
    UsageCause.not_signed_in: _LOG_IN,
    UsageCause.token_missing: _LOG_IN,
    UsageCause.token_expired: _REFRESH_TOKEN,
    UsageCause.token_rejected: _REFRESH_TOKEN,
    UsageCause.token_refreshing: _refreshing(),
    UsageCause.keychain_locked: (
        f"unlock the login keychain (Keychain Access, or log out and back in), {_THEN_REFRESH}"
    ),
    # Never an unlock asked for here: the Mac's own asq reads the Keychain and records what it
    # read, and this session shows that by itself (`_logins`).
    UsageCause.keychain_locked_ssh: (
        "open rlx on the Mac itself, which records usage for this session too; "
        f"or run security unlock-keychain here, {_THEN_REFRESH}"
    ),
    UsageCause.keychain_refused: f"allow rlx in Keychain Access, {_THEN_REFRESH}",
    UsageCause.keychain_timeout: (
        f"answer the Keychain's prompt if one is waiting, {_THEN_REFRESH}"
    ),
    # A Keychain that would not say is not asked again by itself (core.read_keychain).
    UsageCause.keychain_failed: "↻ Refresh usage (or --refresh) asks the Keychain again",
    UsageCause.rate_limited: "none needed, reads resume {at}by themselves",
    UsageCause.unreachable: "check the network or HTTPS_PROXY",
    UsageCause.tls_bundle: tls.BUNDLE_FIX,  # the same words as doctor's tls row
    UsageCause.tls_cert: tls.CERT_HINT,
    UsageCause.http_error: None,
    UsageCause.bad_answer: None,
    UsageCause.read_failed: None,
    # Kimi keeps its figures to its own CLI: limits come from the errors a session hits.
    UsageCause.not_reported: None,
    # Kimi refused the slot's key: revoked or wrong, so only a new one brings it back. Another
    # provider's slot's re-add is its own (KEY_REFUSED_FIXES).
    UsageCause.key_refused: (
        "re-add its key: {program} accounts add --kimi --slot {slot} (until then no "
        "automatic choice takes it)"
    ),
    # Kimi took the key and refused the plan: only a plan or seat with Kimi Code mends it, and
    # the next read that Kimi answers brings the slot back. Never a new key.
    UsageCause.plan_refused: (
        "move the Kimi account to a plan that includes Kimi Code (a Kimi Business member needs "
        "a seat that includes it); until Kimi answers it again no automatic choice takes it"
    ),
    # Kimi took the key and said why it would not answer (its words are the reason): the next
    # read asks again, and nothing done here makes Kimi answer sooner.
    UsageCause.turned_away: None,
}
"""What to do about each cause, ``{slot}``, ``{at}`` and ``{program}`` (the word hints print,
``core.program.word``) filled in by :func:`usage_fix`; ``None``
where nothing done on this machine helps, which :data:`NO_FIX` says."""

KEY_REFUSED_FIXES: dict[str, str] = {
    # Bedrock refused an Ergo slot's key (expired, revoked, or its IAM user lost Bedrock):
    # only a new one brings it back, made in the Bedrock console.
    claude_provider.ERGO: (
        "re-add its key: {program} accounts add --ergo --slot {slot} (until then no "
        "automatic choice takes it)"
    ),
}
"""A key slot's re-add by its provider (``claude_provider.PROVIDERS``' names), for a provider
other than Kimi, whose is :data:`USAGE_FIXES`' own: :func:`usage_fix` takes it for
``key_refused`` on that provider's slot."""

_KEY_CAUSES: frozenset[UsageCause] = frozenset({UsageCause.token_missing, UsageCause.key_refused})
"""The causes whose fix on a key slot is a new key, worded by the slot's provider."""

TLS_BUNDLE_REASON = core.TLS_BUNDLE_REASON
"""Why there is no reading when ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` will not load (#403)."""
TLS_CERT_REASON = core.TLS_CERT_REASON
"""Why there is no reading when the endpoint's certificate did not verify (#403)."""

NO_FIX = "fix: none from here, the next read tries again by itself"
"""What :func:`fix_line` says for a cause with no fix (:data:`USAGE_FIXES`)."""


def usage_fix(
    cause: UsageCause,
    *,
    slot: int | None = None,
    until: datetime | None = None,
    agent: str | None = None,
    provider: str | None = None,
) -> str | None:
    """What to do about ``cause`` on slot ``slot`` (:data:`USAGE_FIXES`): ``until`` is a rate
    limit's end, ``reads resume at 14:32 by themselves``, or a stale token's retry. A
    sign-in's or a token's fix is the slot's agent's own (``agent``, Claude Code's when
    ``None``: :data:`_SIGN_IN_FIXES`); a key's is its ``provider``'s (``kimi``, ``ergo``)."""
    own = _SIGN_IN_FIXES.get(cause)
    fix = own(agent) if own is not None and agent is not None else USAGE_FIXES[cause]
    if own is _log_in and agent is not None:
        fix = _log_in(agent, slot)
    if cause is UsageCause.key_refused and provider is not None:
        fix = KEY_REFUSED_FIXES.get(provider, fix)
    if fix is None:
        return None
    at = f"at {until.astimezone().strftime('%H:%M')} " if until is not None else ""
    filled = {"slot": "<slot>" if slot is None else slot, "at": at}
    return prog.shell_advice(
        fix.format(**filled, program=prog.word()), app=_app_fix(cause, agent, fix).format(**filled)
    )


def _app_fix(cause: UsageCause, agent: str | None, fix: str) -> str:
    """What asq says to do about ``cause``: the shell's ``fix`` without the terminal's way, as
    the Accounts row has Log in and ↻ Refresh usage (R13b)."""
    if cause in (UsageCause.not_signed_in, UsageCause.token_missing):
        return "press Log in"
    if cause in (UsageCause.token_expired, UsageCause.token_rejected):
        return (
            "press Log in, or open a session on this account: "
            f"{core.agent_label(agent or core.AGENT)} refreshes the token"
        )
    return _APP_FIXES.get(cause, fix)


_APP_FIXES: dict[UsageCause, str] = {
    UsageCause.keychain_locked: (
        "unlock the login keychain (Keychain Access, or log out and back in), "
        f"{_THEN_REFRESH_IN_APP}"
    ),
    UsageCause.keychain_locked_ssh: (
        "open rlx on the Mac itself, which records usage for this session too"
    ),
    UsageCause.keychain_refused: f"allow rlx in Keychain Access, {_THEN_REFRESH_IN_APP}",
    UsageCause.keychain_timeout: (
        f"answer the Keychain's prompt if one is waiting, {_THEN_REFRESH_IN_APP}"
    ),
    UsageCause.keychain_failed: "↻ Refresh usage asks the Keychain again",
    UsageCause.tls_cert: tls.CERT_FIX,
    UsageCause.key_refused: (
        "press Replace key on its row (until then no automatic choice takes it)"
    ),
}
"""asq's words for the causes whose shell fix (:data:`USAGE_FIXES`) names a command or a flag."""


def unreadable_usage(
    cause: UsageCause,
    reason: str,
    *,
    slot: int | None = None,
    agent: str | None = None,
    fix_of: UsageCause | None = None,
    provider: str | None = None,
    **fields: Any,
) -> ClaudeUsage:
    """A reading with nothing to show: ``reason`` says what is wrong, and ``cause`` and its
    fix (:func:`usage_fix`, in the words of the slot's ``agent``) are stamped here, the one
    place they are. ``fix_of`` is the cause whose fix it takes instead, where the slot's
    remedy is not its agent's: a key slot with no key to send is given a key, never signed in
    (#106)."""
    until = fields.get("rate_limited_until") or fields.get("refresh_retry_at")
    return ClaudeUsage(
        available=False,
        reason=reason,
        cause=cause,
        fix=usage_fix(fix_of or cause, slot=slot, until=until, agent=agent, provider=provider),
        **fields,
    )


NOT_REPORTED_LINE = "its limits come from the errors its sessions hit"
"""What :func:`fix_line` says under a provider that keeps its figures to its own client (a
Kimi-backed slot, ``UsageCause.not_reported``): nothing is wrong, and nothing here would bring
a figure, so no fix; where its limits come from instead."""


def fix_line(reading: ClaudeUsage) -> str:
    """``fix: press Log in …``, or :data:`NO_FIX` for a reading whose cause has none, or
    :data:`NOT_REPORTED_LINE` for a provider that reports no usage here."""
    if reading.cause is UsageCause.not_reported:
        return NOT_REPORTED_LINE
    return f"fix: {reading.fix}" if reading.fix else NO_FIX


def kept_fix_line(
    reading: ClaudeUsage, *, slot: int | None = None, agent: str | None = None
) -> str | None:
    """``fix: point SSL_CERT_FILE …``: the fix for the failed try a kept reading stands in
    for (:attr:`~ClaudeUsage.last_failed_cause`, :data:`USAGE_FIXES`, in the words of the
    slot's ``agent``: a stale token being refreshed names the agent refreshing it), or
    :data:`NO_FIX`; ``None`` for a live reading, or a kept one recorded before the cause was."""
    cause = reading.last_failed_cause
    if not reading.available or reading.last_failed_reason is None or cause is None:
        return None
    fix = usage_fix(
        cause,
        slot=slot,
        until=reading.rate_limited_until or reading.refresh_retry_at,
        agent=agent,
    )
    return f"fix: {fix}" if fix else NO_FIX


def explain_usage(reading: ClaudeUsage) -> str:
    """``the stored token has expired; fix: press Log in …``: the reason and its fix in one
    line, for a surface with no hover (``accounts list --usage``, ``accounts usage``). A
    provider that keeps its figures to its own client (a Kimi-backed slot) is a plain note:
    nothing is wrong, and nothing here would bring a figure (:data:`NOT_REPORTED_LINE`)."""
    return f"{reading.reason or 'unavailable'}; {fix_line(reading)}"


_EXPIRED = core.TOKEN_EXPIRED_REASON
_no_login_reason = core.no_login_reason
_keychain_cause = core.keychain_cause


def awaits_refresh(status: ClaudeAccountStatus, reading: ClaudeUsage | None) -> bool:
    """Whether a row whose token :func:`describe` read as expired leaves the word to its
    reading rather than offer a log-in at once: Claude Code may yet refresh it
    (:func:`_refresh_stale`). So for an enabled account until its reading says a log-in is
    needed — owed, refreshed, or still refreshing (its last good reading shown). A disabled
    account is never refreshed: its expired token asks for a log-in at once, as before."""
    return (
        status.token_state == "expired"
        and not status.account.disabled
        and not (reading is not None and reading.needs_login)
    )


def usage_problem(status: ClaudeAccountStatus, reading: ClaudeUsage | None) -> ClaudeUsage | None:
    """Why a row has no usage to show, worst first — or ``None`` when it shows a reading
    (a kept one too: F1 of #400) or one is still owed.

    No login, then a token gone or expired, all read from ``status`` without a request;
    then the reading's own cause (a 401, a locked Keychain, the endpoint). The page's
    '!' and its tooltip, and ``accounts usage``, are drawn from it alone. An expired token
    the quiet refresh may yet renew is the reading's to say (:func:`awaits_refresh`).
    """
    slot, agent = status.account.slot, status.account.agent
    if status.identity is None:
        return unreadable_usage(UsageCause.not_signed_in, "not signed in", slot=slot, agent=agent)
    if not status.signed_in:
        if status.provider is not None:  # a key slot: its key is gone, no login is (#106)
            return _no_key(status)
        if status.token_state == "expired":  # there, and nothing left to renew it with
            return unreadable_usage(
                UsageCause.token_missing,
                f"{core.agent_label(agent)}'s sign-in has ended",
                slot=slot,
                agent=agent,
            )
        return unreadable_usage(
            UsageCause.token_missing, _no_login_reason(), slot=slot, agent=agent
        )
    if status.token_state == "expired" and not awaits_refresh(status, reading):
        return unreadable_usage(
            UsageCause.token_expired, _EXPIRED, slot=slot, agent=agent, needs_login=True
        )
    if reading is not None and not reading.available:
        return reading
    return None


def no_key_reason(account: ClaudeAccount) -> str:
    """Why a key slot (``claude_provider.provider_of``) has no key to send, in the one set of
    words every surface says it in (its provider's: ``claude_provided.key_file_reason``): its
    usage, its rows, ``accounts list``'s cell and ``doctor``'s row, so a file that is there but
    not one key never reads as a key missing (the tester's verdict on #785)."""
    from aisquare.core.agent_adapters import claude_kimi, claude_provided

    found = claude_provider.provider_of(account)
    return claude_provided.key_file_reason(found) if found is not None else claude_kimi.NO_KEY


def _no_key(status: ClaudeAccountStatus) -> ClaudeUsage:
    """A key slot (``status.provider``) with no key to send: what its file says
    (:func:`no_key_reason`), and a refused key's fix, a new key (its row's *Replace key* in
    asq; ``accounts add --kimi --slot N`` at a shell), never Claude Code's sign-in."""
    return unreadable_usage(
        UsageCause.token_missing,
        no_key_reason(status.account),
        slot=status.account.slot,
        agent=status.account.agent,
        fix_of=UsageCause.key_refused,
        provider=status.provider.name if status.provider is not None else None,
    )


def usage(
    account: ClaudeAccount,
    *,
    now: datetime | None = None,
    fetch: Fetch | None = None,
    fresh: bool = False,
) -> ClaudeUsage:
    """The account's five-hour and seven-day windows, or why they cannot be read.

    Claude Code's are read from the endpoint (``core.endpoint_usage``): the token,
    from where Claude Code keeps it (``core.stored_login``: the credentials file,
    or on macOS the login Keychain), goes to ``core.USAGE_URL`` only, through
    ``fetch`` (:func:`http_get` unless given); a token that has already expired
    is not sent at all: only Claude Code refreshes it, on the account's next
    session or when :func:`read_usage` has it do so. A Keychain that would not show
    the token says why (locked, refused), and asks for no log-in. No reason ever
    carries the token.

    Another agent's come from its adapter's accounts slot: Codex's from the
    newest reading its own sessions recorded (``core.codex_accounts.usage``),
    with no request at all — ``fetch`` is never called for it.
    Claude Code's reading carries the per-family weeks too (#277:
    :attr:`ClaudeUsage.family_week_percent`), and folds ``limits[]`` and a
    ``locked_reason`` into its windows. ``fresh`` reads the login again rather
    than take the Keychain read this process kept: after a refresh, the token it left.
    """
    # The clock is this module's (``_now``), which a test or a caller pins: the adapter reads
    # a 429's wait, a token's expiry and a rollout's age against it, not against its own.
    moment = now or _now()
    reading = core.kind(account.agent).usage(
        account, now=moment, fetch=fetch or http_get, fresh=fresh
    )
    if reading.available and reading.fetched_at is None:
        reading = reading.model_copy(update={"fetched_at": moment})
    if reading.cause is not None and reading.fix is None:
        # The adapter set the kind of what went wrong; the fix for it is this module's one
        # table (:data:`USAGE_FIXES`), whichever agent's reading it is. A key slot with no key
        # to send needs a new key, as its rows say (:func:`_no_key`), never Claude Code's
        # sign-in: the cause is asked first, so no other reading reads the slot's marker.
        fix_of = reading.cause
        provided = claude_provider.provider_of(account) if fix_of in _KEY_CAUSES else None
        if fix_of is UsageCause.token_missing and provided is not None:
            fix_of = UsageCause.key_refused
        fix = usage_fix(
            fix_of,
            slot=account.slot,
            until=reading.rate_limited_until or reading.refresh_retry_at,
            agent=account.agent,
            provider=provided.name if provided is not None else None,
        )
        reading = reading.model_copy(update={"fix": fix})
    return reading


# --- usage over time, and picking by headroom (#146) ---------------------------------------------
#
# One reading says how full a window is; two say how fast it is filling. Every
# fetch made through `sample_usage` leaves a row in `claude_usage` (core.store,
# v16), and `usage_trend` turns this window's rows into "at this pace, N minutes
# to the limit". `headroom_choice` is the automatic pick `[accounts] pick =
# "headroom"` switches on: it reads every enabled, signed-in account ONCE,
# concurrently, and applies one rule to the fuller of each account's two
# windows (`headroom_percent`) — in priority order, the first account under
# `switch_at`; failing that, the one with the most room. Best effort at
# every step, because the endpoint is undocumented (§5): an account that does
# not answer is skipped with a note, and when none answers the caller's next
# rung (the preferred account, rank 1) decides exactly as it did before #146.

TREND_WINDOW = timedelta(minutes=60)
"""How far back `usage_trend` looks for the reading it rates against."""
TREND_MINIMUM = timedelta(minutes=2)
"""Two readings closer than this say nothing about a rate — noise, not a trend."""
HEADROOM_WORKERS = 4
"""How many usage fetches run at once when several accounts are read (one per account, capped)."""

RESET_JITTER = timedelta(seconds=60)
"""How far apart two ``resets_at`` readings may be and still name the SAME window.

Measured on the live endpoint (2026-09-13): one window's reset came back as
08:59:59.86, 09:00:00.26 and 08:59:59.62 on three calls seconds apart. Compared
for equality, every reading was a window of its own and no trend was ever
computed in production (review of #205, finding 3). A new window is hours away,
never seconds, so a minute tells them apart safely."""


def _same_window(a: datetime | None, b: datetime | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= RESET_JITTER


def accounts_settings() -> AccountsSettings:
    """``[accounts]`` — a default like every other one; an unreadable config costs the knobs."""
    try:
        return load_config().accounts
    except Exception:
        return AccountsSettings()


def somewhere_to_hand_over(
    leaving: int | None = None,
    *,
    agent: str | None = None,
    leaving_agent: str | None = None,
    ran_on: str | None = None,
) -> bool:
    """Whether a hand-over of an agent on slot ``leaving`` has an account to go to: an
    enabled, signed-in one other than ``leaving``. Not knowing which slot the agent is on
    (``None``), two such accounts, so that one is not the agent's. Given ``agent`` (the
    row's), only that agent's accounts count, as :func:`choose_for_handover` picks only
    among them: a Codex agent's limit is no hand-over to a Claude Code account.

    ``leaving`` is an account of ``leaving_agent``: ``agent``'s unless said (Claude Code's
    when neither is, as a row that names no agent is), and only that account is left out,
    by its agent and number. Another agent's account in the same number (a 0.9.2
    rollback's) is somewhere to go, and is signed in or not by its own login (#106):
    ``handoff.somewhere_across`` asks another agent's accounts this way.

    ``ran_on`` is the provider the leaving session's spawn recorded (the fleet row's
    ``launch_spec``: ``account_provider.ran_on``), which says where it may go over its slot, as
    for :func:`choose_for_handover`; it is ``agent``'s session's, so it weighs ``agent``'s
    accounts alone.

    Where the registry cannot be read, the answer comes from the slot directories it falls
    back to: which accounts are enabled is not known, but a disabled flag only takes an
    account away, so with no other signed-in slot there no hand-over can succeed, and a
    yes started a worker to say "not switched" at every limit (review of #259, round 15).
    With one, the hand-over is started (a no stopped the hook without a word, round 14), and
    :func:`choose_for_handover` picks nothing from that registry and says why, which the
    worker posts ("not switched — accounts registry unreadable …"). Where the slot
    directories cannot even be listed, nothing is known, and the answer is yes, for the
    worker to say so.

    ``on_limit = "switch"`` is the default since 0.8.1, so a machine with one account has it
    too. There every limit started a hand-over that could only refuse, posted "not
    switched" on the board each time, and held Remote's push of the limit 90 s for it
    (review of #259, round 13). ``choose`` drops its "nothing to pick" note for ``pick`` on
    the same grounds.
    """
    accounts, _note = _read_for_handover()
    if accounts is None:
        return True
    listed = [account for account in accounts if agent is None or account.agent == agent]
    left = (leaving_agent or agent or AGENT, leaving)
    if leaving is not None and (agent is None or agent == left[0]):
        # A Kimi-backed session to a Kimi-backed slot (`account_provider.crosses`), among the
        # leaving agent's own accounts; another agent's are asked as before.
        whose = left[0]
        recorded = ran_on if whose == agent else None
        mine = same_provider(
            [account for account in listed if account.agent == whose],
            (leaving,),
            agent=whose,
            ran_on=recorded,
        )
        gone = _leaving_account(mine, (leaving,), whose)
        if _runs_elsewhere(gone, recorded):
            # Its provider's limits are known only from the errors its sessions hit,
            # which the chooser reads as marks: one in force is no room, there as here.
            mine = _unmarked(mine)
        kept = {account_key(account) for account in mine}
        listed = [a for a in listed if a.agent != whose or account_key(a) in kept]
    listed = auto_pickable(listed)
    signed = signed_in_keys(listed)
    usable = [
        account_key(account)
        for account in listed
        if not account.disabled and account_key(account) in signed
    ]
    if leaving is None:
        return len(usable) >= 2
    return any(key != left for key in usable)


def _unmarked(accounts: Sequence[ClaudeAccount]) -> list[ClaudeAccount]:
    """``accounts`` with no limit mark in force that shuts them to everyone; a store that
    cannot be read marks none (the chooser then decides)."""
    try:
        marks = limit_marks()
    except (sqlite3.Error, OSError):
        return list(accounts)
    return [
        account
        for account in accounts
        if not any(mark.blocks(None) for mark in marks_on(account, marks))
    ]


def leaving_slot(account_slot: int | None, account: str | None) -> int | None:
    """The slot a hand-over moves an agent from, read as ``fleet.switch`` reads where it is:
    the row's (``FleetAgent.account_slot``, #145), else its session's config dir's
    (:func:`slot_of`); ``None`` when neither says.

    The StopFailure hook and Remote's needs scan both ask :func:`somewhere_to_hand_over`
    with it, so they agree. Remote asked with no slot, "two usable accounts", and the two
    disagreed where the agent's own account was no longer usable: the hook handed it over
    to the one left while Remote pushed the limit at once (review of #259, round 14).
    """
    if account_slot is not None:
        return account_slot
    return slot_of(account) if account else None


def sample_usage(
    account: ClaudeAccount, *, now: datetime | None = None, fetch: Fetch | None = None
) -> ClaudeUsage:
    """:func:`usage`, and a row in ``claude_usage`` when it answered.

    The row is the only side effect, and it is best effort: a store that cannot
    be opened costs the trend line, never the reading the caller asked for.
    """
    # Through `read_usage`, so a slot the endpoint asked to wait is not asked (review of
    # #408, N5): it records the answered reading the same way.
    return read_usage([account], now=now, fetch=fetch)[account.slot]


_FAMILY_KEY = "usage-family:{slot}"
"""The ``ui_state`` row that holds a slot's newest reading's per-family weeks, which the usage
history has no columns for (:func:`_record_sample`, :func:`_with_family_weeks`)."""


def _recorded(account: ClaudeAccount) -> bool:
    """Whether a reading of ``account`` is a sample worth keeping for a trend.

    A network reading is a moment of its own. A Codex reading is the newest one
    its sessions wrote, read again on every tick until the next turn writes
    another: kept, it would be the same sample once a minute, a rate of zero.
    """
    return core.kind(account.agent).network_usage


def _record_sample(
    store: ContextStore, account: ClaudeAccount, result: ClaudeUsage, now: datetime | None
) -> None:
    """The reading's row — and a limit mark for each family week it reads spent, which the
    row has no column for: a launch picks from the cache, and without the mark it would put
    an Opus agent on an account whose Opus week a live reading saw spent (#277).

    The family weeks themselves go in one ``ui_state`` row per slot, stamped with the
    sample they came with (:data:`_FAMILY_KEY`, no schema step). Served from the store, a
    reading had none, so ``accounts usage`` without ``--refresh``, nearly every read while
    asq runs, showed no family week, a spent one included (tester's pass on #401, (a))."""
    for family, percent in result.family_week_percent.items():
        resets = result.family_week_resets_at.get(family)
        if percent >= 100 and resets is not None:
            _write_limit(
                store, account.slot, family, resets, how="read", now=now, agent=account.agent
            )
    sample = UsageSample(
        slot=account.slot,
        fetched_at=result.fetched_at or now or _now(),
        session_percent=result.session_percent,
        session_resets_at=result.session_resets_at,
        week_percent=result.week_percent,
        week_resets_at=result.week_resets_at,
        token_fingerprint=_token_fingerprint(account),
        windows=result.windows,
    )
    store.add_usage_sample(sample)
    token = sample.token_fingerprint
    if (
        token is not None
        and core.keychain_platform()
        and core.has_stored_login(account)  # one whose login is in no item it names: no row
        and not _noted_lately(account, token)
    ):
        # Read here: the login an SSH session into the Mac shows readings for (`_logins`).
        seen = _seen_in(core.item_login(account))
        if seen is not None and seen.token == token:
            _note_login(store, account, seen)
    families = None
    if result.family_week_percent or result.family_week_resets_at:
        families = json.dumps(
            {
                "fetched_at": sample.fetched_at.isoformat(),
                "token": sample.token_fingerprint,
                "percent": result.family_week_percent,
                "resets": {
                    family: when.isoformat()
                    for family, when in result.family_week_resets_at.items()
                },
            }
        )
    store.set_ui_state(_FAMILY_KEY.format(slot=account.slot), families)


def _with_family_weeks(
    store: ContextStore, slot: int, sample: UsageSample, reading: ClaudeUsage, now: datetime
) -> ClaudeUsage:
    """``reading`` (built from ``sample``) with the family weeks recorded with that very
    sample (:data:`_FAMILY_KEY`); as it was when the row is another sample's, or unreadable.

    A family week whose reset has passed by ``now`` comes back without its figure, its reset
    time kept, as :func:`_without_reset_windows` empties a kept reading's: given back whole,
    a pick read the old figure for the cache's window after the reset, skipped the account
    as "its opus week is spent" and ranked it on it (review of #401, m2)."""
    raw = store.ui_state(_FAMILY_KEY.format(slot=slot))
    if not raw:
        return reading
    try:
        data = json.loads(raw)
        if (
            datetime.fromisoformat(data["fetched_at"]) != sample.fetched_at
            or data.get("token") != sample.token_fingerprint
        ):
            return reading
        percent = {str(family): float(value) for family, value in data["percent"].items()}
        resets = {
            str(family): datetime.fromisoformat(when) for family, when in data["resets"].items()
        }
    except (ValueError, TypeError, KeyError, AttributeError):
        return reading
    over = {family for family, when in resets.items() if when <= now}
    percent = {family: used for family, used in percent.items() if family not in over}
    return reading.model_copy(
        update={"family_week_percent": percent, "family_week_resets_at": resets}
    )


def _token_fingerprint(account: ClaudeAccount, now: datetime | None = None) -> str | None:
    """Which login a reading belongs to, the five-minute cache's key per agent and account:
    for Claude Code, the :func:`login_fingerprint` of the token :func:`usage` would send,
    ``None`` with none to send (no credentials, or, given ``now``, a token already expired
    at ``now``); for another agent whose usage leaves the machine (``network_usage``), the
    fingerprint its accounts slot answers (``AgentAccounts.login_fingerprint``). ``None``
    for an agent whose usage is read from its own home (Codex's), and for a pay-per-token
    slot (Amazon Ergo's, ``AgentAccounts.pays_per_use``), whose reading is a local scan:
    read on every call, it is never served from the cache.

    Read when the reading is recorded, a few milliseconds after the fetch sent it: a
    token swapped in between is a race no surface could act on.
    """
    accounts = core.kind(account.agent)
    if not accounts.network_usage:
        return None
    if accounts.pays_per_use(account):
        # An Amazon Ergo slot's reading is its spend, a scan of its own transcripts (each
        # file memoised by size and mtime) that sends no request: read every call. Kept,
        # the sample holds windows alone, so a cached read lost the dollars and a launch
        # pick passed the slot over as unread (EG2 review, finding 1).
        return None
    provided = core.provider_fingerprint(account)
    if provided is not None:
        return provided  # a Kimi-backed slot's key: no token, no expiry
    creds = core.credentials(account)
    if creds is not None:
        return None if now is not None and creds.expired(now) else _login_digest(creds)
    if accounts.legacy_slots:
        return None  # Claude Code's with no token to send
    return _slot_fingerprint(account)


def _slot_fingerprint(account: ClaudeAccount) -> str | None:
    """The fingerprint ``account``'s accounts slot answers (``login_fingerprint``); for one whose
    login is a Keychain item it names, through the Keychain memo the rows read it by
    (``core.item_login``), as Claude Code's token is read: asked afresh here, it was a second
    read of the item per usage read (r37 finding 7 of #113). ``None`` when the store would
    not say."""
    if core.has_stored_login(account):
        return core.item_login(account).token
    try:
        return core.kind(account.agent).login_fingerprint(account)
    except core.LoginUnreadable:
        return None


# --- usage in an SSH session into the Mac ------------------------------------------------------
#
# A reading is served only to the login that took it, by its token's fingerprint (schema v28),
# and the token is read from the Keychain. An asq in an SSH login into the Mac finds the
# Keychain locked and read nothing at all, though the Mac's own asq, beside it on the same
# store, kept every slot's reading fresh. So every process that CAN read a slot's login says
# which one it saw, in one row per slot (`_LOGIN_KEY`), and a process whose Keychain is locked
# serves the readings recorded for THAT login, marked as not its own (`recorded_elsewhere`).
# A login the Mac saw replace the last is the row's at once, so the last login's figure is
# never shown for it; a process that cannot read a slot never writes the row, nor a reading
# or a failure any other process is served (it sends no request: there is no token to send).

_LOGIN_KEY = "usage-login:{item}"
"""The ``ui_state`` row that says which login a Keychain item holds, as a process that could
read it saw last (:class:`SeenLogin`, :func:`_logins`). Keyed by the item, as the slot's agent
names it (``core.keychain_item``), never the slot: which item a slot number names depends on
the environment (the plain claude's is ``plain_environment``'s, and
``CLAUDE_SECURESTORAGE_CONFIG_DIR`` names another for every slot), so two processes with
different ones each said their own login in one slot row, and a locked one was served the
other's figure (review of #461, item 1)."""
LOGIN_NOTE_SECONDS = 60.0
"""How long a login this process said in a row goes unsaid again while it reads the same:
the Mac's asq looks at every slot on its two-second tick. Another login read is said at once."""
LOGIN_ROW_SECONDS = 10.0
"""How long a row read for a slot whose Keychain is locked here answers the next look without
the store: the SSH asq's two-second tick opened it twice where it had opened it once (review
of #461, item 3). A look at the store, never the Keychain, which is locked here: the row is
what a process that can read the item said, and changes whenever its read does."""
_NOTED: dict[tuple[str, str], tuple[str | None, float]] = {}
"""What this process last said in each row, by (store, row): the login and when
(``time.monotonic``). Keyed on the store too, as a test's home is another store each time."""
_ROWS: dict[tuple[str, str], tuple[SeenLogin | None, float]] = {}
"""The rows this process read for slots locked here, by (store, row), and when."""
_NOTED_LOCK = threading.Lock()


@dataclass(frozen=True)
class SeenLogin:
    """The login a Keychain item held when a process that could read it last looked: its
    token's fingerprint (:func:`_login_digest`; ``None``: no login stored), and when that
    token expires, which a locked process answers by as the Mac does (review of #461, item 2)."""

    token: str | None
    expires_at: datetime | None = None

    def expired(self, now: datetime) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def dump(self) -> str:
        expires = self.expires_at.isoformat() if self.expires_at is not None else None
        return json.dumps({"token": self.token, "expires_at": expires})

    @classmethod
    def load(cls, raw: str | None) -> SeenLogin | None:
        if not raw:
            return None
        try:
            data = json.loads(raw)
            token = data["token"]
            if token is not None and not isinstance(token, str):
                return None
            expires = data.get("expires_at")
            return cls(token=token, expires_at=datetime.fromisoformat(expires) if expires else None)
        except (ValueError, TypeError, KeyError, AttributeError):
            return None  # a row this version cannot read says nothing: nothing is served


def _seen_key(account: ClaudeAccount) -> str | None:
    """The row (:data:`_LOGIN_KEY`) of the Keychain item ``account``'s login is read from here,
    the one its agent's accounts slot names (``core.keychain_item``: Claude Code's
    ``core.keychain_service``); ``None`` for a slot whose login is in no item it names."""
    item = core.keychain_item(account)
    if item is None:
        return None
    return _LOGIN_KEY.format(item=f"{item}\t{core.keychain_account()}")


def _memo_key(account: ClaudeAccount, key: str | None = None) -> tuple[str, str] | None:
    """Where this process remembers ``account``'s row (``key``, :func:`_seen_key`'s), by store."""
    key = _seen_key(account) if key is None else key
    return None if key is None else (str(paths.db_path()), key)


def _seen_in(login: core.ItemLogin) -> SeenLogin | None:
    """The login ``login`` read as a row says it; ``None`` when the store would not say."""
    if login.unreadable is not None:
        return None
    return SeenLogin(token=login.token, expires_at=login.expires_at)


def _noted_lately(account: ClaudeAccount, token: str | None) -> bool:
    """Whether this process said ``token`` in ``account``'s row in the last
    :data:`LOGIN_NOTE_SECONDS`."""
    memo = _memo_key(account)
    if memo is None:
        return False
    with _NOTED_LOCK:
        noted = _NOTED.get(memo)
    return (
        noted is not None
        and noted[0] == token
        and 0 <= time.monotonic() - noted[1] < LOGIN_NOTE_SECONDS
    )


def _note_login(store: ContextStore, account: ClaudeAccount, seen: SeenLogin) -> None:
    """Say in ``account``'s row that it holds the login ``seen`` names, read here: written
    only when the row says another (or nothing), compared and set.

    Before a row naming a login this process did not say there is overwritten, the login is
    read again, fresh: this process's read is kept until something can have changed the item
    here (``core.forget_keychain_reads``), and the row can be a newer login another process
    has read since, which an older one written back would hide behind the last login's
    figure. What the fresh read says is written, if it still differs. A row that still says
    what this process said last is older than what it reads now, and is written without
    asking the Keychain again (AC4: one read per sign-in, not two). Noted as said only when
    the row ends up holding it: a write that lost the race to another login is looked at
    again next time (review of #461, item 4)."""
    key = _seen_key(account)
    memo = _memo_key(account, key)
    if key is None or memo is None:
        return  # its login is in no item it names: no row says it
    raw = store.ui_state(key)
    held = SeenLogin.load(raw)
    if held is not None and held.token != seen.token:
        with _NOTED_LOCK:
            said = _NOTED.get(memo)
        if said is None or said[0] != held.token:  # another process said it: maybe newer
            fresh = _seen_in(core.item_login(account, fresh=True))
            if fresh is None:
                return
            seen = fresh
    if (held is None or held.token != seen.token) and not store.replace_ui_state(
        key, raw, seen.dump()
    ):
        won = SeenLogin.load(store.ui_state(key))
        if won is None or won.token != seen.token:
            return
    with _NOTED_LOCK:
        _NOTED[memo] = (seen.token, time.monotonic())


@dataclass
class _Logins:
    """Which login each slot's readings are served for (:func:`_logins`): ``tokens``, slot →
    fingerprint, and ``borrowed``, the slots whose login this process did not read itself.
    Of the slots locked here, ``signed_out`` are those the row says hold no login, and
    ``expired`` those whose login it says has expired.

    Read from the Keychain at once; the rows (:data:`_LOGIN_KEY`) in the first store session
    the readings are looked up in (:meth:`settle`, from :func:`_recorded_usage`), so a read
    of the cache opens the store no more often than before."""

    now: datetime
    tokens: dict[int, str]
    seen: list[tuple[ClaudeAccount, SeenLogin]]
    """The logins read here and not said lately, each to be said in its row."""
    locked: list[ClaudeAccount]
    """The accounts whose Keychain is locked here, each to take its login from its row."""
    borrowed: set[int] = field(default_factory=set)
    signed_out: set[int] = field(default_factory=set)
    expired: set[int] = field(default_factory=set)
    stale: dict[int, str] = field(default_factory=dict)
    """Slot → fingerprint of a token read here that has expired: never served as live, but
    the last good reading it took is what the row shows while it is refreshed."""
    settled: bool = False

    @property
    def locked_slots(self) -> set[int]:
        return {account.slot for account in self.locked}

    def settle(self, store: ContextStore) -> None:
        """Say each login read here in its row, and take each locked slot's from its row."""
        if self.settled:
            return
        for account, seen in self.seen:
            _note_login(store, account, seen)
        rows = {}
        for account in self.locked:
            key = _seen_key(account)
            memo = _memo_key(account, key)
            if key is None or memo is None:
                continue  # never locked: `_logins` locks only a slot that names its item
            rows[account.slot] = held = SeenLogin.load(store.ui_state(key))
            with _NOTED_LOCK:
                _ROWS[memo] = (held, time.monotonic())
        self._take(rows)

    def settle_from_memory(self) -> bool:
        """Settle without the store when nothing is to be said and every locked slot's row
        was read in the last :data:`LOGIN_ROW_SECONDS`; whether it could."""
        if self.settled or self.seen:
            return self.settled
        rows: dict[int, SeenLogin | None] = {}
        moment = time.monotonic()
        with _NOTED_LOCK:
            for account in self.locked:
                memo = _memo_key(account)
                remembered = _ROWS.get(memo) if memo is not None else None
                if remembered is None or not 0 <= moment - remembered[1] < LOGIN_ROW_SECONDS:
                    return False
                rows[account.slot] = remembered[0]
        self._take(rows)
        return True

    def _take(self, rows: Mapping[int, SeenLogin | None]) -> None:
        self.settled = True
        for slot, held in rows.items():
            if held is None:
                continue
            if held.token is None:
                self.signed_out.add(slot)
            elif held.expired(self.now):
                self.expired.add(slot)
            else:
                self.tokens[slot] = held.token
                self.borrowed.add(slot)


def _logins(accounts: Sequence[ClaudeAccount], now: datetime, *, say: bool = True) -> _Logins:
    """Which login each account's readings are served for, and which this process did not
    read itself.

    Read here, the token's fingerprint (none for a token expired at ``now``, as
    :func:`_token_fingerprint` says), and, with ``say``, the item's row (:data:`_LOGIN_KEY`)
    made to say so for the processes that cannot read it, no login stored included. Where
    this process's Keychain is LOCKED, the login that row names: the readings another
    process recorded for it are this process's to show, marked
    (:attr:`ClaudeUsage.recorded_elsewhere`); a row naming no login is a slot signed out,
    and one whose login has expired a slot whose token has (:func:`signed_in_slots`).
    Never the login the newest reading was taken with: a slot the Mac saw signed into
    another login, before any reading of that one, would show the last login's figure. No
    row, or a Keychain that would not say for another reason (refused, no answer): nothing
    is served, as before. A store that cannot be opened costs the locked slots their
    readings, and nothing else. The rows are read and written when :meth:`_Logins.settle`
    is; only where a Keychain keeps the logins (macOS), the one place one can be locked.
    """
    tokens: dict[int, str] = {}
    stale: dict[int, str] = {}
    seen: list[tuple[ClaudeAccount, SeenLogin]] = []
    locked: list[ClaudeAccount] = []
    say = say and core.keychain_platform()
    for account in accounts:
        if not core.has_stored_login(account) or core.provider_fingerprint(account) is not None:
            # A login in no Keychain item its agent names (Codex's is a file): never locked
            # here nor said in a row, and its readings are served for the fingerprint its
            # accounts slot gives (`_token_fingerprint`; none for one read off its own home,
            # never cached).
            token = _token_fingerprint(account, now)
            if token is not None:
                tokens[account.slot] = token
            continue
        # The item its accounts slot names (`core.keychain_item`), read as the agent reads it:
        # Claude Code's token and expiry, another agent's `login_fingerprint`.
        login = core.item_login(account)
        if login.problem == "locked":
            locked.append(account)
            continue
        read = _seen_in(login)
        if read is None:
            continue
        if say and not _noted_lately(account, read.token):
            seen.append((account, read))
        if read.token is None or not core.kind(account.agent).network_usage:
            continue  # no login; or readings off its own home, never served from the cache
        if not read.expired(now):
            tokens[account.slot] = read.token
        else:
            stale[account.slot] = read.token
    return _Logins(now=now, tokens=tokens, seen=seen, locked=locked, stale=stale)


def _settled(logins: _Logins, store: ContextStore | None = None) -> _Logins:
    """``logins``, settled in ``store`` when the caller has one open, else from memory when it
    can be (:meth:`_Logins.settle_from_memory`), else in a store session of its own when it
    has a row to read or write. Best effort: a store that cannot be opened, or read, leaves
    it as it is."""
    if logins.settled:
        return logins
    if store is not None:
        with contextlib.suppress(sqlite3.Error):
            logins.settle(store)
        return logins
    if logins.settle_from_memory():
        return logins
    if logins.seen or logins.locked:
        with contextlib.suppress(sqlite3.Error), store_session() as store:
            logins.settle(store)
    return logins


def _signed_logins(
    accounts: Sequence[ClaudeAccount],
    *,
    now: datetime | None = None,
    say: bool = False,
    store: ContextStore | None = None,
) -> tuple[set[int], _Logins]:
    """:func:`signed_in_slots`, and the logins it was read from (in ``store``, if given).

    An account no login was ever recorded in (no identity in its ``.claude.json``) is not
    read: ``core.signed_in`` reads nothing for it, and the answer is no either way, where
    reading it cost a hook's or a pick's cold look one ``security`` process each (review of
    #461, nit 2). The usage cache still reads every account it is given, as before."""
    recorded = [account for account in accounts if core.identity(account) is not None]
    logins = _settled(_logins(recorded, now or _now(), say=say), store)
    signed = {
        account.slot
        for account in accounts
        if account.slot not in logins.signed_out and core.signed_in(account)
    }
    return signed, logins


def signed_in_slots(
    accounts: Sequence[ClaudeAccount], *, now: datetime | None = None, say: bool = False
) -> set[int]:
    """The slots of ``accounts`` that are signed in (``core.signed_in``), as every surface
    weighs them: the Accounts page and ``accounts`` commands, the status line, a pick, doctor.

    A slot whose Keychain is locked here reads signed in (its login is unreadable, not
    gone) unless a process that could read it last saw no login there (:func:`_logins`):
    over SSH, a ``/logout`` on the Mac is a logout here too, so no surface shows the last
    login's figure for it nor picks it. ``say`` also says, for the processes that cannot
    read them, the logins read here, a signed-out one included: the overview's look at
    every slot does (:func:`describe_all`); a hook's or a pick's look opens no store for it
    (review of #461, item 3)."""
    return _signed_logins(accounts, now=now, say=say)[0]


def signed_in_keys(
    accounts: Sequence[ClaudeAccount], *, now: datetime | None = None, say: bool = False
) -> set[AccountKey]:
    """:func:`signed_in_slots` by agent and number: each account by its own login. A set of
    numbers read an account signed in where another agent's account in its number was
    (#106). One read, as :func:`signed_in_slots`, where no two accounts share a number."""
    signed: set[AccountKey] = set()
    for batch in _apart(accounts):
        slots = signed_in_slots(batch, now=now, say=say)
        signed |= {account_key(account) for account in batch if account.slot in slots}
    return signed


def is_signed_in(account: ClaudeAccount) -> bool:
    """:func:`signed_in_slots` for one account."""
    return account.slot in signed_in_slots([account])


VIA_THE_MAC = "via the Mac's rlx"
"""What a reading this process did not take says beside its age (:func:`describe_via`)."""

NO_SESSION_LIMIT = "no 5h limit"
"""The session cell of a plan with no five-hour window (``ClaudeUsage.weekly_only``: a Claude
Max plan with a weekly limit alone, a Codex business plan), in ``accounts usage``, ``accounts
list --usage`` and the Accounts page: a plan without the limit, never one unread (``—``),
a problem (``!``) or 0 %. Eleven cells, inside the page's sixteen."""


def describe_via(reading: ClaudeUsage, *, now: datetime | None = None) -> str | None:
    """``via the Mac's asq · 2m ago``: a reading another process recorded, served here because
    this process's Keychain is locked (:func:`_logins`); ``None`` for one taken here."""
    if not reading.recorded_elsewhere or reading.fetched_at is None:
        return None
    return f"{VIA_THE_MAC} · {describe_age(reading.fetched_at, now=now)}"


def locked_reason() -> str:
    """Why a reading here is another process's: ``the login Keychain is locked in this SSH
    session`` (:func:`_keychain_cause`'s words for it)."""
    return _keychain_cause("locked")[1] or core.KEYCHAIN_LOCKED_REASON


_LOCKED_HERE = frozenset({UsageCause.keychain_locked, UsageCause.keychain_locked_ssh})


def locked_here(reading: ClaudeUsage) -> bool:
    """Whether ``reading`` says less than the store holds because THIS process's Keychain is
    locked: nothing to show, or a kept figure, for that reason. What it would put in
    ``fleet.json`` is not the fleet's (:func:`write_statusline_fleet`)."""
    return reading.cause in _LOCKED_HERE or (
        reading.available and reading.last_failed_cause in _LOCKED_HERE
    )


def usage_trend(
    slot: int,
    latest: ClaudeUsage,
    *,
    now: datetime | None = None,
    store: ContextStore | None = None,
    history: bool = True,
) -> UsageTrend | None:
    """Where the five-hour window is heading, from this window's readings.

    Rates the latest reading against the OLDEST reading of the same window
    (a ``resets_at`` within :data:`RESET_JITTER` of the latest one's) within
    :data:`TREND_WINDOW`. Readings from before the
    window reset are not a trend — the percentage fell to zero at the reset —
    so they are excluded by the reset time rather than by age. ``None`` when
    there is no usable reading at all; a trend with ``per_hour=None`` when
    there is only the latest one, or the span is under :data:`TREND_MINIMUM`.

    ``history=False`` reads no history: the account's readings are never kept (a Codex
    account's: :func:`_recorded`), so the ones in its number are another account's (#106).
    """
    if not latest.available or latest.session_percent is None:
        return None
    if not history:
        return UsageTrend(percent=latest.session_percent, resets_at=latest.session_resets_at)
    moment = latest.fetched_at or now or _now()
    try:
        if store is not None:  # the caller's open handle (the page's tick, one open for all)
            samples = store.usage_samples(slot, since=moment - TREND_WINDOW)
        else:
            with store_session() as opened:
                samples = opened.usage_samples(slot, since=moment - TREND_WINDOW)
    except sqlite3.Error:
        samples = []
    same_window = [
        s
        for s in samples
        if s.session_percent is not None
        and _same_window(s.session_resets_at, latest.session_resets_at)
        and s.fetched_at < moment
    ]
    trend = UsageTrend(percent=latest.session_percent, resets_at=latest.session_resets_at)
    if not same_window:
        return trend
    oldest = same_window[0]
    span = moment - oldest.fetched_at
    if span < TREND_MINIMUM or oldest.session_percent is None:
        return trend
    hours = span.total_seconds() / 3600
    per_hour = (latest.session_percent - oldest.session_percent) / hours
    minutes_to_limit: float | None = None
    if per_hour > 0:
        minutes_to_limit = (100.0 - latest.session_percent) / per_hour * 60
    return trend.model_copy(
        update={
            "per_hour": per_hour,
            "minutes_to_limit": minutes_to_limit,
            "span_minutes": span.total_seconds() / 60,
        }
    )


def describe_trend(trend: UsageTrend | None) -> str:
    """``≈ 40 min to the limit`` / ``≈ 2 h to the limit`` / ``flat`` — or ``""``."""
    if trend is None or trend.per_hour is None:
        return ""
    if trend.minutes_to_limit is None:
        # No limit to project: the window is not filling. A negative rate is a
        # window EMPTYING (another session ended, or just after a reset), which
        # "flat" beside a falling percentage misdescribed (third round).
        return "falling" if trend.per_hour < 0 else "flat"
    minutes = trend.minutes_to_limit
    if trend.resets_at is not None:
        # A window that resets before it fills is not going to fill.
        until_reset = (trend.resets_at - (_now())).total_seconds() / 60
        if 0 < until_reset < minutes:
            return "resets before the limit"
    if minutes < 60:
        return f"≈ {max(1, round(minutes))} min to the limit"
    return f"≈ {minutes / 60:.1f} h to the limit"


# --- backing off a rate-limited read (F1 of #400) ----------------------------------------------
#
# A 429 (or a 503 that says when to come back) is the endpoint asking this
# account's reads to stop for a while. They used to keep coming: the wait was
# dropped with the headers, failures were remembered only in the process that
# saw them, and `--refresh` skipped even that, so a script, a manager's loop or
# a few terminals kept the account rate-limited. Now the wait is recorded per
# slot in the store (a `ui_state` row, so no schema step), and `read_usage` —
# the one fetcher every surface reads through — sends nothing for a slot before
# it ends, whichever process asks, forced or not. The wait is the endpoint's
# `Retry-After`, or, when it gave none, an exponential default that doubles
# with each 429 in a row and starts over after a good read. A gated read is
# answered with the reason and the moment the wait ends; the cache then shows
# the last good reading beside it (`cached_usage`), and a headroom pick decides
# by it only while it is fresh (`headroom_choice`).

RETRY_AFTER_MAX_SECONDS = core.RETRY_AFTER_MAX_SECONDS
"""The longest ``Retry-After`` honoured: a header asking for days is a broken header."""
USAGE_BACKOFF_FIRST_SECONDS = 60.0
"""The wait after a 429 that named none: one minute, doubled for each 429 in a row."""
USAGE_BACKOFF_MAX_SECONDS = 1800.0
"""Where the doubling stops: half an hour."""
_BACKOFF_KEY = "usage-backoff:{slot}"
"""The ``ui_state`` row a slot's wait is recorded in."""


@dataclass(frozen=True)
class UsageBackoff:
    """One slot's recorded wait: no usage request before ``until``.

    ``attempts`` counts the 429s in a row that led here (the exponential default's
    exponent); ``since`` is when the latest came back. ``token`` is whose wait it is
    (:func:`_login_key`): a wait is the login's, not the slot's, so a slot signed into
    another login since is not held to it (review of #408, N3), and a token refresh or a
    *Log in again* to the same account is (m1). ``raw`` is the row as read, for the
    compare-and-set that clears or replaces it (N2).
    """

    slot: int
    until: datetime
    attempts: int
    since: datetime
    token: str | None = None
    raw: str | None = field(default=None, compare=False)

    def active(self, now: datetime) -> bool:
        return self.until > now

    def holds(self, token: str | None) -> bool:
        """Whether this wait is the login ``token`` (:func:`_login_key`) names."""
        return self.token == token

    @property
    def reason(self) -> str:
        return backoff_reason(self.until)

    def reading(self, now: datetime) -> ClaudeUsage:
        """What a read of this slot answers while the wait runs: nothing, and why."""
        # Stamped with when the 429 came back, not ``now``: a gated read sends nothing, and
        # "last try failed just now" said a try was made (review of #408, N1).
        return unreadable_usage(
            UsageCause.rate_limited,
            self.reason,
            slot=self.slot,
            rate_limited=True,
            rate_limited_until=self.until,
            fetched_at=min(self.since, now),
        )

    def dump(self) -> str:
        return json.dumps(
            {
                "until": self.until.isoformat(),
                "attempts": self.attempts,
                "since": self.since.isoformat(),
                "token": self.token,
            }
        )

    @classmethod
    def load(cls, slot: int, raw: str | None) -> UsageBackoff | None:
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return cls(
                slot=slot,
                until=datetime.fromisoformat(data["until"]),
                attempts=int(data.get("attempts", 1)),
                since=datetime.fromisoformat(data["since"]),
                token=data.get("token"),
                raw=raw,
            )
        except (ValueError, TypeError, KeyError):
            return None  # a row this version cannot read waits for nothing


def _login_key(account: ClaudeAccount, now: datetime) -> str | None:
    """Whose wait a slot is held to: the account signed into it, by the uuid and email its
    ``.claude.json`` records, which a token refresh and a *Log in again* to the same account
    keep; the token's fingerprint when the file names no login.

    Keyed to the token alone, every OAuth refresh and every *Log in again* lifted the wait,
    restarted the doubling and sent a request at once, while the row said logging in again
    does not clear it (review of #408, m1). Another account signed into the slot is still
    not held to the last one's wait (N3).
    """
    who = core.identity(account)
    if who is not None:
        key = f"login:{who.account_uuid or ''}:{who.email}"
        if core.kind(account.agent).profile is not None:
            # A name rlx keeps for display alone (Kimi Code's /me, decision 104) reaches the
            # store as its digest, never as itself.
            return "login:" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        return key
    return _token_fingerprint(account, now)


def rate_limited_until_text(until: datetime | None) -> str:
    """``rate-limited until 14:32`` (local time), or ``rate-limited`` with no time known."""
    if until is None:
        return "rate-limited"
    return f"rate-limited until {until.astimezone().strftime('%H:%M')}"


def backoff_reason(until: datetime) -> str:
    """``rate-limited until 14:32 — logging in again does not clear it``."""
    return f"{rate_limited_until_text(until)} — logging in again does not clear it"


def _next_backoff(
    slot: int,
    reading: ClaudeUsage,
    before: UsageBackoff | None,
    now: datetime,
    token: str | None = None,
) -> UsageBackoff:
    """The wait a rate-limited answer starts: its ``Retry-After`` (already turned into
    ``rate_limited_until`` by :func:`usage`), else the doubling default. A 429 long after
    the last wait ended, or for another login, starts the doubling over."""
    attempts = 1
    if (
        before is not None
        and before.holds(token)
        and before.until > now - timedelta(seconds=USAGE_BACKOFF_MAX_SECONDS)
    ):
        attempts = before.attempts + 1
    until = reading.rate_limited_until
    if until is None or until <= now:
        seconds = min(
            USAGE_BACKOFF_MAX_SECONDS, USAGE_BACKOFF_FIRST_SECONDS * 2 ** min(attempts - 1, 16)
        )
        until = now + timedelta(seconds=seconds)
    return UsageBackoff(slot=slot, until=until, attempts=attempts, since=now, token=token)


def _record_backoff(store: ContextStore, held: UsageBackoff, seen: UsageBackoff | None) -> None:
    """Write ``held`` unless the row changed since ``seen`` was read and now holds a longer
    wait for the same login: a stale write never shortens a newer wait (review of #408, N2).

    A row this version cannot read (another version's shape, a truncated write) is replaced:
    compared as absent, it was never, and that slot was asked on every read (n1). Replaced as
    it was just read, never blindly: a valid, longer wait another process wrote meanwhile
    stands (review of #401, n1)."""
    key = _BACKOFF_KEY.format(slot=held.slot)
    expected = seen.raw if seen is not None else None
    if store.replace_ui_state(key, expected, held.dump()):
        return
    raw = store.ui_state(key)
    current = UsageBackoff.load(held.slot, raw)
    if current is None:
        store.replace_ui_state(key, raw, held.dump())
        return
    if current.holds(held.token) and current.until >= held.until:
        return  # another process recorded a wait at least as long: keep it
    store.replace_ui_state(key, current.raw, held.dump())


def _read_backoffs(store: ContextStore, slots: Iterable[int]) -> dict[int, UsageBackoff]:
    found: dict[int, UsageBackoff] = {}
    for slot in slots:
        held = UsageBackoff.load(slot, store.ui_state(_BACKOFF_KEY.format(slot=slot)))
        if held is not None:
            found[slot] = held
    return found


def usage_backoffs(
    accounts: Sequence[ClaudeAccount], *, now: datetime | None = None
) -> dict[int, UsageBackoff]:
    """The waits still running for ``accounts``, by slot: doctor's line, and a test's look.
    A store that cannot be opened reads as none.

    Whose login a slot holds is read only for a slot with a wait recorded: on macOS that read
    can be the Keychain, once per slot on every doctor run (review of #408, n2)."""
    moment = now or _now()
    try:
        with store_session() as store:
            held = _read_backoffs(store, [account.slot for account in accounts])
    except sqlite3.Error:
        return {}
    logins = {
        account.slot: _login_key(account, moment) for account in accounts if account.slot in held
    }
    return {
        slot: backoff
        for slot, backoff in held.items()
        if backoff.active(moment) and backoff.holds(logins.get(slot))
    }


# --- a stale token, refreshed quietly ----------------------------------------------------------
#
# An access token lasts hours, and only its agent renews it: Claude Code on the account's
# next session. An account no agent ran on lately read as signed out, and its row offered
# Log in, though nothing was wrong with it (the owner pressed Log in and landed in a session
# with nothing to do). So a read that finds the token expired, or refused (a 401), has the
# agent refresh it and reads again; failing that, once more after
# TOKEN_REFRESH_RETRY_SECONDS; and only then answers as before, a log-in needed. In between
# the row shows the last good reading, aged (`_with_last_good`), never "signed out".
#
# The agent's, never ours: what it runs is its accounts slot's `refresh_args` (Claude Code's
# `mcp get`, measured in `core.claude_accounts`), and an agent that declares none (Codex,
# which renews its own `auth.json`) keeps its stale reading, as before this existed.
#
# At most one refresh runs per account, whichever process reads: a slot's row
# (`_TOKEN_REFRESH_KEY`), claimed compare-and-set, says it runs, waits for its retry, or
# gave up — for the token it is about (`_stale_login`: the stale reading's own key, or the
# slot's `login_fingerprint` for an agent whose readings have none), so the next token the
# agent writes starts afresh.

TOKEN_REFRESH_TIMEOUT_SECONDS = 60.0
"""How long a refresh may run: Claude Code's own token request gives up at 30 s."""
TOKEN_REFRESH_RETRY_SECONDS = 60.0
"""How long after a refresh that did not take the one retry is due."""
TOKEN_REFRESH_TRIES = 2
"""A refresh and its one retry; then a log-in is needed."""
_TOKEN_REFRESH_KEY = "usage-token-refresh:{slot}"
"""The ``ui_state`` row a slot's refresh is recorded in (:class:`TokenRefresh`)."""
_STALE_TOKEN = frozenset({UsageCause.token_expired, UsageCause.token_rejected})
_TOKEN_STATES = _STALE_TOKEN | {UsageCause.token_refreshing}
"""What a read can say of a token on its way to a refresh: what a pick never remembers."""

RefreshPhase = Literal["running", "waiting", "failed"]


@dataclass(frozen=True)
class TokenRefresh:
    """One slot's quiet refresh, for the stale ``token`` (:func:`_login_digest`) it is about.

    ``running``: a process is refreshing it, until ``until`` (the claim lapses then: a process
    that died holding it does not hold the slot); ``waiting``: ``tries`` did not take, and the
    retry is due at ``until``; ``failed``: neither did, a log-in is needed. ``raw`` is the row
    as read, for the compare-and-set that claims or settles it.
    """

    slot: int
    token: str
    phase: RefreshPhase
    tries: int
    until: datetime | None = None
    raw: str | None = field(default=None, compare=False)

    def dump(self) -> str:
        until = self.until.isoformat() if self.until is not None else None
        return json.dumps(
            {"token": self.token, "phase": self.phase, "tries": self.tries, "until": until}
        )

    @classmethod
    def load(cls, slot: int, raw: str | None) -> TokenRefresh | None:
        if not raw:
            return None
        try:
            data = json.loads(raw)
            phase = data["phase"]
            if phase not in ("running", "waiting", "failed") or not isinstance(data["token"], str):
                return None
            until = data.get("until")
            return cls(
                slot=slot,
                token=data["token"],
                phase=phase,
                tries=int(data["tries"]),
                until=datetime.fromisoformat(until) if until else None,
                raw=raw,
            )
        except (ValueError, TypeError, KeyError):
            return None  # a row this version cannot read is no refresh: one is started


def _refresh_turn(held: TokenRefresh | None, token: str, now: datetime) -> int | None:
    """Which try a read that found ``token`` stale starts now (1, or the retry), or ``None``
    when it starts none: one runs, the retry is not due, or both were made."""
    if held is None or held.token != token:
        return 1
    if held.phase == "failed" or held.until is None or held.until > now:
        return None
    if held.tries >= TOKEN_REFRESH_TRIES:  # a run that died holding the retry's claim
        return None
    return held.tries + 1


def _forget_failed_refresh(store: ContextStore, account: ClaudeAccount) -> None:
    """A login that reads again after its refresh was given up on is due one the next time it is
    stale: an agent whose renewal keeps its fingerprint (opencode's) had none ever again."""
    if not core.kind(account.agent).refresh_args():
        return
    key = _TOKEN_REFRESH_KEY.format(slot=account.slot)
    held = TokenRefresh.load(account.slot, store.ui_state(key))
    if held is not None and held.phase == "failed":
        store.replace_ui_state(key, held.raw, None)


def _refreshing_usage(
    stale: ClaudeUsage, account: ClaudeAccount, retry_at: datetime | None
) -> ClaudeUsage:
    """What a read answers while a stale token is being refreshed: no live reading, and not a
    log-in either (``needs_login`` False), so the row shows its last good reading, aged. The
    agent that refreshes it is named, in the reason (``Claude Code is refreshing it``) and in
    the fix (:func:`_refreshing`)."""
    said = stale.reason or _EXPIRED
    agent = core.agent_label(account.agent)
    slot = account.slot
    if retry_at is None:
        reason = f"{said} — {agent} is refreshing it"
    else:
        reason = (
            f"{said} — {agent}'s refresh did not take, once more at "
            f"{retry_at.astimezone().strftime('%H:%M')}"
        )
    return unreadable_usage(
        UsageCause.token_refreshing,
        reason,
        slot=slot,
        agent=account.agent,
        refresh_retry_at=retry_at,
    )


def _token_refresh_command(agent: str) -> list[str] | None:
    """What :func:`_run_token_refresh` runs on a slot of ``agent``: its binary and the
    arguments its accounts slot declares (``AgentAccounts.refresh_args``, Claude Code's
    ``core.TOKEN_REFRESH_ARGS``). ``None`` for an agent that declares none (Codex's), is
    not installed here or is none that rlx starts (``core.agents.too_old``): no refresh is
    tried then, and a stale token answers as it always did. The slot is asked first, so an
    agent with no refresh looks for no binary."""
    args = core.kind(agent).refresh_args()
    if not args:
        return None
    found = install(agent)
    if not found.installed or found.binary is None or found.too_old is not None:
        return None
    return [found.binary, *args]


def _run_token_refresh(account: ClaudeAccount, command: Sequence[str]) -> bool:
    """Run the agent's own headless refresh, ``command`` (:func:`_token_refresh_command`), on
    ``account`` and wait for it: whether it ran. Whether it WORKED is the login's to say,
    read again after.

    In the environment a session on the account runs with (:func:`session_env`), so it is
    that account's login it refreshes, from its own directory; no terminal, nothing on
    stdin, its output dropped. Registered in ``core.spawn.SEAMS`` as excluded.
    """
    try:
        start, env = by_hand(account, command, folder=account.config_dir)
        subprocess.run(  # argv, never a shell
            start.argv,
            env=env,
            cwd=start.folder or (account.config_dir if account.config_dir.is_dir() else None),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TOKEN_REFRESH_TIMEOUT_SECONDS,
            check=False,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired:
        return True  # it ran: the login read next says whether it took
    except (OSError, ValueError):
        return False
    return True


RefreshRows = dict[int, tuple[str, str | None]]
"""What :func:`_refresh_stale` leaves to write: slot → (its claim, what its row becomes)."""


def _stale_login(account: ClaudeAccount) -> str | None:
    """The login a stale reading of ``account`` belongs to, which its quiet refresh is claimed
    for (:func:`_refresh_stale`): as the reading's own cache key reads it
    (:func:`_token_fingerprint`), for Claude Code the token it was read with, through the
    Keychain read this process kept (``core.forget_keychain_reads``: no second read of the
    item per round). For an agent whose usage is read off its own home (``network_usage``
    False), whose readings have no cache key, the fingerprint its accounts slot answers
    (``login_fingerprint``), so its ``refresh_args`` run as a request-reading agent's do.
    ``None`` when no login is stored or the store would not say: no claim then, and nothing
    is run."""
    token = _token_fingerprint(account)
    if token is not None or core.kind(account.agent).network_usage:
        return token
    return _slot_fingerprint(account)


def _refresh_stale(
    accounts: Sequence[ClaudeAccount],
    readings: dict[int, ClaudeUsage],
    *,
    now: datetime | None,
    fetch: Fetch | None,
    start: bool = True,
) -> RefreshRows:
    """Have each of ``accounts``' agent refresh its stale token and read it again, in place in
    ``readings``: an answer is then recorded as any other, and the rows returned are written,
    in :func:`read_usage`'s one session after the round.

    Per slot, by its row (:class:`TokenRefresh`), claimed compare-and-set in one store
    session for the login the stale reading belongs to (:func:`_stale_login`): the first
    read of a stale token runs the refresh; a read while it runs, or before its retry is
    due, starts none and answers :func:`_refreshing_usage`; the first read at or after it
    runs the retry; after that, the stale reading as before. The refreshes run at once, one
    thread each. A slot whose agent declares no refresh (``AgentAccounts.refresh_args``),
    or is not installed here, keeps its reading, as before this existed; with none to run,
    or no store to claim in, no store is opened for it.

    ``start=False``, for a reader that cannot wait (a headroom pick): none is started or
    waited for. A refresh running, or waiting for its retry, is answered as for any read
    meanwhile; a token none is about, or whose retry is due, keeps its stale reading, which
    the pick skips as it did before this existed, and the next reader that can wait starts it.
    """
    refreshed = [account for account in accounts if core.kind(account.agent).refresh_args()]
    commands: dict[str, list[str]] = {}
    if start:
        for agent in dict.fromkeys(account.agent for account in refreshed):
            command = _token_refresh_command(agent)
            if command is not None:
                commands[agent] = command
        refreshed = [account for account in refreshed if account.agent in commands]
    if not refreshed:
        return {}
    moment = now or _now()
    tokens: dict[int, str] = {}
    for account in refreshed:
        token = _stale_login(account)
        if token is not None:
            tokens[account.slot] = token
    claimed: dict[int, tuple[TokenRefresh | None, TokenRefresh]] = {}
    try:
        with store_session() as store:
            for account in refreshed:
                token = tokens.get(account.slot)
                if token is None:
                    continue
                key = _TOKEN_REFRESH_KEY.format(slot=account.slot)
                held = TokenRefresh.load(account.slot, store.ui_state(key))
                turn = _refresh_turn(held, token, moment) if start else None
                if turn is not None:
                    claim = TokenRefresh(
                        slot=account.slot,
                        token=token,
                        phase="running",
                        tries=turn,
                        until=moment + timedelta(seconds=TOKEN_REFRESH_TIMEOUT_SECONDS + 30),
                    )
                    expected = held.raw if held is not None else None
                    if store.replace_ui_state(key, expected, claim.dump()):
                        claimed[account.slot] = (held, claim)
                        continue
                    held = TokenRefresh.load(account.slot, store.ui_state(key))  # lost the race
                if held is None or held.token != token or held.phase == "failed":
                    continue  # given up on this token: the stale reading stands
                if held.until is None or held.until <= moment:
                    continue  # a claim that lapsed with no try left: as if given up
                retry = held.until if held.phase == "waiting" else None
                readings[account.slot] = _refreshing_usage(readings[account.slot], account, retry)
    except sqlite3.Error:
        return {}
    running = [account for account in refreshed if account.slot in claimed]
    if not running or not commands:
        return {}

    def _refresh(account: ClaudeAccount) -> ClaudeUsage | None:
        if not _run_token_refresh(account, commands[account.agent]):
            return None
        return usage(account, now=now, fetch=fetch, fresh=True)

    again: dict[int, ClaudeUsage | None] = {}
    with ThreadPoolExecutor(max_workers=min(HEADROOM_WORKERS, len(running))) as pool:
        futures = {pool.submit(_refresh, account): account.slot for account in running}
        for future, slot in futures.items():
            try:
                again[slot] = future.result()
            except Exception as exc:  # one account's failure must not cost the rest
                again[slot] = unreadable_usage(
                    UsageCause.read_failed,
                    f"usage read failed ({type(exc).__name__})",
                    slot=slot,
                )
    after = now or _now()
    rows: RefreshRows = {}
    for account in running:
        slot = account.slot
        before, claim = claimed[slot]
        reading = again[slot]
        if reading is None:  # nothing ran: the row goes back as it was, the reading stands
            rows[slot] = (claim.dump(), before.raw if before is not None else None)
            continue
        if reading.cause in _STALE_TOKEN and claim.tries < TOKEN_REFRESH_TRIES:
            retry_at = after + timedelta(seconds=TOKEN_REFRESH_RETRY_SECONDS)
            rows[slot] = (claim.dump(), replace(claim, phase="waiting", until=retry_at).dump())
            reading = _refreshing_usage(reading, account, retry_at)
        elif reading.cause in _STALE_TOKEN:
            rows[slot] = (claim.dump(), replace(claim, phase="failed", until=None).dump())
        else:  # it took (or the token is fine and the endpoint is not): nothing to wait for
            rows[slot] = (claim.dump(), None)
        readings[slot] = reading
    return rows


def read_usage(
    accounts: Sequence[ClaudeAccount],
    *,
    now: datetime | None = None,
    fetch: Fetch | None = None,
    refresh: bool = True,
) -> dict[int, ClaudeUsage]:
    """Every account's reading, RECORDED, read concurrently: one round trip, not one per account.

    The one fetcher behind every usage surface — a hand-over's pick and
    ``doctor --live`` call it directly, everything else through
    :func:`cached_usage` (review of #205, finding 11): four accounts and a slow
    endpoint cost one ``core.USAGE_TIMEOUT_SECONDS``, not four. A reader that raises
    costs its own slot a reading, never the others'.

    The threads only fetch; every answered reading is then recorded in ONE
    store session, after the round. Recorded by each thread, a headroom pick —
    every launch under ``pick = "headroom"``, every hand-over — was up to four
    concurrent writers on ``context.db``'s one write lock, on the launch path
    (review of #205, fourth round). Best effort, as :func:`sample_usage` is: a
    store that cannot be opened costs the history, never the readings.

    A slot the endpoint asked to wait (:class:`UsageBackoff`, F1 of #400) is not
    asked before the wait ends — whoever reads, forced or not — and is answered
    with the reason and ``rate_limited_until``. A rate-limited answer records the
    wait, a good one clears it, in that same store session.

    A token found expired or refused (a 401), on an enabled account, is Claude Code's to
    refresh, and is read again after (:func:`_refresh_stale`): a log-in is asked for only
    once that and its retry, a minute on, did not take. ``refresh=False`` is a headroom
    pick's, which a launch, a spawn or a hand-over waits on: no refresh is started or waited
    for, and a stale token's reading stands for that read (``start`` there).

    A slot whose Keychain is locked here, and whose token the Mac's asq saw has expired
    since (:class:`SeenLogin`), is answered as the Mac answers it: the token has expired,
    a log-in is needed (review of #461, item 2).
    """
    if not accounts:
        return {}
    moment = now or _now()
    readings: dict[int, ClaudeUsage] = {}
    backoffs: dict[int, UsageBackoff] = {}
    rows: dict[int, SeenLogin] = {}
    with contextlib.suppress(sqlite3.Error), store_session() as store:
        backoffs = _read_backoffs(store, [account.slot for account in accounts])
        if core.keychain_platform():
            for account in accounts:
                key = _seen_key(account)
                if key is None:
                    continue  # its login is in no Keychain item its agent names: no row
                if (row := SeenLogin.load(store.ui_state(key))) is not None:
                    rows[account.slot] = row
    logins: dict[int, str | None] = {}

    def _login_of(account: ClaudeAccount) -> str | None:
        """:func:`_login_key`, read once per slot, and only for a slot a wait concerns. A name
        of its own: the call-graph guards resolve a call by its name, and ``login`` is the
        accounts command's (``tests/test_config_writes_stay_in_the_cli.py``)."""
        if account.slot not in logins:
            logins[account.slot] = _login_key(account, moment)
        return logins[account.slot]

    asked: list[ClaudeAccount] = []
    for account in accounts:
        held = backoffs.get(account.slot)
        if held is not None and held.active(moment) and held.holds(_login_of(account)):
            readings[account.slot] = held.reading(moment)
        else:
            asked.append(account)
    if asked:
        with ThreadPoolExecutor(max_workers=min(HEADROOM_WORKERS, len(asked))) as pool:
            futures = {
                pool.submit(usage, account, now=now, fetch=fetch): account.slot for account in asked
            }
            for future, slot in futures.items():
                try:
                    readings[slot] = future.result()
                except Exception as exc:  # one account's failure must not cost the rest
                    readings[slot] = unreadable_usage(
                        UsageCause.read_failed,
                        f"usage read failed ({type(exc).__name__})",
                        slot=slot,
                    )
    stale = [
        account
        for account in asked
        if readings[account.slot].cause in _STALE_TOKEN and not account.disabled
    ]
    settled: RefreshRows = {}
    if stale:  # before the locked slots' answer below, which no refresh here can change
        settled = _refresh_stale(stale, readings, now=now, fetch=fetch, start=refresh)
    for account in asked:
        seen = rows.get(account.slot)
        if (
            readings[account.slot].cause in _LOCKED_HERE
            and seen is not None
            and seen.token is not None
            and seen.expired(moment)
        ):
            readings[account.slot] = unreadable_usage(
                UsageCause.token_expired,
                _EXPIRED,
                slot=account.slot,
                agent=account.agent,
                needs_login=True,
            )
    answered = [
        account for account in asked if readings[account.slot].available and _recorded(account)
    ]
    cleared = [account.slot for account in answered if account.slot in backoffs]
    started = {
        account.slot: _next_backoff(
            account.slot,
            readings[account.slot],
            backoffs.get(account.slot),
            moment,
            _login_of(account),
        )
        for account in asked
        if readings[account.slot].rate_limited
    }
    for slot, held in started.items():
        readings[slot] = held.reading(moment)
    # A provider-backed slot (Kimi's, Ergo's): its refused key is remembered by what this round
    # read, in the same store session; and any slot whose reading has a month (Kimi's, a
    # Kimi-backed Claude Code slot's or a Kimi Code CLI one's) has its monthly limit lifted by it.
    provided = [account for account in asked if claude_provider.is_provided(account)]
    monthly = [account for account in asked if _has_month(readings.get(account.slot))]
    if answered or started or cleared or settled or provided or monthly:
        with contextlib.suppress(sqlite3.Error), store_session() as store:
            for slot, (claim, becomes) in settled.items():  # only the claim this round made
                store.replace_ui_state(_TOKEN_REFRESH_KEY.format(slot=slot), claim, becomes)
            for account in answered:
                _record_sample(store, account, readings[account.slot], now)
                _forget_failed_refresh(store, account)
            for slot in cleared:  # only the row this round read: never a newer wait (N2)
                store.replace_ui_state(_BACKOFF_KEY.format(slot=slot), backoffs[slot].raw, None)
            for slot, held in started.items():
                _record_backoff(store, held, backoffs.get(slot))
            _remember_refusals(store, provided, readings)
            _lift_monthly(store, monthly, readings)
    return readings


# --- the shared five-minute cache -------------------------------------------------------------
#
# Every surface that only SHOWS usage — the Accounts page, the sidebar's dot,
# `accounts usage` — reads through `cached_usage`, so between them an account is
# asked at most once per USAGE_MAX_AGE_SECONDS. The cache is the `claude_usage`
# history every recording reader already writes, so it is shared across
# processes for free: a reading `accounts usage` took two minutes ago serves the
# page. Only answered readings are recorded there; a fetch that went out and
# failed (a rejected token, an unreachable endpoint) is remembered in-process.
# Both are keyed on the token: a recorded reading is served only to the token
# that took it (a fingerprint is kept with it, schema v28), so a refreshed token
# or another login is asked at once, and a slot that would send no token at all
# (signed out, expired) is told so rather than shown its last figure. Of the two,
# the NEWER wins: a refresh that found the token rejected is not undone by the
# success recorded before it. A failure that says nothing of the token (an
# unreachable endpoint, an HTTP 5xx) is the exception: it never hides a good
# reading still inside the window, which it does not contradict (review of #261,
# m4). Calls for the same slot in one process share one fetch: the second waits
# for the first and is served what it read. A launch's headroom pick reads
# through the cache too, a minute deep (PICK_MAX_AGE_SECONDS); a hand-over and
# `doctor --live` still read live (`read_usage`): one moves an agent off a full
# account, the other was asked to look now. The move `[accounts] before_limit` makes,
# of an agent that hit no limit, picks from the cache like a launch (F2 of #400).

USAGE_MAX_AGE_SECONDS = core.USAGE_MAX_AGE_SECONDS
"""How old a recorded reading may be and still be served instead of a fetch: five minutes,
which a Keychain read of a login that failed stands for too (core's)."""
LAST_GOOD_LOOKBACK = timedelta(days=7)
"""How far back a failed read looks for the last good reading to show: the history's
whole retention (``core.store._USAGE_RETENTION``)."""

_UNANSWERED: dict[tuple[str, str], ClaudeUsage] = {}
"""Fetches that went out and failed, by (config dir, fingerprint of the token sent): see above."""
_UNANSWERED_LOCK = threading.Lock()
_FETCH_LOCKS: dict[str, threading.Lock] = {}
"""One per config dir, held while that slot is fetched: see :func:`_fetching`."""
_FETCH_ROUNDS: dict[str, int] = {}
"""How many fetch rounds each config dir has had in this process: see :func:`_fetching`."""
_FETCH_LOCKS_LOCK = threading.Lock()


def _fetch_rounds(accounts: Sequence[ClaudeAccount]) -> dict[str, int]:
    """Each account's :data:`_FETCH_ROUNDS` count now, read BEFORE the cache is looked at."""
    with _FETCH_LOCKS_LOCK:
        return {
            str(account.config_dir): _FETCH_ROUNDS.get(str(account.config_dir), 0)
            for account in accounts
        }


@contextlib.contextmanager
def _fetching(
    accounts: Sequence[ClaudeAccount], seen: Mapping[str, int], *, give_way: bool = False
) -> Iterator[bool]:
    """Hold each account's fetch lock while its usage is fetched; yields whether another call
    ended a round for any of those it holds since ``seen`` (:func:`_fetch_rounds`) was read.

    The sidebar's read and the page's, or either and a launch's pick, asked for the same
    slot at the same moment and each sent a request (review of #261, m4). Now the second
    waits for the first, and when a round ended since it looked, it looks again and is
    served what that round read. Counted rounds, not "had to wait": a call can miss the
    cache just before another records and take the lock just after it is let go. Taken
    in one order, so two calls over overlapping slots cannot deadlock.

    ``give_way``, a pick's (:func:`headroom_choice`, which a spawn, a launch and a switch wait
    on): it waits on no lock at all. Each is tried without waiting, and a slot whose lock
    another call in this process holds is read by the pick itself, unlocked
    (:func:`cached_usage`): one request more, never a wait. That call may be a round
    refreshing a stale token, which holds every slot of the round for up to
    :data:`TOKEN_REFRESH_TIMEOUT_SECONDS`, and keeping a registry in step with which locks a
    round holds kept missing cases (review of #485, rounds 2 to 4).
    """
    keys = sorted({str(account.config_dir) for account in accounts})
    with _FETCH_LOCKS_LOCK:
        locks = {key: _FETCH_LOCKS.setdefault(key, threading.Lock()) for key in keys}
    held: list[tuple[str, threading.Lock]] = []
    taken = False
    try:
        for key in keys:
            if locks[key].acquire(blocking=not give_way):
                held.append((key, locks[key]))
        taken = True
        with _FETCH_LOCKS_LOCK:
            moved = any(_FETCH_ROUNDS.get(key, 0) != seen.get(key, 0) for key, _lock in held)
        yield moved
    finally:
        if taken:
            with _FETCH_LOCKS_LOCK:
                for key, _lock in held:
                    _FETCH_ROUNDS[key] = _FETCH_ROUNDS.get(key, 0) + 1
        for _key, lock in reversed(held):
            lock.release()


def _recorded_usage(
    accounts: Sequence[ClaudeAccount],
    logins: _Logins,
    *,
    since: datetime,
    now: datetime,
    current: bool = True,
) -> dict[int, ClaudeUsage]:
    """Each account's newest reading recorded at or after ``since`` WITH the token it holds
    now (``logins``, settled in the same store session), in one store session.

    A reading another token took is not served: a slot signed into another login
    since would show the last one's figure. Nor, while ``current``, is one of whose
    windows has reset since: the window it describes is over, and the new one starts
    near 0 %. ``current=False`` is the last good reading a failed read shows, aged
    (F1 of #400): an old figure, said to be old, beats ``—``; that of a token that has
    expired too (:attr:`_Logins.stale`), shown while it is refreshed. A slot whose login
    another process saw (:func:`_logins`) is served that login's reading, which says so.
    """
    found: dict[int, ClaudeUsage] = {}
    try:
        with store_session() as store:
            logins.settle(store)
            for account in accounts:
                token = logins.tokens.get(account.slot)
                if token is None and not current:
                    token = logins.stale.get(account.slot)
                if token is None:
                    continue
                samples = store.usage_samples(account.slot, since=since)
                taken = [sample for sample in samples if sample.token_fingerprint == token]
                if not taken:
                    continue
                newest = taken[-1]
                # Every window it read (v48); a row from before, those of the endpoint's two
                # it holds: 0.9.2's row of a Max plan with a weekly limit alone has its week.
                windows = (
                    newest.windows
                    if newest.windows is not None
                    else session_and_week(
                        newest.session_percent,
                        newest.session_resets_at,
                        newest.week_percent,
                        newest.week_resets_at,
                    )
                )
                if current and any(w.resets_at is not None and w.resets_at <= now for w in windows):
                    continue
                found[account.slot] = _with_family_weeks(
                    store,
                    account.slot,
                    newest,
                    ClaudeUsage(
                        available=True,
                        windows=windows,
                        fetched_at=newest.fetched_at,
                        recorded_elsewhere=account.slot in logins.borrowed,
                    ),
                    now,
                )
    except sqlite3.Error:
        return {}
    return found


def _served(
    accounts: Sequence[ClaudeAccount],
    logins: _Logins,
    *,
    since: datetime,
    now: datetime,
) -> dict[int, ClaudeUsage]:
    """What the cache answers for each account, from ``since`` on: the reading recorded with
    the token it holds now, or the failed fetch with that token, by :func:`_preferred`.

    A remembered wait that has ended is not served: after a short ``Retry-After`` the row
    said "rate-limited until" a time already past, and nothing was asked until the five
    minutes were up (review of #408, n5).
    """
    recorded = _recorded_usage(accounts, logins, since=since, now=now)
    served: dict[int, ClaudeUsage] = {}
    for account in accounts:
        token = logins.tokens.get(account.slot)
        if token is None:
            continue
        with _UNANSWERED_LOCK:
            failed = _UNANSWERED.get((str(account.config_dir), token))
        if failed is not None and (failed.fetched_at is None or failed.fetched_at < since):
            failed = None
        if failed is not None and failed.rate_limited and _wait_over(failed, now):
            failed = None
        if failed is not None and _retry_due(failed, now):
            failed = None
        if (answer := _preferred(recorded.get(account.slot), failed)) is not None:
            served[account.slot] = answer
    return served


def _wait_over(reading: ClaudeUsage, now: datetime) -> bool:
    """Whether the wait a rate-limited ``reading`` names has ended by ``now``."""
    return reading.rate_limited_until is not None and reading.rate_limited_until <= now


def _retry_due(reading: ClaudeUsage, now: datetime) -> bool:
    """Whether a stale token's retry (:attr:`~ClaudeUsage.refresh_retry_at`, a minute after the
    refresh that did not take: :data:`TOKEN_REFRESH_RETRY_SECONDS`) is due by ``now``: from then
    the failed try is not served from memory, so the next read makes the retry rather than
    waiting out the cache's :data:`USAGE_MAX_AGE_SECONDS`."""
    return reading.refresh_retry_at is not None and reading.refresh_retry_at <= now


def _preferred(good: ClaudeUsage | None, failed: ClaudeUsage | None) -> ClaudeUsage | None:
    """Which of a slot's good reading and its failed try, both within the window, it is shown.

    The NEWER, except that a failure which says nothing of the token (``needs_login``
    False: an unreachable endpoint, an HTTP 5xx) never hides a good reading: it does not
    contradict the figure, so the figure is shown, marked with when the try failed
    (``last_failed_at``) for the line that says how old it is. A 401 does contradict it,
    and wins when newer. One rule for a read the cache serves and for a forced round's
    answer: applied to the plain read alone, a forced refresh that failed showed the
    failure, and the next plain read showed the figure with no word of it (review of
    #261, m4, reopened).

    A wait (``rate_limited``) marks the figure whatever order the two came in: a gated read
    is stamped with the moment its 429 came back, so a reading another process recorded
    just after that was served as live for the whole wait, with no age and no wait, and the
    fleet's dot counted it (review of #408, MAJOR-1).
    """
    if failed is None or good is None:
        return good or failed
    if not failed.rate_limited and (
        failed.fetched_at is None
        or (good.fetched_at is not None and failed.fetched_at <= good.fetched_at)
    ):
        return good  # the latest try read it
    if failed.needs_login:
        return failed
    return good.model_copy(
        update={
            "last_failed_at": failed.fetched_at,
            "last_failed_reason": failed.reason,
            "last_failed_cause": failed.cause,
            "rate_limited": failed.rate_limited,
            "rate_limited_until": failed.rate_limited_until,
            "refresh_retry_at": failed.refresh_retry_at,
        }
    )


def cached_usage(
    accounts: Sequence[ClaudeAccount],
    *,
    max_age: float = USAGE_MAX_AGE_SECONDS,
    force: bool = False,
    now: datetime | None = None,
    fetch: Fetch | None = None,
    refresh: bool = True,
) -> dict[int, ClaudeUsage]:
    """Every account's reading, fetched only when the last one is older than ``max_age`` seconds.

    Serves each account's newest result younger than ``max_age`` for the token
    it holds now: a reading recorded in ``claude_usage`` with that token, or a
    fetch with it that failed (a rejected token, an unreachable endpoint), so a
    failed fetch is not retried before ``max_age`` either. Whichever of the two
    is newer wins, but a failure that says nothing of the token never hides a
    good reading (:func:`_served`). The rest are fetched in ONE concurrent,
    recording round (:func:`read_usage`), and so is an account that holds no
    token to send — signed out, or expired — which :func:`usage` answers
    without a request. A slot another call in this process is fetching is
    waited for, and served what that call read (:func:`_fetching`).
    ``force=True`` fetches every account regardless — the page's refresh key —
    and asks the Keychain again too (``core.forget_keychain_reads``), so a row
    that said to unlock it reads again once someone has.
    Each reading's ``fetched_at`` says how old it is ("refreshed 3m ago"); a
    reading that could not be taken carries the moment that was found out.

    A slot whose Keychain is locked in this process (an SSH login into the Mac) is served
    what a process that could read it recorded for the login it saw there (:func:`_logins`),
    under the same ``max_age``, forced or not: nothing here can fetch it. Without such a
    reading it is answered as it was, with the last good one on record for that login and
    why nothing newer is shown, and with no request; its failure is remembered nowhere.

    ``refresh=False`` is a headroom pick's (:func:`headroom_choice`), which a launch, a spawn
    or a hand-over waits on: it never starts or waits for a stale token's refresh (see
    :func:`read_usage`), and it waits on no fetch lock (:func:`_fetching`): a slot another
    call in this process is reading (the sidebar's round, the Accounts page's, a refresh) is
    read by the pick itself, unlocked, as a live hand-over reads every slot: one request
    more, a stale token answered as it stands (no request, and no refresh), and the age rule
    the pick's own ``max_age``. What it found of a token is not remembered: the next read
    that can wait refreshes it.
    """
    if not accounts:
        return {}
    if force:
        core.forget_keychain_reads()
    moment = now or _now()
    if not force:
        # What a session's own status line saw (#287, 2c), before anything is fetched.
        ingest_statusline(accounts, max_age=max_age, now=moment)
    since = moment - timedelta(seconds=max_age)
    logins = _logins(accounts, moment)
    seen = _fetch_rounds(accounts)
    # Forced, a locked slot is still served from the store: its refresh is a fresh look at
    # what the Mac's asq recorded, never a fetch, which it has no token for.
    locked = logins.locked_slots
    served = [account for account in accounts if not force or account.slot in locked]
    readings = _served(served, logins, since=since, now=moment) if served else {}
    _settled(logins)  # forced with no slot locked here: the logins read are still said
    stale = [account for account in accounts if account.slot not in readings]
    if not stale:
        return _with_last_good(accounts, readings, logins, moment)
    with _fetching(stale, seen, give_way=not refresh) as moved:
        if moved and not force:  # another call fetched meanwhile: what it read serves
            readings.update(_served(stale, logins, since=since, now=moment))
            stale = [account for account in stale if account.slot not in readings]
        # A pick reads a slot whose lock another call holds itself, unlocked and never
        # refreshing (``refresh`` is False): one request more, never a wait.
        fetched = read_usage(stale, now=now, fetch=fetch, refresh=refresh)
        for account in stale:
            reading = fetched[account.slot]
            token = logins.tokens.get(account.slot)
            if not reading.available and not reading.rate_limited:
                # A wait keeps the moment its 429 came back: nothing was tried now (N1).
                reading = reading.model_copy(update={"fetched_at": moment})
            # A locked slot's failure is this process's Keychain, not the token's, and says
            # nothing of what the Mac records next (a status line's reading, taken before it,
            # would be served as kept behind it): never remembered.
            # A pick's word on a token (stale, or being refreshed) is not the refresh's: it
            # is never remembered, so the next read that can wait is not answered from it.
            picked_only = not refresh and reading.cause in _TOKEN_STATES
            if token is not None and account.slot not in logins.borrowed and not picked_only:
                with _UNANSWERED_LOCK:
                    key = (str(account.config_dir), token)
                    if reading.available:
                        _UNANSWERED.pop(key, None)
                    else:
                        _UNANSWERED[key] = reading
            readings[account.slot] = reading
    return _with_last_good(accounts, readings, logins, moment)


def is_kept(reading: ClaudeUsage) -> bool:
    """Whether ``reading`` is not a live one: a slot the endpoint asked to wait, or the last
    good figure a failed read is showing (``last_failed_reason``). Shown, aged; never
    picked by or counted in the fleet's dot unless fresh (review of #408, MAJ-1)."""
    return reading.kept


def _has_reset(reading: ClaudeUsage, now: datetime) -> bool:
    """Whether any window of ``reading`` has reset by ``now``, a family week included (review
    of #401, m2): the figure is over."""
    resets = (
        *(window.resets_at for window in reading.windows),
        *reading.family_week_resets_at.values(),
    )
    return any(when is not None and when <= now for when in resets)


def _floor(reading: ClaudeUsage, now: datetime) -> ClaudeUsage | None:
    """What ``reading`` still proves at ``now``: only the windows it names a reset for that
    has not come yet, a family week included. Usage only rises until its window resets, so
    the figure of such a window is a floor under the account's now, however old the reading;
    a window that has reset (or names no reset) says nothing of the new one. ``None`` when
    no window is left."""
    windows = tuple(w for w in reading.windows if w.resets_at is not None and w.resets_at > now)
    weeks = {f: when for f, when in reading.family_week_resets_at.items() if when > now}
    if not windows and not weeks:
        return None
    return reading.model_copy(
        update={
            "windows": windows,
            "family_week_resets_at": weeks,
            "family_week_percent": {
                f: percent for f, percent in reading.family_week_percent.items() if f in weeks
            },
        }
    )


def _floor_words(reading: ClaudeUsage | None, family: str | None, now: datetime) -> str:
    """Why ``reading`` still proves a floor at ``now``, in a note's words: ``and no window has
    reset since`` while every window it names still stands, else the window that holds the
    floor, the one that limits among those left (a ``family`` week included): ``in its week,
    which has not reset since`` when the five hours did (review r23 of #113, tester-23's
    observation ii). A window that reset reads 0 % with no reset time in an offline reading
    (Codex's), so it is told by being missing from the floor, not by a reset in the past."""
    held = _floor(reading, now) if reading is not None else None
    if reading is None or held is None:
        return "and no window has reset since"
    if len(held.windows) == len(reading.windows) and len(held.family_week_resets_at) == len(
        reading.family_week_resets_at
    ):
        return "and no window has reset since"
    limiting = held.limiting
    own = family_week(held, family)
    if own is not None and (limiting is None or own[1] >= (limiting.used_percent or 0.0)):
        name = f"{own[0]} week"
    elif limiting is None:
        return "and no window has reset since"
    elif limiting.name == SESSION_WINDOW:
        name = "five-hour window"
    elif limiting.name == WEEK_WINDOW:
        name = "week"
    else:
        name = f"{limiting.name} window"
    return f"in its {name}, which has not reset since"


def _without_reset_windows(reading: ClaudeUsage, now: datetime) -> ClaudeUsage:
    """A kept reading with each window that has reset since emptied: its percentage
    describes a window that is over, so it is shown as reset (``reset 1h ago``, the reset
    time kept), never as the old figure with ``resets now`` (review of #408, MAJ-1)."""
    update: dict[str, Any] = {}
    emptied = tuple(
        window.model_copy(update={"used_percent": None})
        if window.resets_at is not None and window.resets_at <= now
        else window
        for window in reading.windows
    )
    if emptied != reading.windows:
        update["windows"] = emptied
    over = {
        family
        for family, when in reading.family_week_resets_at.items()
        if when <= now and family in reading.family_week_percent
    }
    if over:  # a family week that has reset since: its figure goes the same way
        update["family_week_percent"] = {
            family: percent
            for family, percent in reading.family_week_percent.items()
            if family not in over
        }
    return reading.model_copy(update=update) if update else reading


def _with_last_good(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[int, ClaudeUsage],
    logins: _Logins,
    moment: datetime,
) -> dict[int, ClaudeUsage]:
    """``readings`` in ``accounts``' order, each failed one replaced by the last good reading
    on record for the token the slot holds, marked with the failure (:func:`_preferred`).

    A try that failed — forced, due, gated by a back-off, or served from this process's
    memory of one — keeps the row's figure at whatever age (F1 of #400): the reading is
    shown with how old it is and why the newer try read nothing; ``—`` only when nothing
    was ever read for this token. A failure that is about the token (``needs_login``) is
    shown as it is: the figure belongs to a login that no longer reads. A token being
    refreshed (``token_refreshing``) is not yet one: its own last good figure is shown, an
    expired token's too (:attr:`_Logins.stale`).
    """
    shown = dict(readings)
    failed = [
        account
        for account in accounts
        if not readings[account.slot].available
        and not readings[account.slot].needs_login
        and (
            account.slot in logins.tokens
            or (
                readings[account.slot].cause is UsageCause.token_refreshing
                and account.slot in logins.stale
            )
        )
    ]
    if failed:
        recorded = _recorded_usage(
            failed, logins, since=moment - LAST_GOOD_LOOKBACK, now=moment, current=False
        )
        for account in failed:
            answer = _preferred(recorded.get(account.slot), shown[account.slot])
            if answer is not None and answer.available:
                answer = _without_reset_windows(answer, moment)
            shown[account.slot] = answer or shown[account.slot]
    return {account.slot: shown[account.slot] for account in accounts}


def usage_by_account(
    accounts: Sequence[ClaudeAccount],
    *,
    max_age: float = USAGE_MAX_AGE_SECONDS,
    force: bool = False,
    now: datetime | None = None,
    fetch: Fetch | None = None,
) -> dict[AccountKey, ClaudeUsage]:
    """:func:`cached_usage` by :data:`AccountKey` (:func:`by_account`): what a surface that
    shows each account's figures reads, so a Claude Code account and a Codex account in one
    number (a 0.9.2 rollback's) each show their own (#106). One read, as before, wherever no
    two accounts share a number."""
    return by_account(
        accounts,
        lambda batch: cached_usage(batch, max_age=max_age, force=force, now=now, fetch=fetch),
    )


def cached_usage_with_trends(
    accounts: Sequence[ClaudeAccount],
    *,
    max_age: float = USAGE_MAX_AGE_SECONDS,
    force: bool = False,
    now: datetime | None = None,
    fetch: Fetch | None = None,
) -> dict[AccountKey, tuple[ClaudeUsage, UsageTrend | None]]:
    """The Accounts page's read: :func:`usage_by_account`, and each reading's trend, by
    :data:`AccountKey`.

    Fetched only when a reading is older than ``max_age`` (``force``: always —
    the page's *Refresh usage*); the trends are read from the recorded history,
    which every fetch here still records, in ONE store session after the
    readings. A store that cannot be opened costs the trends, never the
    readings. The history is a number's, and only an account whose readings are kept
    (:func:`_recorded`) reads it: a Codex account in a Claude Code account's number never
    shows that account's pace (#106).

    A kept reading (:func:`is_kept`) has no trend: its pace, "≈ N min to the limit", was
    worked out for a moment that can be hours ago (review of #408, n4).
    """
    readings = usage_by_account(accounts, max_age=max_age, force=force, now=now, fetch=fetch)
    kept = {account_key(account): _recorded(account) for account in accounts}
    try:
        with store_session() as store:
            return {
                key: (
                    reading,
                    None
                    if is_kept(reading)
                    else usage_trend(
                        key[1], reading, now=now, store=store, history=kept.get(key, True)
                    ),
                )
                for key, reading in readings.items()
            }
    except sqlite3.Error:
        return {key: (reading, None) for key, reading in readings.items()}


def usage_is_readable(status: ClaudeAccountStatus, reading: ClaudeUsage | None) -> bool:
    """Whether a row's usage is this CLI's to read: signed in, with a token it can read that
    has neither expired (unless it is being refreshed: :func:`awaits_refresh`) nor been
    refused (a 401).

    The rows a "refreshed …" line ages from and says a try failed on (the Accounts page's
    rule, ``views.accounts`` ``_paint_usage_age``): a row that needs a login, or whose token
    is missing or unreadable (a locked Keychain), says so itself, and would otherwise put
    "last try failed" on the line every time.
    """
    return (
        status.signed_in
        and (status.token_state == "ok" or awaits_refresh(status, reading))
        and not (reading is not None and reading.needs_login)
    )


def describe_age(fetched_at: datetime, *, now: datetime | None = None) -> str:
    """``just now`` / ``3m ago`` / ``2h ago`` / ``4d ago``: how old a reading is, for a
    "refreshed …" line. Days from a day on: a kept reading can be a week old, and a full
    account's ``▮▮▮▮▮ 100% · 100h`` did not fit its 16-wide cell (review of #408, n6)."""
    minutes = max(0, int(((now or _now()) - fetched_at).total_seconds() // 60))
    if minutes == 0:
        return "just now"
    if minutes < 60:
        return f"{minutes}m ago"
    if minutes < 24 * 60:
        return f"{minutes // 60}h ago"
    return f"{minutes // (24 * 60)}d ago"


def headroom_percent(reading: ClaudeUsage, family: str | None = None) -> float | None:
    """How full an account reads for a pick: the window that limits it, or ``None``
    (``ClaudeUsage.ranked_percent``).

    Given the agent's model ``family`` (``core.harness.model_family``), that family's
    week counts too (#277): an Opus limit refuses an Opus agent exactly as a weekly one
    does, and refuses no other family's. An agent whose family is not on record
    (:data:`UNKNOWN_FAMILY`) is weighed by the fullest family week (:func:`family_week`).

    The FULLEST of the windows it has, percent used. A weekly limit refuses requests
    exactly as a five-hour one does, and an account that has spent its week builds no
    five-hour usage, so its five-hour window reads near 0 % once that window rolls over.
    Ranked on the five-hour window alone it was the account with the most room: the
    automatic hand-over moved an agent that had just hit its weekly limit back onto an
    account that had hit its own, the first request was refused, and the hand-over
    cooldown then kept the agent parked until a reset days away (final review of #203,
    accounts F1). The windows are the ones its plan HAS: a Codex plan can have a weekly
    window and no five-hour one (measured on a business plan), and so can a Claude Max
    plan (2026-11-13: the account with the most room was skipped as unread); an agent of
    daily per-model quotas a window per model. Each is ranked by what is LEFT of the
    window that limits it, a plan with a week alone by its week. ``None`` while its
    shortest window went unread, or when nothing could be read, which the pick skips as it
    always has.
    """
    used = reading.ranked_percent
    own = family_week(reading, family)
    return used if used is None or own is None else max(used, own[1])


def describe_headroom(
    account: ClaudeAccount, reading: ClaudeUsage, family: str | None = None
) -> str:
    """``account 2 40% used (60% left)`` — ``account 2 5% used (week 100% used, 0% left)`` when
    the week is the fuller window.

    Every figure says USED, and what is left is spelled out beside it: an agent
    read a bare ``40%`` as the room remaining and rationed an account that had
    plenty. The shortest window's figure leads, as it does on the page, named unless it is
    the five-hour ``session`` (``account 2 week 30% used`` for a plan with a week alone);
    the window that limits is named only when it is another one, so a note never shows a
    low number beside an account the pick passed over without saying why.
    """
    name = core.label(account)
    first = reading.windows[0] if reading.windows else None
    if first is None or first.used_percent is None or headroom_percent(reading) is None:
        return name
    left = percent_left(reading, family)
    spare = "" if left is None else f"{left:.0f}% left"
    lead = "" if first.name == SESSION_WINDOW else f"{first.name} "
    limiting = reading.limiting
    week = family_week(reading, family)
    fullest = limiting.used_percent if limiting is not None else None
    if (
        week is not None
        and week[1] > (first.used_percent or 0)
        and (fullest is None or week[1] > fullest)
    ):
        detail = f"{week[0]} week {week[1]:.0f}% used" + (f", {spare}" if spare else "")
        return f"{name} {lead}{first.used_percent:.0f}% used ({detail})"
    if limiting is not None and limiting != first and limiting.used_percent != first.used_percent:
        detail = f"{limiting.name} {limiting.used_percent:.0f}% used" + (
            f", {spare}" if spare else ""
        )
        return f"{name} {lead}{first.used_percent:.0f}% used ({detail})"
    return f"{name} {lead}{first.used_percent:.0f}% used" + (f" ({spare})" if spare else "")


HEADROOM_GOOD_ABOVE = 50.0
"""Over this share LEFT across the fleet, the level is ``good``."""
HEADROOM_FAIR_FROM = 25.0
"""From this share left up to :data:`HEADROOM_GOOD_ABOVE`, ``fair``."""
HEADROOM_LOW_FROM = 5.0
"""From this share left up to :data:`HEADROOM_FAIR_FROM`, ``low``; over 0 below it, ``critical``."""


def percent_left(reading: ClaudeUsage, family: str | None = None) -> float | None:
    """The share of an account LEFT for a pick: ``100 -`` the window that limits it, 0-100
    (and the ``family`` week's, given one: :func:`headroom_percent`)."""
    used = headroom_percent(reading, family)
    return None if used is None else min(100.0, max(0.0, 100.0 - used))


def headroom_level(left: float | None) -> HeadroomLevel:
    """The word for a fleet-wide share left (:func:`fleet_headroom` states the bands)."""
    if left is None:
        return "unknown"
    if left > HEADROOM_GOOD_ABOVE:
        return "good"
    if left >= HEADROOM_FAIR_FROM:
        return "fair"
    if left >= HEADROOM_LOW_FROM:
        return "low"
    return "critical" if left > 0 else "empty"


def fleet_headroom(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[int, ClaudeUsage],
    *,
    now: datetime | None = None,
    once_signed_in: bool = False,
) -> HeadroomSummary:
    """How much room the fleet has LEFT, from readings already taken. No network; on disk, only
    each slot's marker, which says whether a Kimi slot is in automatic selection
    (:func:`counts_in_fleet`), through ``core.parsed_files``: a stat each time, read again only
    when it changed.

    The formula, as the help screen quotes it:

    - an account is **usable** when it is enabled and has a readable reading
      (signed in, token accepted, its shortest window read: the five hours, or the week
      of a plan with no five-hour window, a Claude Max plan's or a Codex business plan's);
    - its share **left** is ``100 - max(session % used, week % used)``, over every window
      it has — the window that limits it decides, as it does for a pick
      (:func:`headroom_percent`);
    - the fleet's **percent left** is the mean of ``left`` over the usable
      accounts, and **usable** is how many there are;
    - **needs login** counts the accounts whose token has expired or was
      rejected (``ClaudeUsage.needs_login``);
    - **limit by slot** is each usable account's window that limits, percent USED,
      as read (``ClaudeUsage.limiting``: the five-hour one unless another is fuller) —
      what the agent rows and the info line show beside an agent's account;
    - the **level**: ``good`` over 50 % left, ``fair`` 25-50 %, ``low`` 5-25 %,
      ``critical`` under 5 % (but above 0), ``empty`` at 0 % or with no usable
      account, ``unknown`` while no enabled account has been read yet;
    - the **week** (#287), over the usable accounts whose weekly window was read:
      ``week left by slot`` is ``100 - week % used``; ``week percent left`` their mean;
      ``weeks left`` the sum of ``(100 - week % used) / 100``, account-weeks (two
      accounts at 90 % and 20 % used have 0.9 of 2 left); ``week resets soonest`` the
      account whose week resets first, and when.

    ``accounts`` are the accounts to summarise (disabled ones are skipped, and so is one an
    automatic pick is held out of until the user enables it, a Kimi slot not opted in:
    :func:`counts_in_fleet`);
    ``readings`` is slot → reading (:func:`cached_usage`'s, for one agent's accounts, whose
    numbers are their own: ``read_fleet_headroom``), and an account without one has not been
    read yet; :func:`fleet_headroom_by_account` takes readings by agent and number, for every
    agent's accounts at once. A kept reading (:func:`is_kept`: the last good figure a failed
    read shows) counts only while it is under :data:`USAGE_MAX_AGE_SECONDS` old at ``now``;
    an older one is not the fleet's room (review of #408, MAJ-1). Its windows that have reset
    are already empty (``_without_reset_windows``).

    ``once_signed_in`` is the line under *Settings*' own (:func:`read_fleet_headroom`), for the
    accounts of an agent whose every slot waits for the user's opt-in (a native Kimi Code
    account: :func:`counts_once_signed_in`). Such an account counts before that opt-in; and
    once its token has expired, which rlx never renews (its next session does), it still
    counts, with its last reading however old, or with none (:attr:`HeadroomSummary.stale`).
    A reading that old is in ``usable`` and in ``percent left``, which the line draws as an
    old figure, and nowhere else: no per-account field has it, so an agent's row and the
    tray's room show live figures alone. One paid by use (an API key's) has no limit, so it is
    in ``usable`` and in no figure. Every other account is weighed as above, with it or
    without.
    """
    keyed = {account_key(a): readings[a.slot] for a in accounts if a.slot in readings}
    return fleet_headroom_by_account(accounts, keyed, now=now, once_signed_in=once_signed_in)


def fleet_headroom_by_account(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[AccountKey, ClaudeUsage],
    *,
    now: datetime | None = None,
    once_signed_in: bool = False,
) -> HeadroomSummary:
    """:func:`fleet_headroom`, from readings by :data:`AccountKey` (:func:`usage_by_account`'s):
    each account counts on its own, two in one number (a 0.9.2 rollback's) too (#106). The
    per-number fields (``left_by_slot`` and the rest, 0.9.2's keys) give such a number's figure
    as Claude Code's account's (:func:`_by_number`); :attr:`HeadroomSummary.limit_by_account`
    and ``week_left_by_account`` give each account's. ``once_signed_in`` is
    :func:`fleet_headroom`'s."""
    counts = counts_once_signed_in if once_signed_in else counts_in_fleet
    enabled = [account for account in accounts if counts(account)]
    read = [readings[key] for key in map(account_key, enabled) if key in readings]
    needs_login = sum(1 for reading in read if reading.needs_login)
    if not enabled:
        return HeadroomSummary(level="empty")
    if not read:
        return HeadroomSummary(level="unknown")
    left_by: dict[AccountKey, float] = {}
    used_by: dict[AccountKey, float] = {}
    session_by: dict[AccountKey, float] = {}
    week_left: dict[AccountKey, float] = {}
    resets: list[tuple[datetime, int, str]] = []
    taken: list[datetime] = []
    oldest = (now or _now()) - timedelta(seconds=USAGE_MAX_AGE_SECONDS)
    old: list[float] = []  # the share left, as last read, of an account counted on no live one
    unread = 0
    paid = 0
    for account in enabled:
        key = account_key(account)
        reading = readings.get(key)
        used = headroom_percent(reading) if reading is not None else None
        # A token only the account's next session renews: the account is still one a spawn
        # runs on, so it counts, with what was last read of it.
        waits = once_signed_in and reading is not None and _waits_for_its_session(account, reading)
        if reading is None or used is None:
            unread += waits
            paid += once_signed_in and _pays_with_no_limit(account, reading)
            continue
        if is_kept(reading) and (reading.fetched_at is None or reading.fetched_at < oldest):
            if waits:
                # An old figure is the line's alone, which draws it as one. It is no room
                # now: not an agent row's figure, the tray's room or a week's.
                old.append(min(100.0, max(0.0, 100.0 - used)))
                if reading.fetched_at is not None:
                    taken.append(reading.fetched_at)
            continue
        left_by[key] = min(100.0, max(0.0, 100.0 - used))
        used_by[key] = used
        if reading.session_percent is not None:
            session_by[key] = reading.session_percent
        if reading.week_percent is not None:
            week_left[key] = max(0.0, 100.0 - reading.week_percent)
            if reading.week_resets_at is not None:
                resets.append((reading.week_resets_at, account.slot, account.agent))
        if reading.fetched_at is not None:
            taken.append(reading.fetched_at)
    shares = [*left_by.values(), *old]
    if not shares:
        if unread or paid:  # signed in, and no share left read of them: counted, with no figure
            return HeadroomSummary(
                level="unknown", usable=unread + paid, stale=unread, needs_login=needs_login
            )
        return HeadroomSummary(level="empty", needs_login=needs_login)
    mean = sum(shares) / len(shares)
    soonest = min(resets, default=None)
    return HeadroomSummary(
        level=headroom_level(mean),
        percent_left=mean,
        usable=len(shares) + unread + paid,
        stale=len(old) + unread,
        needs_login=needs_login,
        left_by_slot=_by_number(left_by),
        limit_by_slot=_by_number(used_by),
        session_by_slot=_by_number(session_by),
        fetched_at=min(taken, default=None),
        week_left_by_slot=_by_number(week_left),
        week_percent_left=sum(week_left.values()) / len(week_left) if week_left else None,
        weeks_left=sum(week_left.values()) / 100 if week_left else None,
        week_resets_soonest=(
            WeekReset(slot=soonest[1], resets_at=soonest[0], agent=soonest[2])
            if soonest is not None
            else None
        ),
        limit_by_account=used_by,
        week_left_by_account=week_left,
    )


def counts_in_fleet(account: ClaudeAccount) -> bool:
    """Whether ``account`` is one of the fleet's for its room: enabled, and one an automatic
    pick may take (a Kimi slot once the owner opted it in, decision 100). The one test both the
    figures (:func:`fleet_headroom_by_account`) and the words that count the accounts behind
    them (:func:`counted_words`) apply, so the line never counts an account whose figures it
    leaves out (#124 FL1)."""
    return not account.disabled and core.auto_selectable(account)


def _waits_for_opt_in(account: ClaudeAccount) -> bool:
    """Whether every slot of ``account``'s agent waits for the user's opt-in
    (``AgentAccounts.opt_in``: a native Kimi Code account). Not a Claude Code
    slot on a Kimi key, which waits by its provider (``core.needs_opt_in``)."""
    try:
        return core.kind(account.agent).opt_in
    except ValueError:
        return False


def counts_once_signed_in(account: ClaudeAccount) -> bool:
    """Whether ``account`` counts on its agent's line under *Settings*
    (:func:`read_fleet_headroom`): as :func:`counts_in_fleet` says, and an account of an agent
    whose every slot waits for the user's opt-in (:func:`_waits_for_opt_in`) from its sign-in
    on, before ``accounts enable``. A spawn, a role's preset or a default can name it, and its
    usage was always read there; two signed-in Kimi Code accounts read ``0 accounts``.

    Its agent's accounts alone. Claude Code's line, the tray's room and ``fleet.json`` are as
    released: a Claude Code slot on a Kimi key that is not enabled stays out of them
    (:func:`counts_in_fleet`). What an automatic pick may take is ``core.auto_selectable``'s
    to say, here as everywhere."""
    if account.disabled:
        return False
    return _waits_for_opt_in(account) or core.auto_selectable(account)


def _waits_for_its_session(account: ClaudeAccount, reading: ClaudeUsage) -> bool:
    """Whether ``reading`` is all there is of ``account`` until its next session: its token
    has expired, and rlx never renews one of its agent's (a native Kimi Code account's, whose
    renewal is Kimi Code's own, in that session; ``kimi_accounts.usage``). Its last good
    reading, kept (``last_failed_cause``), or none (``cause``). Never a login to give
    (``needs_login``), which the line's ``⚠`` says."""
    if reading.needs_login or not _waits_for_opt_in(account):
        return False
    cause = reading.last_failed_cause if reading.available else reading.cause
    return cause is UsageCause.token_expired


def _pays_with_no_limit(account: ClaudeAccount, reading: ClaudeUsage | None) -> bool:
    """Whether ``reading`` says what ``account`` cost and no limit, as one with an API key does,
    of an agent whose every slot waits for the user's opt-in."""
    if reading is None or not reading.available or reading.spend is None:
        return False
    return _waits_for_opt_in(account)


def limit_by_account(
    summaries: Iterable[tuple[str | None, HeadroomSummary]],
) -> dict[AccountKey, float]:
    """:data:`AccountKey` → its window that limits, percent USED, across every agent's summary,
    as the agent rows and info lines show it (by :func:`agent_account`): one
    :func:`fleet_headroom` per agent (a Codex account's room is nothing to a Claude Code
    agent), each given with its agent (``None``: Claude Code's). By number alone, a Codex
    account in a Claude Code account's number (a 0.9.2 rollback's) took the other's figure
    (#106)."""
    union: dict[AccountKey, float] = {}
    for agent, summary in summaries:
        whose = agent or AGENT
        union.update({(whose, slot): used for slot, used in summary.limit_by_slot.items()})
    return union


def summary_sentence(
    summary: HeadroomSummary,
    labels: Mapping[AccountKey, str],
    *,
    counted: Sequence[ClaudeAccountStatus],
    readings: Mapping[AccountKey, ClaudeUsage],
    now: datetime | None = None,
) -> str | None:
    """The fleet in one line (#287), saying what it counts (#106): ``All 3 Claude Code
    accounts: 58% left now · week: 1.8 of 3 accounts left · next weekly reset in 2d 4h (Thu
    14:00) (account 3)``; ``None`` with no reading.

    The Accounts page's header and ``accounts usage``'s last line. It opens with the accounts
    ``counted`` (:func:`counted_words`: how many, of which agent when they are one agent's, and
    how many of them were read). "Now" is the fuller window's share left
    (:attr:`HeadroomSummary.percent_left`), over the accounts read; the week part is
    account-weeks over the accounts whose week was read, and the month part account-months over
    those whose month was (a Kimi Code plan's, from ``readings``); the reset is the soonest
    weekly one (:func:`core.format_reset`, the one reset formatter). ``labels`` is
    :data:`AccountKey` → alias; ``now`` is this module's clock unless given. The week counts
    each account (``week_left_by_account``, which a summary built by hand may not have: then
    by number), and the reset is named for its own account, never for another agent's account
    in its number (#106 of the 0.10.3 board). The figures are those it said before #106; only
    the words before the first changed (it said ``Fleet:``, which counted three accounts for
    "now" and two for the week, and named neither).
    """
    if summary.percent_left is None:
        return None
    now = now or _now()
    parts = [f"{counted_words(counted, summary.usable)}: {round(summary.percent_left)}% left now"]
    if summary.weeks_left is not None:
        count = len(summary.week_left_by_account or summary.week_left_by_slot)
        noun = "account" if count == 1 else "accounts"
        parts.append(f"week: {summary.weeks_left:.1f} of {count} {noun} left")
    months = _months_left(summary, readings)
    if months:
        noun = "account" if len(months) == 1 else "accounts"
        parts.append(f"month: {sum(months) / 100:.1f} of {len(months)} {noun} left")
    if summary.week_resets_soonest is not None:
        soonest = summary.week_resets_soonest
        name = labels.get((soonest.agent or AGENT, soonest.slot)) or core.default_label(
            soonest.slot
        )
        reset = core.format_reset(soonest.resets_at, now=now)
        parts.append(f"next weekly reset {reset} ({name})")
    return " · ".join(parts)


def month_column(statuses: Iterable[ClaudeAccountStatus]) -> bool:
    """Whether a table of ``statuses`` has a ``month`` column (the Accounts page, ``accounts
    list --usage`` and ``accounts usage`` alike, #106): once one of them is another provider's
    slot, a Kimi plan's monthly quota or an Ergo slot's dollars this month, or an account of an
    agent that signs in to several (``AgentAccounts.sign_ins``: opencode's). Every row then shows
    one, ``—`` where its plan has none. A machine with no such account shows the columns it
    always did, as the agent marks show only when the table lists more than one agent."""
    return any(
        status.provider is not None or core.kind(status.account.agent).sign_ins
        for status in statuses
    )


def reread_plans(statuses: Sequence[ClaudeAccountStatus]) -> None:
    """Read each Kimi-backed status's plan again after a usage read (#106): the read may have
    just asked Kimi's ``/me`` for its tier (``claude_kimi.refresh_plan``), which ``describe``
    read before it. From the slot's file alone, no request; every other status is left as it
    was, so a Claude-only listing is what it always was."""
    for status in statuses:
        if status.provider is not None or core.kind(status.account.agent).sign_ins:
            status.subscription = core.kind(status.account.agent).subscription(status.account)


def counted_words(counted: Sequence[ClaudeAccountStatus], read: int) -> str:
    """What the fleet line counts, before its first figure: ``All 3 Claude Code accounts``,
    ``All 4 accounts, 3 read`` (agents mixed, one with no reading), ``2 enabled Codex accounts``
    (another is disabled, and the figures leave it out), ``1 Kimi account``. An account the
    figures leave out (:func:`counts_in_fleet`) is left out here too: a disabled one, and a Kimi
    or Ergo slot not yet enabled, whose row offers *Enable* as a disabled one's does (#124 FL1).
    A provider-backed slot is named for its provider (Kimi, Ergo), not for the Claude Code it
    runs, as its row is: by its listed provider (``ClaudeAccountStatus.provider``).

    A pay-per-token slot (an Ergo one: ``claude_provider.Provider.priced``) has no allowance to
    read, so ``read`` (the accounts whose share left is in the figures) never counts it: the line
    says so, ``All 3 accounts, 1 pay per token``, not ``2 read``, which said that one went
    unread."""
    enabled = [status for status in counted if counts_in_fleet(status.account)]
    priced = sum(1 for status in enabled if _pay_per_token(status))
    kinds = {
        status.provider.short
        if status.provider is not None
        else core.agent_label(status.account.agent)
        for status in enabled
    }
    kind = f"{next(iter(kinds))} " if len(kinds) == 1 else ""
    many = len(enabled)
    noun = "account" if many == 1 else "accounts"
    if many == 1:
        words = f"1 {kind}{noun}"
    elif len(enabled) < len(counted):
        words = f"{many} enabled {kind}{noun}"
    else:
        words = f"All {many} {kind}{noun}"
    if priced:
        words = f"{words}, {priced} pay per token"
    return words if read >= many - priced else f"{words}, {read} read"


def _pay_per_token(status: ClaudeAccountStatus) -> bool:
    """Whether ``status`` is a slot billed per token (its provider's row ``priced``): no
    allowance, nothing for the fleet line's share left to read."""
    if status.provider is None:
        return status.pays_per_use
    found = claude_provider.provider_row(status.provider.name)
    return found is not None and found.priced


def _months_left(
    summary: HeadroomSummary, readings: Mapping[AccountKey, ClaudeUsage]
) -> list[float]:
    """Each counted account's month LEFT (0-100), for those whose reading has a month read: the
    accounts the summary counted (``limit_by_account``), so a disabled one, or one whose kept
    reading is too old to count, is left out here as it is everywhere else in the line."""
    left: list[float] = []
    for key in summary.limit_by_account:
        reading = readings.get(key)
        month = reading.window(MONTH_WINDOW) if reading is not None else None
        if month is not None and month.used_percent is not None:
            left.append(max(0.0, 100.0 - month.used_percent))
    return left


def read_fleet_headroom(
    accounts: Sequence[ClaudeAccount] | None = None,
    *,
    agent: str = AGENT,
    max_age: float = USAGE_MAX_AGE_SECONDS,
    force: bool = False,
    now: datetime | None = None,
    fetch: Fetch | None = None,
) -> HeadroomSummary:
    """:func:`fleet_headroom` over the enabled, signed-in accounts, read via :func:`cached_usage`.

    ``accounts`` defaults to ``agent``'s accounts in the arranged list (Claude Code's: the
    status line's dot is the room left across the Claude accounts); a slot that is not
    signed in is never fetched, and with none signed in the level is ``empty``.

    The summary returned is the line's (``once_signed_in``, :func:`fleet_headroom`): a native
    Kimi Code account counts from its sign-in on, and after its token expired. Claude Code's
    accounts are weighed as released, and so is every agent's for ``fleet.json``, which has one
    rule whoever writes it (this read, ``accounts usage``): :func:`counts_in_fleet`, on
    readings fresh enough to be the fleet's room.
    """
    listed = (
        [account for account in list_accounts() if account.agent == agent]
        if accounts is None
        else accounts
    )
    signed = signed_in_slots(listed, now=now)
    candidates = [account for account in listed if not account.disabled and account.slot in signed]
    readings = cached_usage(candidates, max_age=max_age, force=force, now=now, fetch=fetch)
    summary = fleet_headroom(candidates, readings, now=now, once_signed_in=True)
    # The two rules are one where no account waits for an opt-in of its agent's.
    released = (
        fleet_headroom(candidates, readings, now=now)
        if any(_waits_for_opt_in(account) for account in candidates)
        else summary
    )
    write_statusline_fleet(released, candidates, now=now, readings=readings)
    return summary


# --- the Claude Code status line and the sessions it reports (#287, 2c) -----------------------
#
# `asq-statusline` (aisquare.statusline, stdlib only) keeps one record per session under
# cache/statusline/. Read here they are three things: the sessions on this machine
# (`statusline_sessions`, `accounts sessions`), readings the usage endpoint need not be
# asked for (`ingest_statusline`, which `cached_usage` runs first), and, the other way,
# `fleet.json`, the fleet's figure the status line prints (`write_statusline_fleet`).

STATUSLINE_KEEP = timedelta(hours=24)
"""A record older than this is deleted when the records are read."""


def statusline_dir() -> Path:
    """Where ``asq-statusline`` keeps its records (``aisquare.statusline.record_dir``)."""
    return paths.cache_dir() / "statusline"


def _statusline_slot(config_dir: str | None) -> int | None:
    """The account a record's ``CLAUDE_CONFIG_DIR`` names: slot 1 for none or the plain
    claude's own directory, a managed slot's number, else ``None`` (not ours)."""
    if not config_dir:
        return core.DEFAULT_SLOT
    if (slot := core.managed_slot(config_dir)) is not None:
        return slot
    with contextlib.suppress(OSError, RuntimeError):
        if Path(config_dir).resolve() == core.default_config_dir().resolve():
            return core.DEFAULT_SLOT
    return None


def _at(epoch: Any) -> datetime | None:
    if isinstance(epoch, bool) or not isinstance(epoch, int | float):
        return None
    try:
        return datetime.fromtimestamp(epoch, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _statusline_session(data: Any) -> StatuslineSession | None:
    """One record as a :class:`StatuslineSession`; ``None`` for one that is not a record."""
    if not isinstance(data, dict) or not isinstance(data.get("session_id"), str):
        return None
    updated = _at(data.get("updated_at"))
    if updated is None:
        return None

    def window(name: str) -> tuple[float | None, datetime | None]:
        value = data.get(name)
        if not isinstance(value, dict):
            return None, None
        used = value.get("used_percentage")
        percent = float(used) if isinstance(used, int | float) else None
        return percent, _at(value.get("resets_at"))

    def text(key: str) -> str | None:
        value = data.get(key)
        return value if isinstance(value, str) and value else None

    def number(key: str) -> float | None:
        value = data.get(key)
        return float(value) if isinstance(value, int | float) else None

    session_percent, session_resets = window("five_hour")
    week_percent, week_resets = window("seven_day")
    return StatuslineSession(
        session_id=data["session_id"],
        updated_at=updated,
        cwd=text("cwd"),
        model=text("model"),
        config_dir=text("config_dir"),
        slot=_statusline_slot(text("config_dir")),
        fleet_agent=text("fleet_agent"),
        session_percent=session_percent,
        session_resets_at=session_resets,
        week_percent=week_percent,
        week_resets_at=week_resets,
        context_percent=number("context_percent"),
        cost_usd=number("cost_usd"),
    )


def _read_statusline_records(now: datetime) -> list[StatuslineSession]:
    """Every record in :func:`statusline_dir`, newest first; one older than
    :data:`STATUSLINE_KEEP` is deleted, and a file that is not a record skipped."""
    found: list[StatuslineSession] = []
    try:
        files = list(statusline_dir().glob("*.json"))
    except OSError:
        return []
    for file in files:
        if file.name == STATUSLINE_FLEET_FILE:
            continue
        try:
            session = _statusline_session(json.loads(file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
        if session is None:
            continue
        if now - session.updated_at > STATUSLINE_KEEP:
            with contextlib.suppress(OSError):
                file.unlink()
            continue
        found.append(session)
    return sorted(found, key=lambda session: session.updated_at, reverse=True)


def statusline_sessions(
    *, since: timedelta | None = None, now: datetime | None = None
) -> list[StatuslineSession]:
    """The Claude Code sessions that reported in the last ``since`` (all kept ones with
    ``None``), newest first, each named with its account and, for a fleet agent, its label.

    Every session carrying ``asq-statusline`` reports: hand-launched ones, and ones in a
    directory no project holds, under any config directory. Read-only but for deleting
    records older than a day.
    """
    moment = now or _now()
    sessions = [
        session
        for session in _read_statusline_records(moment)
        if since is None or moment - session.updated_at <= since
    ]
    names = {account.slot: core.label(account) for account in list_accounts()}
    agents = {session.fleet_agent for session in sessions if session.fleet_agent}
    labels: dict[str, str] = {}
    if agents:
        with contextlib.suppress(sqlite3.Error), store_session() as store:
            for agent_id in agents:
                if (row := store.get_fleet_agent(agent_id)) is not None:
                    labels[agent_id] = row.label
    return [
        session.model_copy(
            update={
                "account": names.get(session.slot) if session.slot is not None else None,
                "fleet_label": labels.get(session.fleet_agent or ""),
            }
        )
        for session in sessions
    ]


def ingest_statusline(
    accounts: Sequence[ClaudeAccount],
    *,
    max_age: float = USAGE_MAX_AGE_SECONDS,
    now: datetime | None = None,
) -> int:
    """Record, as a ``claude_usage`` sample, each account's newest status-line reading that
    is younger than ``max_age`` and newer than every sample the store holds for it; returns
    how many it recorded.

    A reading Claude Code took itself, on that account's own token, so
    :func:`cached_usage` serves it like one of its own fetches and the usage endpoint is
    asked less often. Sampled under the token the account holds NOW (``_token_fingerprint``),
    as a fetch would be: an account signed out has no sample to add. Best effort: an
    unreadable record or store records nothing.
    """
    moment = now or _now()
    newest: dict[int, StatuslineSession] = {}
    for session in _read_statusline_records(moment):
        # Both windows, or none: a sample stands for a whole reading, and one without its
        # week (a payload that left `seven_day` out) would be served as an account with
        # its week to spare, over the endpoint's reading of it spent (review of #362).
        if session.slot is None or session.session_percent is None or session.week_percent is None:
            continue
        if (moment - session.updated_at).total_seconds() > max_age:
            continue
        if session.slot not in newest:  # newest first
            newest[session.slot] = session
    recorded = 0
    if not newest:
        return recorded
    with contextlib.suppress(sqlite3.Error), store_session() as store:
        for account in accounts:
            reading = newest.get(account.slot)
            if reading is None:
                continue
            token = _token_fingerprint(account, moment)
            if token is None or store.usage_samples(account.slot, since=reading.updated_at):
                continue
            store.add_usage_sample(
                UsageSample(
                    slot=account.slot,
                    fetched_at=reading.updated_at,
                    session_percent=reading.session_percent,
                    session_resets_at=reading.session_resets_at,
                    week_percent=reading.week_percent,
                    week_resets_at=reading.week_resets_at,
                    token_fingerprint=token,
                )
            )
            recorded += 1
    return recorded


def statusline_sites(
    slots: Sequence[int] | None = None,
    *,
    action: Literal["status", "install", "uninstall"] = "status",
    wrap: bool = False,
) -> list[StatuslineSite]:
    """Each account's ``statusLine`` (every account, or those in ``slots``), after ``action``.

    ``install`` sets ``asq-statusline`` where none is set, and with ``wrap`` around a
    command the user set; a status line it did not write is otherwise left alone and
    reported ``foreign``. ``uninstall`` takes out only what it wrote, putting a wrapped
    command back as it was. A settings file two accounts share (``[accounts] share``
    links it) is acted on once. One account's failure is its row's ``error``; the rest go on.
    """
    # The agents whose account holds a ``settings.json`` of this shape (Claude Code's): another
    # agent's home has none to write a status line into.
    chosen = [
        account
        for account in list_accounts()
        if core.kind(account.agent).shares_settings and (slots is None or account.slot in slots)
    ]
    sites: list[StatuslineSite] = []
    seen: dict[str, int] = {}
    for account in chosen:
        path = account.config_dir / get_adapter(account.agent).settings_name
        key = os.path.realpath(path)
        base = {"slot": account.slot, "account": core.label(account), "settings_path": str(path)}
        if key in seen:
            sites.append(StatuslineSite(**base, state="shared", theirs=f"slot {seen[key]}"))
            continue
        seen[key] = account.slot
        before = agent_core.statusline_entry(account.config_dir)
        try:
            if action == "install":
                after = agent_core.install_statusline(account.config_dir, wrap=wrap)
                statusline_dir().mkdir(parents=True, exist_ok=True)
            elif action == "uninstall":
                agent_core.remove_statusline(account.config_dir)
                after = agent_core.statusline_entry(account.config_dir)
            else:
                after = before
        except Exception as exc:  # one account's file; the rest still go
            sites.append(
                StatuslineSite(**base, state=before.kind, theirs=before.theirs, error=str(exc))
            )
            continue
        sites.append(
            StatuslineSite(
                **base,
                state=after.kind,
                theirs=after.theirs,
                changed=(after.kind, after.theirs) != (before.kind, before.theirs),
                note=after.note,
            )
        )
    return sites


def write_statusline_fleet(
    summary: HeadroomSummary,
    accounts: Sequence[ClaudeAccount],
    *,
    now: datetime | None = None,
    readings: Mapping[Any, ClaudeUsage] | None = None,
) -> None:
    """``fleet.json`` for ``asq-statusline``: the fleet's share left, how many accounts, and
    each account's name by its directory. Only where the status line has run or been
    installed (its directory exists), and best effort: the line goes without it.

    Not written when one of the ``readings`` the summary came from is short for this
    process's locked Keychain alone (:func:`locked_here`): an SSH session's asq would put
    its blind figure over the one the Mac's asq wrote, every agent's status line with it."""
    if readings is not None and any(locked_here(reading) for reading in readings.values()):
        return
    directory = statusline_dir()
    if not directory.is_dir():
        return
    labels = {os.path.realpath(account.config_dir): core.label(account) for account in accounts}
    # The plain claude's own directory: Claude Code's number 1, never another agent's account
    # in that number (#106).
    plain = next(
        (a for a in accounts if a.slot == core.DEFAULT_SLOT and core.kind(a.agent).legacy_slots),
        None,
    )
    if plain is not None:
        labels[""] = core.label(plain)
    data = {
        "percent_left": summary.percent_left,
        "week_percent_left": summary.week_percent_left,
        "accounts": summary.usable,
        "labels": labels,
        "updated_at": (now or _now()).timestamp(),
    }
    with contextlib.suppress(OSError):
        temporary = directory / f".{STATUSLINE_FLEET_FILE}.{os.getpid()}.tmp"
        temporary.write_text(json.dumps(data), encoding="utf-8")
        os.replace(temporary, directory / STATUSLINE_FLEET_FILE)


# --- the refusal memory (#277) -------------------------------------------------------------------
#
# A 429 is an answer the usage endpoint may not give: a family week it does not send, a
# window it reads under the line while the account refuses. So every ``rate_limit``
# StopFailure leaves a mark in ``team_meta`` — ``account_limit:<agent>:<slot>:<window>`` = the
# reset the message named — and :func:`headroom_choice` skips an account whose mark is still in
# the future: always for the windows every model shares (``session``, ``weekly``), and for a
# family's (``opus``, ``sonnet``) when the agent is of that family. No migration: a mark is
# a ``team_meta`` row, and one whose reset has passed is simply not read.
#
# A mark is its account's, by agent and number (#106): a Claude Code account and a Codex account
# in one number (a 0.9.2 rollback's) each have their own. A mark from before 0.10.3,
# ``account_limit:<slot>:<window>``, names no agent and is read as Claude Code's; Claude Code's
# next mark in that window replaces it, as one key replaced the last before. Nothing is rewritten.

LIMIT_MARK_PREFIX = "account_limit:"
"""``team_meta`` key prefix of a limit mark: ``account_limit:<agent>:<slot>:<window>``, or, from
before 0.10.3, ``account_limit:<slot>:<window>`` (Claude Code's)."""


@dataclass(frozen=True)
class LimitMark:
    """One remembered limit: the account refused (``how = "refused"``) or a live reading saw
    a family week spent (``"read"``) at ``at``, until ``until``."""

    slot: int
    window: str
    until: datetime
    at: datetime
    how: str = "refused"
    agent: str = AGENT
    """Whose account it is: with ``slot``, its :data:`AccountKey`."""

    def blocks(self, family: str | None) -> bool:
        """Whether it shuts the account to an agent of ``family``: a window every model
        shares blocks everyone; a family's only that family (an unknown word is shared), and
        an agent whose family is not on record (:data:`UNKNOWN_FAMILY`), which may run it."""
        return self.window not in _FAMILIES or family in (self.window, UNKNOWN_FAMILY)

    def describe(self, *, now: datetime) -> str:
        """``weekly limit until Mon 00:00 (in 2d 4h), refused 10:42``."""
        until = self.until.astimezone()
        at = self.at.astimezone().strftime("%H:%M")
        distance = core.format_reset(self.until, now=now, clock=False)
        return (
            f"{self.window} limit until {until.strftime('%a %H:%M')} ({distance}), {self.how} {at}"
        )


def _write_limit(
    store: ContextStore,
    slot: int,
    window: str,
    until: datetime,
    *,
    how: str,
    now: datetime | None = None,
    agent: str = AGENT,
) -> None:
    value = {"until": until.isoformat(), "at": (now or _now()).isoformat(), "how": how}
    store.set_meta(f"{LIMIT_MARK_PREFIX}{agent}:{slot}:{window.lower()}", json.dumps(value))
    if agent == _unnamed_marks_agent():  # it replaces its mark from before 0.10.3 there, if any
        store.delete_meta(f"{LIMIT_MARK_PREFIX}{slot}:{window.lower()}")


def _has_month(reading: ClaudeUsage | None) -> bool:
    """Whether ``reading`` is an answer with a monthly window: Kimi's alone have one."""
    return reading is not None and reading.available and reading.window(MONTH_WINDOW) is not None


def _lift_monthly(
    store: ContextStore, accounts: Sequence[ClaudeAccount], readings: Mapping[int, ClaudeUsage]
) -> None:
    """Drop the monthly limit mark of each slot whose reading shows its month under 100 %
    (decision 32): a Kimi monthly quota refreshes with a billing cycle Kimi names no date for,
    so its mark is held to a bound (``claude_kimi.WINDOW_BOUNDS``) that a reading of a fresh
    month ends sooner. A Kimi-backed Claude Code slot's and a Kimi Code CLI slot's alike."""
    from aisquare.core.agent_adapters import claude_kimi

    for account in accounts:
        reading = readings.get(account.slot)
        if reading is None or not reading.available:
            continue
        month = reading.window(MONTH_WINDOW)
        if month is not None and month.used_percent is not None and month.used_percent < 100:
            store.delete_meta(
                f"{LIMIT_MARK_PREFIX}{account.agent}:{account.slot}:{claude_kimi.MONTHLY}"
            )
            if account.agent == _unnamed_marks_agent():  # its mark from before 0.10.3, if any
                store.delete_meta(f"{LIMIT_MARK_PREFIX}{account.slot}:{claude_kimi.MONTHLY}")


def remember_limit(
    slot: int | None,
    window: str | None,
    until: datetime | None,
    *,
    now: datetime | None = None,
    agent: str = AGENT,
) -> None:
    """Remember that ``agent``'s account ``slot`` refused with a ``window`` limit lifting at
    ``until``.

    Called on every ``rate_limit`` StopFailure (``services.hooks.turn_failed``), with the
    agent the session runs. Nothing to remember without all three: a 429 that names no reset
    (an API key's throttle) leaves no mark, as it leaves no reset on the row. Best effort: a
    store that cannot be written costs the memory, never the hook.
    """
    if slot is None or not window or until is None:
        return
    with contextlib.suppress(sqlite3.Error), store_session() as store:
        _write_limit(store, slot, window, until, how="refused", now=now, agent=agent)


def _unnamed_marks_agent() -> str:
    """Whose a mark from before 0.10.3 is: the agent whose slots aisquare kept before any other
    agent had slots (``AgentAccounts.legacy_slots``, Claude Code's), as every other record from
    then that names no agent is read."""
    return next((agent for agent in core.account_agents() if core.kind(agent).legacy_slots), AGENT)


def _mark_key(key: str) -> tuple[str, str, str]:
    """A mark's row key read as (agent, number, window): one from before 0.10.3 names no agent
    (``account_limit:<slot>:<window>``) and is Claude Code's (:func:`_unnamed_marks_agent`)."""
    rest = key.removeprefix(LIMIT_MARK_PREFIX)
    first, _, after = rest.partition(":")
    if first.isdigit():
        return _unnamed_marks_agent(), first, after
    slot_text, _, window = after.partition(":")
    return first, slot_text, window


def provider_limit_notice(
    slot: int | None,
    message: str | None,
    *,
    now: datetime | None = None,
    agent: str | None = None,
) -> core.LimitNotice | None:
    """A Kimi quota message (``core.kimi_limit_notice``), from a Kimi-backed Claude Code slot
    or a Kimi Code CLI one, as a notice whose reset is the slot's own reading on record, when
    one is (no request: a hook's read); ``None`` for any other message, and for a message of
    any other slot or of one that cannot be found (#824's review, NIT 12), which
    :func:`core.parse_limit_notice` reads as it always did. A Kimi Code CLI slot is one whose
    agent's limits come from its errors (``AgentAccounts.limits_from_errors``): its every
    request is Kimi's, where an Anthropic slot's turn that failed with such words is not. So a
    Kimi session whose slot is gone gets no reset at all, where it got the window's bound: the
    trade, as its message cannot be told from an Anthropic slot's. The slot is ``agent``'s (the
    session's: another agent may hold the same number), any agent's when ``None``. A store
    that cannot be read costs the reading: the reset is then the window's bound.

    An Amazon Ergo slot's throttle (Bedrock's ``ThrottlingException``) is a notice of its
    per-minute window, lifting a minute on (``core.ergo_limit_notice``), on that slot alone."""
    from aisquare.core.agent_adapters import claude_ergo, claude_kimi, claude_provider

    kimi = claude_kimi.limit_window(message) is not None
    if not kimi and claude_ergo.limit_window(message) is None:
        return None
    account = core.find_account(slot, agent) if slot is not None else None
    if account is None or (
        core.provider_fingerprint(account) is None
        and not core.kind(account.agent).limits_from_errors
    ):
        return None
    moment = now or _now()
    if not kimi:
        if not claude_provider.is_ergo(account):
            return None
        return core.ergo_limit_notice(message, now=moment)
    reading: ClaudeUsage | None = None
    with contextlib.suppress(sqlite3.Error, OSError):
        reading = _on_record([account], max_age=LAST_GOOD_LOOKBACK.total_seconds(), now=moment).get(
            account.slot
        )
    return core.kimi_limit_notice(message, now=moment, reading=reading)


def unnamed_limit_notice(
    slot: int | None, *, agent: str, now: datetime | None = None
) -> core.LimitNotice | None:
    """A quota error on ``agent``'s slot whose words name no window, for an agent whose limits
    come from its errors (``AgentAccounts.limits_from_errors``: Kimi Code's): the window the
    slot's ``/usages`` shows spent now, with its reset, else a short mark
    (``core.unnamed_limit_notice``), so the next automatic pick does not take the slot straight
    back. One read of the slot's usage, from the hook (the reading on record when that read
    fails); ``None`` for another agent, and for a slot that cannot be found."""
    try:
        if not core.kind(agent).limits_from_errors:
            return None
    except ValueError:
        return None
    account = core.find_account(slot, agent) if slot is not None else None
    if account is None:
        return None
    moment = now or _now()
    reading: ClaudeUsage | None = None
    with contextlib.suppress(Exception):  # best effort: the mark is made all the same
        reading = usage(account, now=moment)
    if reading is None or not reading.available:
        with contextlib.suppress(sqlite3.Error, OSError):
            reading = _on_record(
                [account], max_age=LAST_GOOD_LOOKBACK.total_seconds(), now=moment
            ).get(account.slot)
    return core.unnamed_limit_notice(reading, now=moment)


def limit_marks(*, now: datetime | None = None) -> dict[AccountKey, list[LimitMark]]:
    """Every limit mark still in force at ``now``, by its account's agent and number; ``{}``
    when the store cannot be read (a pick then reads usage as it did before #277)."""
    moment = now or _now()
    try:
        with store_session() as store:
            rows = store.list_meta(LIMIT_MARK_PREFIX)
    except sqlite3.Error:
        return {}
    marks: dict[AccountKey, list[LimitMark]] = {}
    for key, raw in rows.items():
        agent, slot_text, window = _mark_key(key)
        try:
            data = json.loads(raw)
            mark = LimitMark(
                slot=int(slot_text),
                window=window,
                until=datetime.fromisoformat(data["until"]),
                at=datetime.fromisoformat(data["at"]),
                how=str(data.get("how", "refused")),
                agent=agent,
            )
        except (ValueError, KeyError, TypeError):
            continue
        if mark.until > moment:
            marks.setdefault((mark.agent, mark.slot), []).append(mark)
    return marks


def marks_on(
    account: ClaudeAccount, marks: Mapping[AccountKey, Sequence[LimitMark]]
) -> Sequence[LimitMark]:
    """``account``'s own marks among ``marks`` (:func:`limit_marks`): never another agent's
    account's in its number."""
    return marks.get(account_key(account), ())


_NOTHING_TO_PICK = "headroom: no enabled, signed-in account to pick from"

_UNREAD_ROOM: frozenset[UsageCause] = frozenset(
    {
        UsageCause.not_reported,
        UsageCause.unreachable,
        UsageCause.http_error,
        UsageCause.turned_away,
        UsageCause.bad_answer,
        UsageCause.read_failed,
        UsageCause.rate_limited,
        UsageCause.tls_bundle,
        UsageCause.tls_cert,
        UsageCause.token_expired,
    }
)
"""The readings with no figures that still leave an account room when it has no limit mark
(:func:`headroom_decision`), for a provider-backed slot and an agent whose limits come from its
errors (``AgentAccounts.limits_from_errors``): nothing said of its login or its quota, nor held
against it (``turned_away``: Kimi took the key and said why it would not answer). A token past
its expiry is one its agent renews in the session the pick starts (a Kimi Code CLI slot idle
past the token's life; a Console key never expires). Not ``key_refused``, ``plan_refused`` or
``token_rejected`` (every request on it would fail) nor ``token_missing`` (no login)."""

PICK_MAX_AGE_SECONDS = 60.0
"""How old a reading a LAUNCH's headroom pick may use (:func:`choose`): one minute.

``pick = "headroom"`` is the default since 0.8.1, so every ``fleet spawn`` and
``aisquare claude`` walks that rung, and read live it sent one request per account each
time, a second after the sidebar had read them too (review of #261, m1). A minute is the
sidebar's own tick, so a burst of spawns, or a spawn after the sidebar's or the page's
read, is served by one reading; a spawn DURING such a read reads the slots it holds itself
rather than wait on them (one request more each: review of #485, round 4). It is the only
age rule a pick has. And a five-hour window moves a point or two a minute
under the heaviest use, far less than the room under ``switch_at`` a pick looks for;
the cache's five minutes could start an agent on an account that crossed the line since.
A hand-over after a limit still reads live (:func:`choose_for_handover`); one before the
limit (``[accounts] before_limit``) reads this deep, as a launch does."""


@dataclass(frozen=True)
class HeadroomDecision:
    """:func:`headroom_decision`'s answer: the account, the notes, and whether a reading
    decided it."""

    account: ClaudeAccount | None
    notes: list[str]
    measured: bool = True
    """``False`` when ``account`` was taken with no reading to go by: an account that could
    not be measured keeps its place (``unread_keeps_place``), it is not a full one."""
    why: str = ""
    """What put the agent there when the balanced pick chose (:func:`balanced_pick`):
    ``fair share 3/5 · resets Sat · low tier``; ``""`` for any other answer."""
    readings: Mapping[AccountKey, ClaudeUsage] = field(default_factory=dict)
    """The readings it decided by, as read (agent and number → reading): what the launch's
    account rung decides by again, with no second read (:attr:`AgentPick.readings`)."""


def headroom_choice(
    accounts: Sequence[ClaudeAccount],
    *,
    switch_at: int,
    exclude: Iterable[int] = (),
    fetch: Fetch | None = None,
    now: datetime | None = None,
    least_bad: bool = True,
    max_age: float | None = None,
    family: str | None = None,
    prefer: str = "priority",
    balance: Balance | None = None,
) -> tuple[ClaudeAccount | None, list[str]]:
    """The account with headroom, and the notes that say how it was picked
    (:func:`headroom_decision`, an account that cannot be read skipped)."""
    decision = headroom_decision(
        accounts,
        switch_at=switch_at,
        exclude=exclude,
        fetch=fetch,
        now=now,
        least_bad=least_bad,
        max_age=max_age,
        family=family,
        prefer=prefer,
        balance=balance,
    )
    return decision.account, decision.notes


def headroom_decision(
    accounts: Sequence[ClaudeAccount],
    *,
    switch_at: int,
    exclude: Iterable[int] = (),
    fetch: Fetch | None = None,
    now: datetime | None = None,
    least_bad: bool = True,
    max_age: float | None = None,
    family: str | None = None,
    prefer: str = "priority",
    unread_keeps_place: bool = False,
    balance: Balance | None = None,
    known: Mapping[AccountKey, ClaudeUsage] | None = None,
) -> HeadroomDecision:
    """The account with headroom, and the notes that say how it was picked.

    ``family`` is the agent's model family, when known: that family's week counts
    (:func:`headroom_percent`), and so does its limit mark. An account with a limit
    mark still in force (:func:`limit_marks`) is skipped with a note and never read.
    ``prefer = "reset-soonest"`` takes, among the accounts under ``switch_at``, the one
    whose week resets first, priority breaking ties (#277). ``prefer = "auto"``
    (``AccountsSettings.order`` while ``auto_usage`` is on, OA10) is the balanced pick's
    ``auto`` order where a ``balance`` is given; where none is (the cross-agent hand-off),
    ``reset-soonest``'s rule by the reset that order compares (:func:`_auto_reset`): a Kimi
    Code plan's month, where it has no week. The agent rung never asks for it: the person's
    order picks the agent (:func:`agent_pick`).

    ``least_bad=False`` withholds the "every account is over the line, take
    the one with the most room" answer: right for a spawn, it is what made two
    exhausted accounts hand an agent back and forth for a whole window when
    applied by the automatic hand-over (review of #205, second round).

    Candidates are the enabled, signed-in accounts in priority order, minus
    ``exclude`` (the account a hand-over is leaving). Their usage is read
    concurrently, so a pick costs one round trip, not one per account: every
    candidate now (:func:`read_usage`) by default — a hand-over is moving an
    agent off a full account — or, given ``max_age`` (a launch:
    :data:`PICK_MAX_AGE_SECONDS`), through :func:`cached_usage`, and then not at
    all for a single candidate, which is the answer whatever it reads (with
    ``least_bad``). The rule: the FIRST candidate under ``switch_at``
    percent of the fuller of its two windows (:func:`headroom_percent`: a
    spent week is no room, however empty the five hours read) — priority order
    is the operator's preference, and an account with room keeps it — else the
    candidate with the lowest usage, because "every account is nearly out"
    still has a least bad answer. An account whose usage cannot be read is
    skipped and named; ``None`` when nothing could be measured, so the
    caller's next rung decides. A stale token's refresh is never started or
    waited for here (``refresh=False``), nor is any other read of the usage
    under way in this process: a stale token's account is skipped, or decided
    by its kept reading, and the next read that can wait refreshes it; an
    account another call is reading is read by the pick itself, without
    waiting (:func:`cached_usage`).

    ``balance`` (#35) replaces that first-under-the-line rule with the balanced pick
    (:func:`balanced_pick`): among the accounts read under the line, the one its capacity
    left, its fair share of the live fleet and the tier of the agent being placed (``balance``,
    read by :func:`balance_for`) say, the reason in :attr:`HeadroomDecision.why` and the
    note. A launch's account rung and a hand-over pass it (:func:`choose`,
    :func:`choose_for_handover`); the agent rung and the cross-agent hand-off, which choose
    an AGENT by the order, do not. ``known`` is readings already taken for every candidate
    (the agent rung's, :attr:`AgentPick.readings`): decided by, with no read of its own.

    Every account is weighed by its own reading, signed-in answer and limit marks, by its agent
    and number (:data:`AccountKey`): a Claude Code account and a Codex account in one number (a
    0.9.2 rollback's) are read apart (:func:`by_account`), so each is measured (#106).
    ``exclude`` names numbers of ``accounts``' one agent (a hand-over's own accounts).

    ``unread_keeps_place`` is the launch's AGENT rung's rule (:func:`agent_pick`, review
    of #14, M1): an account that could not be read is *unmeasured*, not *full*, so it keeps
    its place in the order and only an account measured over the line, or one a limit mark
    or a spent family week shuts, gives its place to a later one. The expired token that
    an idle Claude Code account normally reads (a session on it refreshes it) must not hand
    the launch to another agent. ``measured`` on the answer says which kind of account was
    taken. ``prefer = "reset-soonest"`` compares the readings it has: an unmeasured account
    ahead of them is not passed over for a measured one, and is not preferred either.

    An account the usage endpoint asked to wait (F1 of #400), or whose last read failed,
    is not asked again, by a launch or a hand-over: the pick decides by its newest reading
    recorded inside the pick's own window (``max_age``: :data:`PICK_MAX_AGE_SECONDS` for a
    launch, :data:`USAGE_MAX_AGE_SECONDS` for a hand-over's live read), and says so, with
    its age. An older one is no live figure and is never picked by, with one exception that
    usage only rising within a window makes sound: a kept reading OVER the ``switch_at``
    line with no window reset since is a floor, so the account counts as full and is
    passed over (the note gives the reading's age). Any other old reading, one under the
    line or from before a reset, leaves the account unread (skipped, or, for the launch's
    agent rung, keeping its place: ``unread_keeps_place``). An agent that reads its usage
    offline (Codex's, off its rollout) has readings of that kind always, and its age is the
    age of the rollout record it was read from: over the line with no window reset since,
    it counts as full the same way.
    """
    skip = set(exclude)
    signed = signed_in_keys(accounts, now=now)
    candidates = [
        account
        for account in accounts
        if not account.disabled and account.slot not in skip and account_key(account) in signed
    ]
    if not candidates:
        return HeadroomDecision(None, [_NOTHING_TO_PICK])
    moment = now or _now()
    marks = limit_marks(now=moment)
    notes: list[str] = []
    open_ones: list[ClaudeAccount] = []
    for account in candidates:
        mark = next((m for m in marks_on(account, marks) if m.blocks(family)), None)
        if mark is None:
            open_ones.append(account)
        else:
            notes.append(f"headroom: {core.label(account)} skipped — {mark.describe(now=moment)}")
    if not open_ones:
        notes.append("headroom: every account is at a limit it named — the default decides")
        return HeadroomDecision(None, notes)
    candidates = open_ones
    # Never waiting on a stale token's refresh, nor on a fetch lock another call holds
    # (``refresh=False``): the launch, spawn or hand-over behind the pick would, up to a
    # minute and saying nothing (review of #485: m1, rounds 2 and 3).
    readings: dict[AccountKey, ClaudeUsage]
    if known is not None and all(account_key(account) in known for account in candidates):
        readings = {account_key(account): known[account_key(account)] for account in candidates}
    elif max_age is None:
        readings = by_account(
            candidates, lambda batch: read_usage(batch, now=now, fetch=fetch, refresh=False)
        )
    elif len(candidates) == 1 and least_bad:
        return HeadroomDecision(
            candidates[0], [*notes, *_over_the_line(candidates[0], switch_at, now=now)]
        )
    else:
        readings = by_account(
            candidates,
            lambda batch: cached_usage(batch, max_age=max_age, now=now, fetch=fetch, refresh=False),
        )
    read = dict(readings)
    readings = dict(readings)
    window = timedelta(seconds=max_age if max_age is not None else USAGE_MAX_AGE_SECONDS)
    full_by_age: set[AccountKey] = set()
    # The accounts counted as full by a reading too old to be the figure now (a kept reading's
    # floor, an offline reading past the window, `full_by_age` the first kind): at least that
    # used, not exactly, which the every-account-is-over-the-line answer must not forget.
    floors: set[AccountKey] = set()
    # A kept reading — the last good figure a failed read shows (F1 of #400), or a slot the
    # endpoint asked to wait — is never taken for a live one: the pick decides by it only
    # while it is inside the pick's own window and neither window has reset since, and
    # otherwise skips it with a note that says how old it is (review of #408, MAJ-1).
    # A hand-over reads live, so its failure arrives bare (no kept figure on it): the same
    # rule applies to the reading on record behind it.
    kept = [
        account
        for account in candidates
        if is_kept(readings[account_key(account)])
        or not (
            readings[account_key(account)].available or readings[account_key(account)].needs_login
        )
    ]
    said: set[AccountKey] = set()  # accounts whose one note is the kept rule's below
    if kept:
        moment = now or _now()
        # A slot whose Keychain is locked here is picked by what the Mac's asq recorded for
        # its login (`_logins`), by the same rule: only inside the pick's own window.
        on_record = by_account(
            kept,
            lambda batch: _recorded_usage(
                batch,
                _logins(batch, moment),
                since=moment - LAST_GOOD_LOOKBACK,
                now=moment,
                current=False,
            ),
        )
        for account in kept:
            key = account_key(account)
            reading = readings[key]
            why = (
                rate_limited_until_text(reading.rate_limited_until)
                if reading.rate_limited
                else reading.last_failed_reason or reading.reason or "the last read failed"
            )
            last = on_record.get(key)
            taken = last.fetched_at if last is not None else None
            if (
                last is not None
                and taken is not None
                and taken >= moment - window
                and not (_has_reset(last, moment))
            ):
                readings[key] = last
                whose = f", {VIA_THE_MAC}" if last.recorded_elsewhere else ""
                notes.append(
                    f"headroom: {core.label(account)} {why} — picked by its reading from "
                    f"{describe_age(taken, now=moment)}{whose}"
                )
                said.add(key)  # its one note: no "read via the Mac's asq" beside it
                continue
            bound = _floor(last, moment) if last is not None else None
            at_least = headroom_percent(bound, family) if bound is not None else None
            if bound is not None and taken is not None and at_least and at_least >= switch_at:
                # Usage only rises within a window: what this reading showed of a window that
                # has not reset since is a floor, so an account over the line then is over it
                # now, however old the reading (a floor is no live figure, but it is enough to
                # know the account is full). An older reading UNDER the line says nothing of
                # now, and falls to the rule below: unread.
                readings[key] = bound
                full_by_age.add(key)
                notes.append(
                    f"headroom: {core.label(account)} {why} — its reading from "
                    f"{describe_age(taken, now=moment)} is over the {switch_at}%-used line "
                    f"{_floor_words(last, family, moment)}, so it counts as full"
                )
                continue
            if taken is None and not is_kept(reading):
                continue  # a bare failure with nothing on record: its own reason says it all
            if taken is None:
                age = "no reading on record to pick by"
            elif last is not None and _has_reset(last, moment):
                age = (
                    f"its last reading is from {describe_age(taken, now=moment)}, "
                    "and a window has reset since"
                )
            else:
                age = (
                    f"its last reading is from {describe_age(taken, now=moment)}, "
                    "too old to pick by"
                )
            readings[key] = ClaudeUsage(
                available=False,
                reason=f"{why}; {age}",
                cause=reading.cause,
                fix=reading.fix,
                rate_limited=reading.rate_limited,
                rate_limited_until=reading.rate_limited_until,
            )
    measured: list[tuple[ClaudeAccount, float | None]] = []
    for account in candidates:
        key = account_key(account)
        reading = readings[key]
        percent = headroom_percent(reading, family)
        week = family_week(reading, family)
        if week is not None and week[1] >= 100:
            # Spent for this agent's family (any family's, its own not on record): it refuses
            # the first request, so it is no answer at all, not even the least bad one a
            # switch by hand takes (P0-W3c).
            notes.append(f"headroom: {core.label(account)} skipped — its {week[0]} week is spent")
        elif percent is not None:
            measured.append((account, percent))
            if (
                key not in said
                and not is_kept(reading)
                and (via := describe_via(reading, now=now)) is not None
            ):
                notes.append(f"headroom: {core.label(account)} read {via}")
            recorded = reading.fetched_at
            if (
                percent >= switch_at
                and recorded is not None
                and recorded < moment - window
                and key not in full_by_age
            ):
                # An agent that reads its usage offline (Codex: its rollout's newest record)
                # has no live figure to wait for: a window that has not reset since is a
                # floor under the account now, whatever the age the reading says.
                floors.add(key)
                notes.append(
                    f"headroom: {core.label(account)} — its reading from "
                    f"{describe_age(recorded, now=moment)} is over the {switch_at}%-used line "
                    f"{_floor_words(reading, family, moment)}, so it counts as full"
                )
        elif reading.available and reading.spend is not None:
            # A pay-per-token slot (an Amazon Ergo slot on Bedrock): no window to fill, only a
            # bill. Its throttles and a refused key come as limit marks and a refused key, an
            # account with either in force passed over above, so it has room, unmeasured, in
            # its place in the order.
            measured.append((account, None))
            notes.append(
                f"headroom: {core.label(account)} — pay per token ({reading.spend.said}), and "
                "no limit mark: counted as having room"
            )
        elif reading.cause in _UNREAD_ROOM and (
            claude_provider.is_provided(account) or core.kind(account.agent).limits_from_errors
        ):
            # A provider-backed slot (Kimi's, Ergo's: is_provided, not is_kimi, as an Ergo
            # slot's throttles are limit marks too), or a Kimi Code CLI one, with no figures
            # now: none reported for its key (a 404, no window), or none taken (an edge's 403,
            # a 5xx, a timeout, no network, a CLI slot's token its next session renews). Its
            # limits come from the errors its sessions hit, and an account with one in force
            # was passed over above, so it has room. Unmeasured, it keeps its place in the order
            # (manager's decisions, board seq 31237 and 31309). Never a key Kimi refused
            # (``key_refused``), which an automatic pick has left out before this.
            measured.append((account, None))
            notes.append(
                f"headroom: {core.label(account)} — {reading.reason or 'no reading'}, and no "
                "limit mark: counted as having room"
            )
        elif unread_keeps_place:
            measured.append((account, None))
            notes.append(
                f"headroom: {core.label(account)} could not be read — "
                f"{reading.reason or 'no reading'}; unmeasured is not full, so it keeps its place"
            )
        else:
            notes.append(
                f"headroom: {core.label(account)} skipped — {reading.reason or 'no reading'}"
            )
    if not measured:
        notes.append("headroom: no account's usage could be read — the default decides")
        return HeadroomDecision(None, notes, readings=read)
    summary = " · ".join(
        describe_headroom(a, readings[account_key(a)], family)
        if pct is not None
        else f"{core.label(a)} unread"
        for a, pct in measured
    )
    under_line = [(a, pct) for a, pct in measured if pct is None or pct < switch_at]
    first_under = under_line[0] if under_line else None
    read_under = [a for a, pct in under_line if pct is not None]
    if balance is not None and read_under and not unread_keeps_place:
        # The balanced pick (#35), where fill-first took the first account under the line. A
        # balance is one agent's (:func:`balance_for`), so its seats' numbers are their own.
        seats = [
            seat_of(a, readings[account_key(a)], balance=balance, family=family, plan=_plan_of(a))
            for a in read_under
        ]
        placed = balanced_pick(
            seats,
            balance.tier,
            now=moment,
            soonest=prefer == "reset-soonest",
            auto=prefer == "auto",
            names={a.slot: core.label(a) for a in read_under},
        )
        chosen = next(a for a in read_under if a.slot == placed.slot)
        notes.append(f"headroom: {summary} — {pick_name(chosen)} ({placed.reason})")
        return HeadroomDecision(chosen, notes, why=placed.reason, readings=read)
    if (
        prefer in ("reset-soonest", "auto")
        and len(read_under) > 1
        and first_under is not None
        and first_under[1] is not None
    ):
        never = datetime.max.replace(tzinfo=UTC)
        span = WEEK_WINDOW
        if prefer == "auto":
            soonest = min(read_under, key=lambda a: _auto_reset(readings[account_key(a)], family))
            span = _reset_span(readings[account_key(soonest)])
        else:
            soonest = min(
                read_under, key=lambda a: readings[account_key(a)].week_resets_at or never
            )
        if soonest is not first_under[0]:
            notes.append(
                f"headroom: {summary} — {core.label(soonest)}'s {span} resets first of those "
                f"under the {switch_at}%-used line"
                # A spawn's note the app toasts: the setting in its words (manager #5655).
                + (
                    prog.shell_advice(" (auto_usage = true)", app=" (automatic usage management)")
                    if prefer == "auto"
                    else prog.shell_advice(
                        " (prefer = reset-soonest)", app=" (prefer: the week that resets soonest)"
                    )
                )
            )
            return HeadroomDecision(soonest, notes, readings=read)
    if first_under is not None:
        under, under_percent = first_under
        notes.append(
            f"headroom: {summary} — {core.label(under)} is first under the {switch_at}%-used line"
            if under_percent is not None
            else f"headroom: {summary} — {core.label(under)} is first in the order and no "
            f"account measured over the {switch_at}%-used line is ahead of it"
        )
        return HeadroomDecision(under, notes, measured=under_percent is not None, readings=read)
    if not least_bad:
        notes.append(
            f"headroom: {summary} — every account is over the {switch_at}%-used line; "
            "nothing to switch to"
        )
        return HeadroomDecision(None, notes, readings=read)
    # A floor is a lower bound of use, not a figure: a live reading beats it however the two
    # compare (before a floor counted, it was unread and the live one won), and the floors
    # compete among themselves only when no account has a live reading (review r23 of #113,
    # tester-23's observation i).
    floors |= full_by_age
    over = [(a, p) for a, p in measured if p is not None]
    live = [(a, p) for a, p in over if account_key(a) not in floors]
    least, pct = min(live or over, key=lambda pair: pair[1])
    left = max(0, 100 - pct)
    taken_at = readings[account_key(least)].fetched_at
    if account_key(least) in floors and taken_at is not None:
        age = describe_age(taken_at, now=moment)
        room = f"has the most room by its reading from {age} ({left:.0f}% left at most)"
    else:
        room = f"has the most room ({left:.0f}% left)"
    notes.append(
        f"headroom: {summary} — every account is over the {switch_at}%-used line; "
        f"{core.label(least)} {room}"
    )
    return HeadroomDecision(least, notes, readings=read)


def _over_the_line(account: ClaudeAccount, switch_at: int, *, now: datetime | None) -> list[str]:
    """For the one account a launch takes without asking: the note the pick of several gives
    when every account is over the line, when the cache already says so of this one — its
    newest reading recorded in the last :data:`USAGE_MAX_AGE_SECONDS` for the token it holds
    now. Nothing is fetched; no reading, no note (review of #261, N4)."""
    moment = now or _now()
    since = moment - timedelta(seconds=USAGE_MAX_AGE_SECONDS)
    logins = _logins([account], moment)
    reading = _recorded_usage([account], logins, since=since, now=moment).get(account.slot)
    percent = headroom_percent(reading) if reading is not None else None
    if reading is None or percent is None or percent < switch_at:
        return []
    return [
        f"headroom: {describe_headroom(account, reading)} — every account is over the "
        f"{switch_at}%-used line; {core.label(account)} has the most room "
        f"({max(0, 100 - percent):.0f}% left)"
    ]


# --- the balanced pick (0.10.2, #35) ------------------------------------------------------------
#
# Fill-first, the first account in priority order under ``switch_at``, sent every launch to one
# account until it crossed the line: on the owner's Mac, 25 of 26 agents on a Max 20x account at
# 45% of its week while three Max 5x accounts sat at 0-4%. The pick below spreads them by what
# each account can still give, and there is no setting for it. What stays as it was: the line
# (an account over ``switch_at`` is no candidate), the explicit rungs (``--account``, a role
# binding, a project default), disabled accounts, and agents already running, which stay where
# they are (a hand-over on a limit, ``on_limit = "switch"``, moves one, as before).
#
# :func:`balanced_pick` is pure: it is given each account's figures as a :class:`Seat` and
# returns a :class:`Placement`. :func:`balance_for` reads what it needs (the live fleet rows, the
# boards' ``--needs``, the status line's sessions), and :func:`headroom_decision` calls the pick
# where it took the first account under the line.

Tier = Literal["high", "normal", "low"]
"""How an agent weighs on the pick (:func:`agent_tier`): ``high`` goes where the runway is
longest, ``low`` where the week resets soonest with room left, ``normal`` by room alone."""

HIGH_TIER_ROLES = frozenset({"manager", "bossman", "captain"})
"""Roles whose agents are always ``high``: the ones the rest of the fleet waits on."""

LOW_TIER_ROLES = frozenset({"tester", "reviewer", "validator", "ui-tester", "runner"})
"""Roles whose agents are ``low``: short, checking work that spends quota soon to reset as well
as any (``runner`` is the tester's older name)."""

PLAN_UNITS = core.PLAN_UNITS
"""Capacity units per Claude Code plan, as ``accounts list`` names it (``subscription_label``):
a Max 5x is one unit, a Max 20x four, a Pro about a fifth. A plan an agent does not name
(``max`` with no multiplier, ``team``, an unknown or unread plan) counts one unit, and so does
every plan of an agent with no units (``AgentAccounts.plan_units``: Codex's)."""

HUMAN_RESERVE_PERCENT = 20.0
"""The share of its week kept free on the account the person uses themselves
(:func:`human_slot`), while another account has room."""

SESSION_EASE_FROM = 60.0
"""Over this much of its five-hour window used, an account's units shrink in step, to none at
100%: it has room for the week but little until its five hours reset."""

TIER_WEIGHT: Mapping[Tier, float] = {"high": 1.5, "normal": 1.0, "low": 0.5}
"""How much one live agent of each tier loads its account, in the score's denominator: a
manager runs all day, a reviewer for a while."""

_WEEK = timedelta(days=7)


def agent_tier(role: str | None, *, critical: bool = False) -> Tier:
    """``role``'s tier: ``high`` for a manager (or the captain), and for an agent of any other
    role but a checking one whose task another open task waits on (``critical``: its task is in
    their ``--needs``); ``low`` for testers, reviewers and validators; ``normal`` otherwise,
    an ordinary coder's or a launch with no role."""
    if role in HIGH_TIER_ROLES:
        return "high"
    if role in LOW_TIER_ROLES:
        return "low"
    return "high" if critical else "normal"


def critical_tasks(tasks: Iterable[TeamTask]) -> set[str]:
    """The ids of the tasks an open task waits on (its ``needs``): the critical path."""
    return {need for task in tasks if task.status not in CLOSED_STATUSES for need in task.needs}


def plan_units(plan: str | None, agent: str = AGENT) -> float:
    """Capacity units of ``agent``'s plan named ``plan`` (its ``AgentAccounts.plan_units``,
    Claude Code's :data:`PLAN_UNITS`); 1 for a plan it does not name, or none."""
    if plan is None:
        return 1.0
    return core.kind(agent).plan_units.get(plan.strip().lower(), 1.0)


def human_slot(
    sessions: Iterable[StatuslineSession],
    accounts: Sequence[ClaudeAccount],
    default: ClaudeAccount | None,
) -> int | None:
    """The account the person uses for their own sessions, inferred: the one of ``accounts``
    the newest of ``sessions`` that no fleet row owns ran on (the status line's records, newest
    first: ``AISQUARE_FLEET_AGENT`` unset), else the machine default, ``default``."""
    slots = {account.slot for account in accounts}
    for session in sessions:
        if not session.fleet_agent and session.slot in slots:
            return session.slot
    return default.slot if default is not None else None


@dataclass(frozen=True)
class Seat:
    """One account as :func:`balanced_pick` weighs it, in figures alone."""

    slot: int
    plan_units: float = 1.0
    week_used: float = 0.0
    """Percent of its week USED (its agent's family week, when fuller)."""
    week_resets_at: datetime | None = None
    session_used: float | None = None
    """Percent of its five-hour window USED; ``None`` for a plan with none."""
    live: Mapping[Tier, int] = field(default_factory=dict)
    """Its live fleet agents, by tier."""
    human: bool = False
    """The account the person uses themselves (:func:`human_slot`)."""
    session_resets_at: datetime | None = None
    """When its open five-hour window resets; ``None`` with no window open, or none read.
    Only the tick's order reads it (:func:`stalling`)."""
    span: str = WEEK_WINDOW
    """What the window :attr:`week_resets_at` is of is called in a sentence (``week``, a Kimi
    Code plan's ``month window``)."""

    @property
    def agents(self) -> int:
        return sum(self.live.values())

    @property
    def load(self) -> float:
        """Its live agents, each weighed by its tier (:data:`TIER_WEIGHT`)."""
        return sum(TIER_WEIGHT[tier] * count for tier, count in self.live.items())


def seat_units(seat: Seat, *, reserve: bool = False) -> float:
    """What ``seat`` can still give, in capacity units: its plan's units (:data:`PLAN_UNITS`) times
    the share of its week left, less :data:`HUMAN_RESERVE_PERCENT` of it on the person's own
    account when ``reserve``, and scaled down once its five-hour window is past
    :data:`SESSION_EASE_FROM`."""
    left = max(0.0, 100.0 - seat.week_used)
    if reserve and seat.human:
        left = max(0.0, left - HUMAN_RESERVE_PERCENT)
    ease = 1.0
    if seat.session_used is not None and seat.session_used > SESSION_EASE_FROM:
        ease = max(0.0, 100.0 - seat.session_used) / (100.0 - SESSION_EASE_FROM)
    return seat.plan_units * left / 100.0 * ease


def seats_units(seats: Sequence[Seat]) -> dict[int, float]:
    """Each seat's :func:`seat_units`, the person's own account's reserve kept while another
    seat has room, and spent when none has."""
    plain = {seat.slot: seat_units(seat) for seat in seats}
    return {
        seat.slot: seat_units(
            seat, reserve=any(plain[other.slot] > 0 for other in seats if other is not seat)
        )
        for seat in seats
    }


def fair_shares(units: Mapping[int, float], agents: int) -> dict[int, float]:
    """Each account's fair share of ``agents`` live agents: its units over the total. This IS the
    most agents an account takes, derived: :func:`balanced_pick` passes over an account one more
    agent would put more than one over its share."""
    total = sum(units.values())
    if total <= 0:
        return dict.fromkeys(units, 0.0)
    return {slot: agents * share / total for slot, share in units.items()}


def share_text(count: int, share: float) -> str:
    """``3/5``: ``count`` agents of a fair share of ``share``, the share rounded up."""
    return f"{count}/{max(1, math.ceil(share - 1e-9))}"


@dataclass(frozen=True)
class Placement:
    """:func:`balanced_pick`'s answer: the slot, and the figures that put the agent there."""

    slot: int | None
    tier: Tier
    units: Mapping[int, float] = field(default_factory=dict)
    shares: Mapping[int, float] = field(default_factory=dict)
    """Each seat's fair share of the live agents, this one included."""
    reason: str = ""
    """``fair share 3/5 · resets Sat · low tier``: what the spawn line says after the account."""


def _runway(seat: Seat, now: datetime) -> float:
    """How much of a week is left before ``seat``'s week resets, 0 to 1; a half when unknown."""
    if seat.week_resets_at is None:
        return 0.5
    return min(1.0, max(0.0, (seat.week_resets_at - now) / _WEEK))


def _reset_words(resets_at: datetime | None, now: datetime) -> str | None:
    """``resets Sat``, or ``resets in 5h 10m`` within a day; past a week (a month's), where a
    weekday would name the wrong one, ``resets 9 Jan``. ``None`` when unknown."""
    if resets_at is None:
        return None
    if resets_at - now < timedelta(days=1):
        return f"resets {core.format_reset(resets_at, now=now, clock=False)}"
    when = resets_at.astimezone()
    if resets_at - now >= _WEEK:
        return f"resets {when.day} {when.strftime('%b')}"
    return f"resets {when.strftime('%a')}"


AUTO_PLAN_SHARE = 0.25
"""Under automatic usage management (OA10), the week that resets soonest goes first only
among plans at least this share of the biggest candidate's: a Max 5x beside a Max 20x is
one, a Pro beside it is not. One agent fills a Pro's five hours, so preferring a Pro for
its reset sent agents into its five-hour limit."""

STALL_JUDGED_AFTER = timedelta(minutes=30)
"""How far into its five hours a window must be before :func:`stalling` judges its pace: in
its first minutes a single request reads as a steep one."""

_SESSION_SPAN = timedelta(minutes=SESSION_MINUTES)


def stalling(seat: Seat, now: datetime) -> bool:
    """Whether ``seat``'s open five-hour window would stall an agent placed on it now: past
    :data:`SESSION_EASE_FROM` used, or, :data:`STALL_JUDGED_AFTER` into it, filling faster
    than it resets (more of it used than the share of its five hours gone). ``False`` for a
    plan with no five-hour window, for a window not open, and for one that has reset since it
    was read."""
    used, ends = seat.session_used, seat.session_resets_at
    if used is None or (ends is not None and ends <= now):
        return False
    if used >= SESSION_EASE_FROM:
        return True
    if ends is None:
        return False
    gone = _SESSION_SPAN - (ends - now)
    return gone >= STALL_JUDGED_AFTER and used > 100.0 * (gone / _SESSION_SPAN)


def _soonest_first(seats: Sequence[Seat], units: Mapping[int, float]) -> set[int]:
    """The slots of ``seats`` the tick's order ranks by their week's reset: a reset known,
    room left, and a plan at least :data:`AUTO_PLAN_SHARE` of the biggest of ``seats``'."""
    biggest = max((seat.plan_units for seat in seats), default=0.0)
    return {
        seat.slot
        for seat in seats
        if seat.week_resets_at is not None
        and units[seat.slot] > 0
        and seat.plan_units >= AUTO_PLAN_SHARE * biggest - 1e-9
    }


def _week_left_words(seat: Seat, now: datetime) -> str:
    """``its week resets in 5h 10m with 40% left``, ``its week resets Sat with 55% left``. With
    no week, ``its month window resets 9 Jan``: what is left there is the fullest window's."""
    resets = _reset_words(seat.week_resets_at, now) or "resets"
    if seat.span != WEEK_WINDOW:
        return f"its {seat.span} {resets}"
    return f"its week {resets} with {max(0.0, 100.0 - seat.week_used):.0f}% left"


_NEVER = datetime.max.replace(tzinfo=UTC)


def _to_the_minute(when: datetime | None) -> datetime:
    """A reset as the tick compares it (one not known, after every other). The endpoint's
    jitters by under a second from one read to the next (``core.format_reset``), so weeks that
    reset together would trade places at every read, and the rows of the Accounts page and the
    line above them with them."""
    if when is None:
        return _NEVER
    return (when + timedelta(seconds=30)).replace(second=0, microsecond=0)


def _auto_reset(reading: ClaudeUsage, family: str | None = None) -> datetime:
    """The reset the tick orders ``reading``'s account by, across agents too: its seat's
    (:func:`_week_of`)."""
    return _to_the_minute(_week_of(reading, family)[1])


def _auto_key(
    seat: Seat, first: Collection[int], units: Mapping[int, float], now: datetime
) -> tuple[bool, bool, bool, datetime, float]:
    """What the tick's order sorts a seat by, before the priority order: one with no room left
    (past the person's reserve) after every one with some, then the order's own rules.
    ``first`` is :func:`_soonest_first`'s. The pick's (:func:`_auto_placement`, among seats
    with room alone), and the Accounts page's places (:func:`auto_places`)."""
    resets = seat.week_resets_at if seat.slot in first else None
    return (
        units[seat.slot] <= 0,
        stalling(seat, now),
        resets is None,
        _to_the_minute(resets),
        -round(units[seat.slot] / (seat.load + 1), 9),
    )


def balanced_pick(
    seats: Sequence[Seat],
    tier: Tier,
    *,
    now: datetime,
    soonest: bool = False,
    auto: bool = False,
    names: Mapping[int, str] | None = None,
) -> Placement:
    """Where an agent of ``tier`` goes among ``seats``, the candidates in priority order (each
    enabled, signed in, under the line): pure, no disk, no network.

    1. **Units** (:func:`seats_units`): plan units times the share of the week left, scaled down
       near a five-hour cap, the person's own account keeping :data:`HUMAN_RESERVE_PERCENT`
       of its week while another account has room. A seat with none is passed over while
       another has some.
    2. **Fair share** (:func:`fair_shares`) of the live agents, this one included: a seat one
       more agent would put more than one over its share is passed over. Another seat is then
       always under its share, so no account ends more than one over it.
    3. **Score**: units ÷ (its live agents weighed by tier + 1), so two equal accounts take
       turns. ``high`` multiplies it by the runway (1 + the share of a week before its week
       resets): the most units and the latest reset. ``low`` (and ``normal`` with ``soonest``,
       ``[accounts] prefer = "reset-soonest"``) takes the seat whose week resets soonest, the
       score breaking ties: quota that resets in hours is worth less than quota that must
       last days. Ties go to the priority order.

    ``auto`` is automatic usage management (OA10): steps 1 and 2 as they are, and in place of
    step 3, for every tier alike, a seat whose five hours would stall an agent
    (:func:`stalling`) after every seat with five-hour room, then the week that resets soonest
    among the plans big enough to take an agent (:data:`AUTO_PLAN_SHARE`; a seat with no reset
    known, or a smaller plan, after them), then the score, then the priority order. Spending
    first the week that lapses first leaves the most room after each reset. ``names`` is slot →
    what the reason calls an account (``account 3``).
    """
    if not seats:
        return Placement(None, tier)
    units = seats_units(seats)
    shares = fair_shares(units, sum(seat.agents for seat in seats) + 1)
    roomy = [seat for seat in seats if units[seat.slot] > 0] or list(seats)
    within = [seat for seat in roomy if seat.agents <= shares[seat.slot] + 1e-9] or roomy
    order = {seat.slot: index for index, seat in enumerate(seats)}

    def score(seat: Seat) -> float:
        return round(units[seat.slot] / (seat.load + 1), 9)

    never = datetime.max.replace(tzinfo=UTC)
    if auto:
        return _auto_placement(seats, within, units, shares, tier, now=now, names=names)
    if tier == "low" or (tier == "normal" and soonest):
        best = min(
            within,
            key=lambda s: (s.week_resets_at or never, -score(s), order[s.slot]),
        )
    elif tier == "high":
        best = min(
            within,
            key=lambda s: (-round(score(s) * (1 + _runway(s, now)), 9), order[s.slot]),
        )
    else:
        best = min(within, key=lambda s: (-score(s), order[s.slot]))
    words = [f"fair share {share_text(best.agents + 1, shares[best.slot])}"]
    if (resets := _reset_words(best.week_resets_at, now)) is not None:
        words.append(resets)
    words.append(f"{tier} tier")
    if best.human and units[best.slot] < seat_units(best):
        words.append(f"keeps {HUMAN_RESERVE_PERCENT:.0f}% for you")
    return Placement(best.slot, tier, units, shares, " · ".join(words))


def _auto_placement(
    seats: Sequence[Seat],
    within: Sequence[Seat],
    units: Mapping[int, float],
    shares: Mapping[int, float],
    tier: Tier,
    *,
    now: datetime,
    names: Mapping[int, str] | None,
) -> Placement:
    """:func:`balanced_pick`'s ``auto`` order among ``within`` (the seats with room, inside
    their fair share), and the reason it gives."""
    order = {seat.slot: index for index, seat in enumerate(seats)}
    first = _soonest_first(seats, units)
    best = min(within, key=lambda seat: (*_auto_key(seat, first, units, now), order[seat.slot]))
    words = []
    sooner = [
        seat
        for seat in within
        if seat.slot in first
        and seat is not best
        and stalling(seat, now)
        and _to_the_minute(seat.week_resets_at) < _to_the_minute(best.week_resets_at)
    ]
    if sooner:
        passed = min(sooner, key=lambda s: (_to_the_minute(s.week_resets_at), order[s.slot]))
        name = (names or {}).get(passed.slot, f"account {passed.slot}")
        words.append(f"{name}'s five hours are nearly used")
    if best.slot in first and not stalling(best, now):
        words.append(_week_left_words(best, now))
    elif (resets := _reset_words(best.week_resets_at, now)) is not None:
        words.append(resets)
    words.append(f"fair share {share_text(best.agents + 1, shares[best.slot])}")
    if best.human and units[best.slot] < seat_units(best):
        words.append(f"keeps {HUMAN_RESERVE_PERCENT:.0f}% for you")
    return Placement(best.slot, tier, units, shares, " · ".join(words))


def pick_name(account: ClaudeAccount) -> str:
    """``slot 3 · the man`` for an aliased account, :func:`core.label` otherwise
    (``account 3``): how the spawn line names the account the balanced pick chose."""
    if account.alias:
        return f"slot {account.slot} · {account.alias}"
    return core.label(account)


@dataclass(frozen=True)
class Balance:
    """What :func:`balanced_pick` needs besides the readings, read by :func:`balance_for`."""

    tier: Tier = "normal"
    """The tier of the agent being placed."""
    live: Mapping[AccountKey, Mapping[Tier, int]] = field(default_factory=dict)
    """Account (agent and number) → its live fleet agents by tier, every project's: an agent
    is load on its own agent's account, never on another agent's in the same number (#106)."""
    human: int | None = None
    """The slot the person uses themselves (:func:`human_slot`), an account of an agent that
    keeps a reserve for them (``reserves_for_person``)."""


def balance_for(
    role: str | None,
    task_id: str | None = None,
    *,
    accounts: Sequence[ClaudeAccount] = (),
    now: datetime | None = None,
) -> Balance:
    """:class:`Balance` for an agent of ``role`` working ``task_id``, read now: the live fleet
    rows of every project (each one's tier by its role and whether an open task ``--needs``
    its task), and the person's own account among ``accounts`` (:func:`human_slot`: the status
    line's newest session no fleet row owns, else the first of ``accounts`` a launch could take,
    the machine default). Only an agent's that ``reserves_for_person`` have one (Claude
    Code's: its sessions are the status line's). Never raises: what
    cannot be read is left out, and the pick weighs what it has. Makes no store on a machine
    that has none."""
    rows: list[Any] = []
    tasks: list[TeamTask] = []
    if paths.db_path().exists():
        try:
            with store_session() as store:
                rows = store.live_fleet_agents()
                boards = {row.board or row.project_id for row in rows if row.task_id}
                if task_id:
                    with contextlib.suppress(Exception):
                        if (task := store.get_task(task_id)) is not None:
                            boards.add(task.project_id)
                for board in boards:
                    tasks.extend(store.team_tasks(board))
        except Exception:  # a store that cannot be read costs the balance, never the launch
            rows, tasks = [], []
    critical = critical_tasks(tasks)
    live: dict[AccountKey, dict[Tier, int]] = {}
    for row in rows:
        if row.account_slot is None:
            continue
        adapter = recorded_adapter(row.agent)  # a row that names none is the default agent's
        tier = agent_tier(row.role, critical=row.task_id in critical)
        counts = live.setdefault((adapter.id if adapter else str(row.agent), row.account_slot), {})
        counts[tier] = counts.get(tier, 0) + 1
    try:
        sessions = _read_statusline_records(now or _now())
    except Exception:
        sessions = []
    human = None
    # The person's own sessions are what the status line reports (Claude Code's), so only an
    # agent that keeps a reserve for them has one (``reserves_for_person``); another agent's
    # accounts are all the fleet's.
    with contextlib.suppress(Exception):
        own = [account for account in accounts if core.kind(account.agent).reserves_for_person]
        if own:
            human = human_slot(sessions, own, preferred_account(own))
    return Balance(
        tier=agent_tier(role, critical=task_id is not None and task_id in critical),
        live=live,
        human=human,
    )


def _long_window(reading: ClaudeUsage) -> UsageWindow | None:
    """The window whose reset an account is ordered by: its week, else the longest it has (a
    Kimi Code plan's month), the fullest of those as long. Never the fullest whatever its
    length: a Kimi account 40% into its five hours and 20% into its month read as resetting
    in three hours, and went first for it."""
    week = reading.window(WEEK_WINDOW)
    if week is not None and week.used_percent is not None:
        return week
    return max(
        reading.windows,
        key=lambda each: (each.minutes or 0, each.used_percent or 0.0),
        default=None,
    )


def _reset_span(reading: ClaudeUsage) -> str:
    """What the window :func:`_long_window` gives is called in a sentence: ``week``, ``month
    window``."""
    longest = _long_window(reading)
    return _window_words(longest.name) if longest is not None else WEEK_WINDOW


def _week_of(reading: ClaudeUsage, family: str | None) -> tuple[float, datetime | None]:
    """The percent of its week ``reading`` says is USED, and when the week resets: its week
    window's, ``family``'s week when fuller. For an agent of other windows, the percent of the
    one that limits, and the reset of the longest (:func:`_long_window`)."""
    week = reading.window(WEEK_WINDOW)
    used = week.used_percent if week is not None else None
    if used is None:
        used = headroom_percent(reading) or 0.0
    longest = _long_window(reading)
    resets = longest.resets_at if longest is not None else None
    own = family_week(reading, family)
    if own is not None and own[1] > used:
        used = own[1]
        resets = reading.family_week_resets_at.get(own[0]) or resets
    return used, resets


def seat_of(
    account: ClaudeAccount,
    reading: ClaudeUsage,
    *,
    balance: Balance,
    family: str | None = None,
    plan: str | None = None,
) -> Seat:
    """``account``'s :class:`Seat`, from its ``reading``, its ``plan`` (``accounts list``'s
    words) and ``balance``."""
    used, resets = _week_of(reading, family)
    return Seat(
        slot=account.slot,
        plan_units=plan_units(plan, account.agent),
        week_used=used,
        week_resets_at=resets,
        session_used=reading.session_percent,
        live=balance.live.get(account_key(account), {}),
        human=account.slot == balance.human and core.kind(account.agent).reserves_for_person,
        session_resets_at=reading.session_resets_at,
        span=_reset_span(reading),
    )


def _plan_of(account: ClaudeAccount) -> str | None:
    """The plan ``accounts list`` shows for ``account``, or ``None`` when it cannot be read."""
    try:
        return core.kind(account.agent).subscription(account)
    except Exception:
        return None


def account_shares(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[int, ClaudeUsage],
    *,
    balance: Balance,
    switch_at: int,
    plans: Mapping[int, str | None] | None = None,
) -> dict[int, tuple[int, float | None]]:
    """Slot → (its live fleet agents, its fair share of them) for each of ``accounts``, one
    agent's, as ``accounts usage`` shows them: the figures :func:`balanced_pick` weighs. The
    share is ``None`` for an account no launch could take now (disabled, unread, or over
    ``switch_at``), and the shares are of the live agents on the others. Display only.
    ``plans`` is slot → plan (``accounts list``'s words), read when not given."""
    seats = []
    for account in accounts:
        reading = readings.get(account.slot)
        used = headroom_percent(reading) if reading is not None else None
        if account.disabled or reading is None or used is None or used >= switch_at:
            continue
        plan = plans.get(account.slot) if plans is not None else _plan_of(account)
        seats.append(seat_of(account, reading, balance=balance, plan=plan))
    shares = fair_shares(seats_units(seats), sum(seat.agents for seat in seats))
    return {
        account.slot: (
            sum(balance.live.get(account_key(account), {}).values()),
            shares.get(account.slot),
        )
        for account in accounts
    }


def usage_shares(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[AccountKey, ClaudeUsage],
    plans: Mapping[AccountKey, str | None] | None = None,
) -> dict[AccountKey, tuple[int, float | None]]:
    """:func:`account_shares` for ``accounts`` of every agent, each agent's apart (a Claude Code
    agent never runs on a Codex account), with what :func:`balance_for` reads now. ``readings``,
    ``plans`` and the answer are by :data:`AccountKey`: within one agent's accounts the number
    is the account, so each agent's are worked out by number and keyed again (#106)."""
    switch_at = accounts_settings().switch_at
    found: dict[AccountKey, tuple[int, float | None]] = {}
    for agent in dict.fromkeys(account.agent for account in accounts):
        own = [account for account in accounts if account.agent == agent]
        balance = balance_for(None, accounts=own)
        numbered = {a.slot: readings[account_key(a)] for a in own if account_key(a) in readings}
        planned = None if plans is None else {a.slot: plans.get(account_key(a)) for a in own}
        shares = account_shares(own, numbered, balance=balance, switch_at=switch_at, plans=planned)
        found.update({account_key(a): shares[a.slot] for a in own})
    return found


AUTO_USAGE_OFF_BY_DEFAULT = "Off: launches take the default account."
AUTO_USAGE_OFF_BY_ROOM = (
    "Off: launches spread agents by the room each account has, your order settling ties."
)
AUTO_USAGE_OFF_SOONEST = "Off: launches take the week that resets soonest."
AUTO_USAGE_UNREAD = (
    "No account's usage could be read just now, so launches take the first account in your order."
)
AUTO_USAGE_FULL = "Every account is nearly full: launches take the one with the most room left."
AUTO_USAGE_LIMITED = (
    "Every account is at a limit: launches take the first account in your order until one resets."
)
AUTO_USAGE_SAME_RESET = (
    "Every week resets at the same time, so agents spread by the room each account has."
)


def auto_usage_line(
    accounts: Sequence[ClaudeAccount],
    readings: Mapping[int, ClaudeUsage],
    settings: AccountsSettings,
    *,
    balance: Balance,
    plans: Mapping[int, str | None],
    labels: Mapping[int, str] | None = None,
    now: datetime | None = None,
) -> str:
    """The line under the Accounts page's *Automatic usage management* tick (OA10): on, where a
    normal agent's launch goes now and why, by :func:`balanced_pick`'s ``auto`` order on
    ``readings`` (slot → the reading the page shows); off, what launches do instead. Pure:
    ``balance`` (:func:`balance_for`), ``plans`` (slot → ``accounts list``'s plan) and
    ``labels`` (slot → alias, as :func:`summary_sentence` takes them) are read by the caller.

    The accounts weighed are the enabled ones of the first of ``accounts``' agent
    (:func:`read_auto_usage` gives one agent's, the one a launch that names none runs); one
    unread is left out, as the launch's account rung leaves it."""
    if not settings.auto_usage:
        if not settings.by_room:
            return AUTO_USAGE_OFF_BY_DEFAULT
        if settings.order == "reset-soonest":
            return AUTO_USAGE_OFF_SOONEST
        return AUTO_USAGE_OFF_BY_ROOM
    moment = now or _now()
    enabled = [account for account in accounts if not account.disabled]
    agent = enabled[0].agent if enabled else None
    measured = [
        (account, percent)
        for account in enabled
        if account.agent == agent
        and (reading := readings.get(account.slot)) is not None
        and (percent := headroom_percent(reading)) is not None
    ]
    # A pay-per-token slot, or one whose provider reports no figures: room, but unmeasured, so
    # a pick takes it only with no measured account under the line.
    unlimited = next(
        (a for a in enabled if a.agent == agent and _room_unmeasured(a, readings.get(a.slot))), None
    )
    if not measured:
        return AUTO_USAGE_UNREAD if unlimited is None else _no_limit_words(unlimited, labels)
    under = [account for account, percent in measured if percent < settings.switch_at]
    if not under:
        return AUTO_USAGE_FULL if unlimited is None else _no_limit_words(unlimited, labels)
    names = {
        account.slot: (labels or {}).get(account.slot) or core.default_label(account.slot)
        for account in under
    }
    seats = [
        seat_of(account, readings[account.slot], balance=balance, plan=plans.get(account.slot))
        for account in under
    ]
    placed = balanced_pick(seats, "normal", now=moment, auto=True, names=names)
    by_slot = {seat.slot: seat for seat in seats}
    best = by_slot[placed.slot] if placed.slot is not None else seats[0]
    first = _soonest_first(seats, placed.units)
    ranked = [seat for seat in seats if seat.slot in first]
    name = names[best.slot]
    top = min(seats, key=lambda seat: _auto_key(seat, first, placed.units, moment))
    if top is not best and top.agents > placed.shares[top.slot] + 1e-9:
        # The page's rows say who is first (:func:`auto_places`); this, why it is not next.
        return (
            f"{_sentence_start(names[top.slot], top.slot)} is first, but has its fair share of "
            f"agents: using {name} meanwhile."
        )
    if stalling(best, moment):
        return f"Using {name} first, though its five hours are nearly used."
    if best.slot not in first:
        return f"Using {name} first: it has the most room for another agent."
    ends = {seat.slot: _to_the_minute(seat.week_resets_at) for seat in ranked}
    if len(ranked) > 1 and len(set(ends.values())) == 1:
        return AUTO_USAGE_SAME_RESET
    sooner = [
        seat for seat in ranked if stalling(seat, moment) and ends[seat.slot] < ends[best.slot]
    ]
    if sooner:
        passed = min(sooner, key=lambda seat: ends[seat.slot])
        until = (
            f" until {passed.session_resets_at.astimezone().strftime('%H:%M')}"
            if passed.session_resets_at is not None
            else ""
        )
        return (
            f"{_sentence_start(names[passed.slot], passed.slot)}'s {passed.span} resets first, "
            f"but its five hours are nearly used{until}: using {name} meanwhile."
        )
    return f"Using {name} first: {_week_left_words(best, moment)}."


def _sentence_start(name: str, slot: int) -> str:
    """``name`` opening a sentence: a built-in name (``account 3``) capitalised; an alias or an
    email as it is written."""
    if name != core.default_label(slot):
        return name
    return name[:1].upper() + name[1:]


def _no_limit_words(account: ClaudeAccount, labels: Mapping[int, str] | None) -> str:
    """The line where a pick takes an account with room and no figure (:func:`_room_unmeasured`)."""
    name = (labels or {}).get(account.slot) or core.default_label(account.slot)
    return f"Using {name}: no account whose usage can be read has room."


def _room_unmeasured(account: ClaudeAccount, reading: ClaudeUsage | None) -> bool:
    """Whether :func:`headroom_decision` counts ``account`` as having room though ``reading``
    gives no percent: a pay-per-token slot, or one whose limits come from its sessions' errors
    and whose provider gave no figures now (:data:`_UNREAD_ROOM`)."""
    if reading is None or headroom_percent(reading) is not None:
        return False
    if reading.available:
        return reading.spend is not None
    return reading.cause in _UNREAD_ROOM and (
        claude_provider.is_provided(account) or core.kind(account.agent).limits_from_errors
    )


@dataclass(frozen=True)
class AutoPlace:
    """Where automatic usage management puts an account now (:func:`auto_places`)."""

    place: int | None
    """1 for the first an agent goes to; ``None`` while it takes no agent."""
    why: str = ""
    """Why it takes none now, in words after *Not used now:*."""


class AutoUsage(NamedTuple):
    """What the Accounts page shows of the tick (:func:`read_auto_usage`)."""

    settings: AccountsSettings
    line: str
    places: Mapping[AccountKey, AutoPlace]
    """Every account's place, off: none."""


_NOT_READ_YET = "its usage has not been read yet"
_NOT_READ_NOW = "its usage could not be read just now"
"""Why an account has no place that an agent may still go to: the agent rung keeps an unread
account's place in the order (:func:`headroom_decision`'s ``unread_keeps_place``)."""


class _Standing(NamedTuple):
    """How an automatic pick sees an account now (:func:`_auto_standing`)."""

    why: str
    """Why it takes none of its agents, or ``""``."""
    reading: ClaudeUsage | None = None
    """What it weighs the account by, where it may take one."""
    old: bool = False
    """Whether that is too old to be the figure now: the account is at least that full, so with
    every account over the line it goes after those with a figure (the pick's ``floors``)."""


def _auto_standing(
    status: ClaudeAccountStatus,
    reading: ClaudeUsage | None,
    *,
    pickable: Collection[AccountKey],
    marks: Mapping[AccountKey, Sequence[LimitMark]],
    switch_at: int,
    now: datetime,
) -> _Standing:
    """How an automatic pick sees ``status``'s account now: :func:`headroom_decision`'s
    candidates, from what the page holds, nothing asked. A kept reading older than a launch's
    minute counts only where it proves the account full."""
    account = status.account
    if account.disabled:
        return _Standing("it is disabled")
    if not core.auto_selectable(account):
        return _Standing("it is held out of automatic picks until you press Enable")
    if not status.signed_in:
        return _Standing("it is not signed in")
    if account_key(account) not in pickable:
        return _Standing("its provider refuses its key or its plan")
    mark = next((each for each in marks_on(account, marks) if each.blocks(None)), None)
    if mark is not None:
        return _Standing(f"at its {mark.describe(now=now)}")
    if reading is None:
        return _Standing(_NOT_READ_YET)
    taken = reading.fetched_at
    fresh = taken is not None and taken >= now - timedelta(seconds=PICK_MAX_AGE_SECONDS)
    if is_kept(reading) and not (fresh and not _has_reset(reading, now)):
        bound = _floor(reading, now)
        least = headroom_percent(bound) if bound is not None else None
        if least is not None and least >= switch_at:
            return _Standing("", bound, old=True)
        reading = ClaudeUsage(available=False, cause=reading.cause)
    if headroom_percent(reading) is None and not _room_unmeasured(account, reading):
        return _Standing(_NOT_READ_NOW)
    # An agent that reads its usage off its own files gives a launch this same reading.
    offline = not core.kind(account.agent).network_usage
    return _Standing("", reading, old=offline and not fresh)


def auto_places(
    statuses: Sequence[ClaudeAccountStatus],
    standings: Mapping[AccountKey, _Standing],
    *,
    switch_at: int,
    balances: Mapping[str, Balance],
    now: datetime,
) -> dict[AccountKey, AutoPlace]:
    """Every account's place in the tick's order, as the Accounts page numbers its rows: the
    order :func:`headroom_decision` takes them in with no agent running, so it moves only when a
    reading does, never at a spawn. ``standings`` is :func:`_auto_standing`'s, ``balances`` each
    agent's (:func:`balance_for`), for the account the person uses.

    Among one agent's accounts, those under ``switch_at`` go by :func:`_auto_key`; then one with
    room and no figure (:func:`_room_unmeasured`); and only with neither, those over the line,
    the one with the most left first (one known only from an old reading after the others:
    ``_Standing.old``). An agent runs on its own accounts alone, so each agent's
    are numbered apart, from 1: which agent a launch that names none runs is the agent rung's
    (:func:`_auto_agent`), and no account's place."""
    places: dict[AccountKey, AutoPlace] = {}
    for agent in dict.fromkeys(status.account.agent for status in statuses):
        ranks: list[tuple[tuple[Any, ...], AccountKey]] = []
        seats: dict[AccountKey, Seat] = {}
        unmeasured: list[tuple[int, AccountKey]] = []
        over: list[tuple[bool, float, int, AccountKey]] = []
        order = {account_key(status.account): i for i, status in enumerate(statuses)}
        for status in statuses:
            key = account_key(status.account)
            if status.account.agent != agent:
                continue
            why, reading, old = standings[key]
            percent = headroom_percent(reading) if reading is not None else None
            if reading is None:
                places[key] = AutoPlace(None, why)
            elif percent is None:
                unmeasured.append((order[key], key))
            elif percent >= switch_at:
                over.append((old, percent, order[key], key))
            else:
                seat = seat_of(
                    status.account, reading, balance=balances[agent], plan=status.subscription
                )
                seats[key] = replace(seat, live={})
        units = seats_units(list(seats.values()))
        first = _soonest_first(list(seats.values()), units)
        ranks += [((0, *_auto_key(s, first, units, now), order[k]), k) for k, s in seats.items()]
        ranks += [((1, at), key) for at, key in unmeasured]
        for old, percent, at, key in over:
            if seats or unmeasured:
                why = f"{percent:.0f}% used: past {switch_at}%, it waits until the others are too"
                places[key] = AutoPlace(None, why)
            else:
                ranks.append(((2, old, percent, at), key))
        for number, (_rank, key) in enumerate(sorted(ranks), start=1):
            places[key] = AutoPlace(number)
    return places


def _auto_agent(
    accounts: Sequence[ClaudeAccount],
    standings: Mapping[AccountKey, _Standing],
    *,
    switch_at: int,
    which: Callable[[str], str | None] | None = None,
) -> str | None:
    """The agent a launch that names none runs while the tick is on, from what the page holds:
    :func:`agent_pick`'s rule over ``accounts`` (the enabled ones a pick may take, in the
    person's order), so the line under the tick is about the account that launch takes. That is
    the agent of the first with room (one unread keeps its place), else of the one with the
    most left. An agent not installed (``which``) runs none of them."""
    agents = list(dict.fromkeys(account.agent for account in accounts))
    if len(agents) > 1:
        find = which if which is not None else shutil.which
        agents = [a for a in agents if find(get_adapter(a).binary) is not None] or agents
    if len(agents) < 2:
        return agents[0] if agents else None
    over: list[tuple[bool, float, ClaudeAccount]] = []
    for account in accounts:
        why, reading, old = standings[account_key(account)]
        if account.agent not in agents or why not in ("", _NOT_READ_YET, _NOT_READ_NOW):
            continue
        percent = headroom_percent(reading) if reading is not None else None
        if percent is None or percent < switch_at:
            return account.agent
        over.append((old, percent, account))
    return min(over, key=lambda each: each[:2])[2].agent if over else agents[0]


def read_auto_usage(
    statuses: Sequence[ClaudeAccountStatus],
    readings: Mapping[AccountKey, ClaudeUsage],
    *,
    now: datetime | None = None,
    which: Callable[[str], str | None] | None = None,
) -> AutoUsage:
    """``[accounts]`` as the file holds it now, :func:`auto_usage_line` and :func:`auto_places`
    for ``statuses`` (the Accounts page's rows, in the order) and ``readings`` (the readings it
    shows, by :data:`AccountKey`): the live fleet and the limit marks read only while the tick is
    on. The page's read, off its UI thread. An unreadable file reads as the defaults
    (:func:`accounts_settings`).

    The line and the places weigh the accounts an automatic pick may take (:func:`_auto_standing`),
    as a launch's account rung weighs them; the line, those of the agent a launch that names none
    runs (:func:`_auto_agent`).
    Within one agent's accounts the number is the account, so theirs are numbered for
    :func:`auto_usage_line`, as :func:`usage_shares` numbers them (#106)."""
    settings = accounts_settings()
    if not settings.auto_usage:
        line = auto_usage_line([], {}, settings, balance=Balance(), plans={})
        return AutoUsage(settings, line, {})
    moment = now or _now()
    accounts = [status.account for status in statuses]
    pickable = {account_key(account) for account in auto_pickable(accounts)}
    marks = limit_marks(now=moment)
    standings = {
        account_key(status.account): _auto_standing(
            status,
            readings.get(account_key(status.account)),
            pickable=pickable,
            marks=marks,
            switch_at=settings.switch_at,
            now=moment,
        )
        for status in statuses
    }
    balances = {
        agent: balance_for(
            None,
            accounts=[a for a in accounts if a.agent == agent and account_key(a) in pickable],
            now=now,
        )
        for agent in dict.fromkeys(account.agent for account in accounts)
    }
    places = auto_places(
        statuses, standings, switch_at=settings.switch_at, balances=balances, now=moment
    )
    enabled = [a for a in accounts if account_key(a) in pickable and not a.disabled]
    agent = _auto_agent(enabled, standings, switch_at=settings.switch_at, which=which)
    own = [account for account in enabled if account.agent == agent]
    mine = [status for status in statuses if status.account.agent == agent]
    if own and all(any(m.blocks(None) for m in marks_on(a, marks)) for a in own):
        return AutoUsage(settings, AUTO_USAGE_LIMITED, places)
    line = auto_usage_line(
        own,
        {a.slot: found for a in own if (found := standings[account_key(a)].reading) is not None},
        settings,
        balance=balances[agent] if agent is not None else Balance(),
        plans={status.account.slot: status.subscription for status in mine},
        labels=display_labels(mine),
        now=now,
    )
    return AutoUsage(settings, line, places)


@dataclass(frozen=True)
class AgentPick:
    """Which agent, and which of its accounts, the one priority order puts first.

    From :func:`choose_any`: ``agent`` is the picked account's, and both are ``None`` when
    no account is usable or none could be measured. From :func:`agent_pick` (a launch's
    agent rung), ``account`` may be ``None`` with ``agent`` set: the order chose the agent,
    no reading decided the account, and :func:`choose` finds it by its ladder, whose last
    rung is rank 1 of that agent's accounts.
    """

    agent: str | None
    account: ClaudeAccount | None
    notes: tuple[str, ...] = ()
    readings: Mapping[AccountKey, ClaudeUsage] = field(default_factory=dict)
    """The readings the agent rung decided by (agent and number → reading), which
    :func:`choose`'s balanced pick weighs again rather than read a second time."""


def usable_accounts(
    accounts: Sequence[ClaudeAccount],
    *,
    exclude: Iterable[AccountKey] = (),
    agents: Iterable[str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> list[ClaudeAccount]:
    """``accounts``, in their order, that a launch could run on: enabled, signed in, not in
    ``exclude`` (accounts by agent and number: another agent's account in an excluded number
    stays), of an agent in ``agents`` (every agent with account slots when ``None``) whose
    binary is on ``PATH`` (``which``, ``shutil.which`` by default, asked once per agent)."""
    find = which if which is not None else shutil.which
    skip = set(exclude)
    allowed = None if agents is None else set(agents)
    installed: dict[str, bool] = {}

    def on_path(agent: str) -> bool:
        if agent not in installed:
            installed[agent] = find(get_adapter(agent).binary) is not None
        return installed[agent]

    return [
        account
        for account in auto_pickable(accounts)  # a held or key-refused Kimi slot: no one's pick
        if not account.disabled
        and account_key(account) not in skip
        and (allowed is None or account.agent in allowed)
        and on_path(account.agent)
        and core.signed_in(account)
    ]


def enabled_before() -> list[ClaudeAccount]:
    """The accounts enabled by a release whose agent for them still had a switch, and by no one
    since (``core.enabled_before``): rlx picks one by itself only where that switch is on."""
    return [account for account in _read_arranged()[0] if core.enabled_before(account)]


def not_enabled_yet() -> list[ClaudeAccount]:
    """The accounts a launch could run on once the person enables them (``core.needs_opt_in``):
    new ones, signed in, their agent installed here and switched on. For the words of a launch
    that found none; the pick stays theirs."""
    offered = core.account_agents()
    return [
        account
        for account in _read_arranged()[0]
        if account.agent in offered
        and not account.disabled
        and core.needs_opt_in(account)
        and not core.auto_selectable(account)
        and shutil.which(get_adapter(account.agent).binary) is not None
        and core.signed_in(account)
    ]


def choose_any(
    *,
    exclude: Iterable[AccountKey] = (),
    agents: Iterable[str] | None = None,
    live: bool = False,
    least_bad: bool = True,
    fetch: Fetch | None = None,
    which: Callable[[str], str | None] | None = None,
    family: str | None = None,
) -> AgentPick:
    """The best account of ANY agent: the first in the one priority order with headroom.

    Candidates are :func:`usable_accounts` (``exclude`` a hand-over's account, by its agent and
    number, ``agents`` the agents allowed); the rule is :func:`headroom_choice`'s, with ``[accounts]
    switch_at`` and ``prefer`` (#295: ``reset-soonest`` takes, of those under the line,
    the one whose week resets first): the first under the line, else the least used when
    ``least_bad``, read in one round for every candidate, now when ``live`` (a hand-over)
    or through the one-minute cache. An account with a limit mark still in force is
    skipped unread; given the agent's model ``family``, so is one whose week for that
    family is spent or marked (#295's per-family windows). No role, project or flag rung:
    what pins an agent or an account is the caller's. Both ``None`` when nothing is
    usable or nothing could be read.
    """
    accounts, note = _read_arranged()
    if note is not None:
        return AgentPick(None, None, (note,))
    candidates = usable_accounts(accounts, exclude=exclude, agents=agents, which=which)
    if not candidates:
        return AgentPick(None, None, (_NOTHING_TO_PICK,))
    settings = accounts_settings()
    picked, notes = headroom_choice(
        candidates,
        switch_at=settings.switch_at,
        fetch=fetch,
        least_bad=least_bad,
        max_age=None if live else PICK_MAX_AGE_SECONDS,
        family=family,
        prefer=settings.order,
    )
    if picked is None:
        return AgentPick(None, None, tuple(notes))
    return AgentPick(picked.agent, picked, tuple(notes))


def account_agent(ref: str | None, *, role: str | None = None) -> str | None:
    """The agent of the account ``ref`` names (a launch's ``--account``), else of the one
    ``role``'s binding names: naming an account names its agent, so a launch that nothing
    else pins runs it there (``services.agent_launch.resolve``). ``None`` when neither names
    an account that exists: :func:`choose` says why, as it always did. Never raises, and
    makes no store on a machine that has none.

    A role's binding to a DISABLED account names no agent: :func:`choose` skips it with a
    note and goes on, and so does the agent, to the order (review of #14, nit 6). The
    flag's account is the operator's own word and is taken as named, as ``choose`` does."""
    try:
        wanted = ref if ref is not None else _role_binding_ref(role)[0]
        if not wanted:
            return None
        accounts = _read_arranged()[0] if paths.db_path().exists() else core.list_accounts()
        account = _resolve_in(accounts, wanted)
        return None if ref is None and account.disabled else account.agent
    except AmbiguousAccount:
        # A number two agents' accounts hold names no agent: the launch says so rather than
        # run whichever account a later rung's agent has in it (#100).
        raise
    except Exception:
        return None


def agent_pick(
    *,
    fetch: Fetch | None = None,
    which: Callable[[str], str | None] | None = None,
    measure: bool = True,
    family: str | None = None,
) -> AgentPick:
    """The agent a launch that nothing pins runs: the agent of the best usable account.

    A launch's agent rung (``services.agent_launch.resolve``, below ``--agent``, a role's
    binding, a binary and the project's default). Usable accounts of one agent alone
    decide it with no usage read, and leave the account to :func:`choose`. Across agents,
    with ``[accounts] pick = "headroom"``, the rule is :func:`headroom_decision`'s with
    ``unread_keeps_place``: the first account in the order that is not measured over the
    ``switch_at`` line or marked at a limit gives the agent, and when a reading put it
    there, the account too, which :func:`choose` weighs again with that agent's others (one
    usage read for both).

    The person's order picks the agent with automatic usage management on too (owner decision,
    2026-12-24), whatever ``prefer`` says: what resets soonest orders the accounts within that
    agent, which is :func:`choose`'s, so no other agent's account takes a launch for its reset.

    An account whose usage cannot be read (an expired token, an unreachable endpoint: the
    state an account idle for hours normally reads, a session on it refreshes it) is
    unmeasured, not full: it keeps its place, so a lower agent's account never takes the
    launch from it (review of #14, M1; rank 1 is the machine default whatever its
    reading, #406). The account within that agent is then :func:`choose`'s, by its
    ladder: a measured account of the same agent may still go first, else rank 1 of it.

    With nothing measured, with ``pick = "default"`` or with ``measure=False`` (a display of
    the agent, which reads no usage), the first usable account's agent, and ``account`` is
    left to :func:`choose`, whose last rung is that same first account. ``agent=None`` when no
    account is usable, the registry cannot be read, or this machine has no store yet:
    the launch's fallbacks decide (the user's coding agent under App settings).

    ``family`` is the model family the launch runs on an agent of AISquare's model ladders
    (``services.fleet.spawn_runs``), when it is known: its week and its limit marks weigh the
    accounts as :func:`choose`'s headroom rung weighs them (#277), so an account whose week
    of that family is spent is not the pick this rung hands :func:`choose`, which took it
    (review r28 of #113, M1: the Spawn dialog's label named spare, the spawn ran on work).
    Only those agents' accounts record family weeks or family marks, so the one family
    weighs no other agent's account. A launch that names a model of one agent's never asks
    this rung (``agent_launch.resolve``'s ``model`` rung: review r29 of #113, m1), and one
    that names a model no agent claims asks it with ``measure=False``.
    """
    if not paths.db_path().exists():
        return AgentPick(None, None)
    accounts, note = _read_arranged()
    if note is not None:
        return AgentPick(None, None, (note,))
    candidates = usable_accounts(accounts, which=which)
    if not candidates:
        return AgentPick(None, None)
    first = candidates[0]
    if len({account.agent for account in candidates}) == 1:
        return AgentPick(first.agent, None)
    settings = accounts_settings()
    if not measure or not settings.by_room:
        return AgentPick(first.agent, None, (f"{core.label(first)} is first in the order",))
    # Each account by its own reading (#106): a Claude Code account and a Codex account in one
    # number (a 0.9.2 rollback's) are both measured, each by its agent's figure.
    decision = headroom_decision(
        candidates,
        switch_at=settings.switch_at,
        fetch=fetch,
        max_age=PICK_MAX_AGE_SECONDS,
        family=family,
        prefer="priority" if settings.auto_usage else settings.prefer,
        unread_keeps_place=True,
    )
    picked, notes = decision.account, decision.notes
    if picked is None:
        return AgentPick(first.agent, None, (*notes, f"{core.label(first)} is first in the order"))
    if not decision.measured:
        return AgentPick(picked.agent, None, tuple(notes))
    return AgentPick(picked.agent, picked, tuple(notes), decision.readings)


def choose_for_handover(
    explicit: str | None = None,
    *,
    role: str | None,
    project: ProjectInfo | None,
    exclude: Iterable[int],
    automatic: bool = False,
    fetch: Fetch | None = None,
    agent: str = AGENT,
    family: str | None = None,
    max_age: float | None = None,
    task_id: str | None = None,
    ran_on: str | None = None,
) -> AccountChoice:
    """The target of a hand-over: HEADROOM FIRST; the ladder only when nothing can be measured.

    Among ``agent``'s accounts (the agent being moved): a Codex agent moves to a
    Codex account, read offline from its rollouts.

    ``family`` is the agent's model family (its session's model), so an account whose
    week for that family is spent, or that refused it with that family's limit, is no
    target (#277).

    A switch exists to move an agent to the account with room, so the binding
    and project-default rungs — explicit choices for a *launch* — do not get to
    send it somewhere just as full; ``choose(spread=True)`` let them, because
    it consults them above the headroom rung (review of #205, second round).
    ``explicit`` (``--to``) is still the flag rung. ``automatic`` is the
    hand-over the hook starts: it takes only an account UNDER ``switch_at``
    (no least-bad answer, see :func:`headroom_choice`) and otherwise refuses,
    which leaves the agent parked with Claude Code's own wait intact; a manual
    switch keeps the least-bad answer and, when no usage can be read at all,
    falls back to the ladder minus the account being left — and minus an account
    with a limit mark still in force for the agent (#277): only ``--to`` names one.
    Either reads every candidate's usage live, never from the cache a launch uses: it is moving an
    agent off an account that just filled, and a figure even a minute old could
    send it to another that has filled since.

    A registry that cannot be read picks nothing, manual or automatic, and says
    why. Its fallback is the bare directories, where every slot reads as
    enabled, so headroom moved an agent onto a slot the operator had disabled.
    :func:`choose` does not pick from it by headroom or by a default either
    (review of the #205 fold, round 1). ``--to`` still names an account.

    ``max_age`` reads the candidates through the cache instead, that deep: the move
    ``[accounts] before_limit`` makes (F2 of #400), of an agent that hit no limit, whose
    hook read them a moment ago (:func:`headroom_choice`).

    Among the accounts under the line, the target is the balanced pick's (#35,
    :func:`balanced_pick`), the one a launch of ``role`` (working ``task_id``) would take:
    a limit's switch, a switch by hand and asq's *Move* offer all name that account.

    ``ran_on``, the provider the leaving session's spawn recorded (``account_provider.ran_on``
    of its launch spec), keeps it among that provider's accounts whatever its slot's number
    names now (:func:`same_provider`): the switch's own crossing check reads it, so the two
    agree. ``None`` when ``agent`` is not the leaving session's agent: a move across agents
    starts afresh.
    """
    skip = frozenset(exclude)  # read three times below: never an iterator
    if explicit is not None:
        # The flag rung, as named: a `--to` across model providers is refused by the switch
        # itself, before anything stops, in its own words (``fleet.switch``,
        # ``account_provider.crossing``), which an empty answer here would only blur.
        return choose(explicit, role=role, project=project, exclude=skip, fetch=fetch, agent=agent)
    accounts, registry_note = _read_for_handover()
    if registry_note is not None:
        return AccountChoice(None, None, [registry_note])
    assert accounts is not None  # listed, or there is a note
    notes: list[str] = []
    settings = accounts_settings()
    # The leaving session's provider's accounts alone (a Kimi-backed session to a Kimi-backed
    # slot, an Anthropic one never to one: `account_provider.crosses`), of those an automatic
    # pick may take.
    own = auto_pickable(
        same_provider([a for a in accounts if a.agent == agent], skip, agent=agent, ran_on=ran_on)
    )
    decision = headroom_decision(
        own,
        switch_at=settings.switch_at,
        exclude=skip,
        fetch=fetch,
        least_bad=not automatic,
        family=family,
        prefer=settings.order,
        max_age=max_age,
        balance=balance_for(role, task_id, accounts=own),
    )
    notes.extend(decision.notes)
    if decision.account is not None:
        return AccountChoice(decision.account, "headroom", notes, why=decision.why)
    if automatic:
        return AccountChoice(None, None, notes)
    gone = _leaving_account(accounts, skip, agent)
    if not _runs_elsewhere(gone, ran_on):
        fallback = choose(
            None,
            role=role,
            project=project,
            exclude=skip,
            spread=False,
            fetch=fetch,
            agent=agent,
            family=family,
        )
    else:
        # A session on another provider (a Kimi-backed slot's) moves only among that
        # provider's slots an automatic pick may take (``own``): the whole order's rank 1 is
        # an Anthropic account its conversation would not resume on. Never one this round
        # read its key refused, whichever process recorded it first.
        walked: list[str] = []
        answered = [
            account
            for account in own
            if (seen := decision.readings.get(account_key(account))) is None
            or seen.cause not in REFUSED_CAUSES
        ]
        first = preferred_account(_unmarked(answered), skip, walked)
        fallback = AccountChoice(first, "preferred" if first is not None else None, walked)
    # The ladder's rungs read no marks: on a hand-over they are not a choice someone made for
    # THIS move, and with every other account marked the machine default moved the agent
    # back onto the account that had just refused it (review of #304, reviewer-a, major 2).
    # Only `--to` (``explicit``, above) may name a marked account.
    fallback = _not_crossing(fallback, gone, agent, leaving=skip, ran_on=ran_on)
    if fallback.account is not None:
        moment = _now()
        mark = next(
            (m for m in marks_on(fallback.account, limit_marks(now=moment)) if m.blocks(family)),
            None,
        )
        if mark is not None:
            said = f"{core.label(fallback.account)} ({fallback.source}) skipped — "
            return AccountChoice(
                None, None, [*notes, *fallback.notes, said + mark.describe(now=moment)]
            )
    return AccountChoice(fallback.account, fallback.source, [*notes, *fallback.notes])


def _not_crossing(
    choice: AccountChoice,
    gone: ClaudeAccount | None,
    agent: str,
    *,
    leaving: Iterable[int] = (),
    ran_on: str | None = None,
) -> AccountChoice:
    """``choice`` when a session of ``agent`` leaving ``gone`` (the slot in ``leaving``; its
    spawn recorded ``ran_on``) would not cross to another model provider on its account, else
    no account and why, in THE crossing rule's one message (``account_provider.crossing``, the
    one ``fleet switch`` says): never a Kimi-backed session onto an Anthropic account, nor the
    reverse. The ladder's fallback goes through here; ``--to`` is refused by the switch itself
    in the same words."""
    target = choice.account
    if target is None or (gone is None and ran_on is None):
        return choice
    slot = gone.slot if gone is not None else min(leaving, default=None)
    why = account_provider.crossing(agent, slot, target, ran_on=ran_on)
    return choice if why is None else AccountChoice(None, None, [*choice.notes, why])


def spent_on_record(
    account: ClaudeAccount, family: str | None, *, now: datetime | None = None
) -> str | None:
    """Why ``account`` would refuse an agent of ``family`` now, by what is on record alone
    (nothing is asked), in a clause that follows its name (``is spent — …``); ``None`` when
    nothing on record says it would. What ``fleet switch --to`` checks before it moves an agent
    there: an account named by hand reads no usage (``choose``'s flag rung).

    First a limit mark in force that shuts it to ``family`` (:meth:`LimitMark.blocks`: the
    account refused with that limit, or a reading saw that family's week spent), then its newest
    reading on record for the login it holds now, however old, as a floor (:func:`_floor`):
    usage only rises until its window resets, so a window, or ``family``'s week
    (:func:`family_week`, the fullest one for :data:`UNKNOWN_FAMILY`), read 100 % used and not
    reset since is spent now. Said with when it resets."""
    moment = now or _now()
    mark = next((m for m in marks_on(account, limit_marks(now=moment)) if m.blocks(family)), None)
    if mark is not None:
        return f"is spent — {mark.describe(now=moment)}"
    recorded = by_account(
        [account],
        lambda batch: _recorded_usage(
            batch,
            _logins(batch, moment),
            since=moment - LAST_GOOD_LOOKBACK,
            now=moment,
            current=False,
        ),
    )
    last = recorded.get(account_key(account))
    held = _floor(last, moment) if last is not None else None
    if held is None:
        return None
    full: list[tuple[str, datetime | None]] = [
        (_window_words(window.name), window.resets_at)
        for window in held.windows
        if window.used_percent is not None and window.used_percent >= 100
    ]
    week = family_week(held, family)
    if week is not None and week[1] >= 100:
        full.append((f"{week[0]} week", held.family_week_resets_at.get(week[0])))
    if not full:
        return None
    # The one that lifts last: the account takes the agent again only once every one has.
    name, until = max(full, key=lambda each: each[1] or moment)
    if until is None:
        return f"is spent — its {name} is 100% used"
    when = until.astimezone().strftime("%a %H:%M")
    distance = core.format_reset(until, now=moment, clock=False)
    return f"is spent — its {name} is 100% used until {when} ({distance})"


def _window_words(name: str) -> str:
    """A window's name in a sentence: ``five-hour window``, ``week``, ``<name> window``."""
    if name == SESSION_WINDOW:
        return "five-hour window"
    if name == WEEK_WINDOW:
        return "week"
    return f"{name} window"


# --- before the limit (F2 of #400) ---------------------------------------------------------
#
# ``[accounts] before_limit`` moves (or, ``warn``, names) a fleet agent whose account reads
# over ``switch_at``, at a turn end or an idle notice (``services.hooks.check_before_limit``).
# Nothing here polls, and the hooks fetch nothing: they decide from what is ON RECORD
# (``on_record=True``: the shared cache's readings, five minutes deep, no request), and only
# the detached worker reads through the cache, which may ask the endpoint (the agent's account
# five minutes deep, the accounts it could go to a launch's minute deep), never during a
# back-off. A kept reading (:func:`is_kept`) is no live one, and moves nobody.


@dataclass(frozen=True)
class LineReading:
    """An account's live reading against ``switch_at``, for an agent of ``family``."""

    account: ClaudeAccount
    reading: ClaudeUsage
    used: float
    """Percent used of its fuller window (:func:`headroom_percent`)."""
    over: bool
    """At or over the line: the account counts as full."""
    lifts_at: datetime | None
    """When every window over the line has reset, and the account is under it again; ``None``
    when one of them named no reset, or none is over."""

    def lifts_within(self, minutes: int, *, now: datetime | None = None) -> bool:
        """Whether the account is under the line again within ``minutes``: a wait that is
        cheaper than a cold start elsewhere, as after a limit (``wait_if_reset_within_minutes``)."""
        if self.lifts_at is None:
            return False
        return self.lifts_at - (now or _now()) <= timedelta(minutes=minutes)


def has_passed(when: datetime, *, now: datetime | None = None) -> bool:
    """Whether ``when`` — a window's reset — is past, by the clock readings are taken on."""
    return when <= (now or _now())


def _on_record(
    accounts: Sequence[ClaudeAccount], *, max_age: float, now: datetime | None = None
) -> dict[int, ClaudeUsage]:
    """What :func:`cached_usage` would serve ``accounts`` without a fetch: each one's reading
    recorded in the last ``max_age`` seconds for the token it holds now (:func:`_logins`).
    Nothing is asked."""
    moment = now or _now()
    since = moment - timedelta(seconds=max_age)
    return _served(accounts, _logins(accounts, moment), since=since, now=moment)


def line_reading(
    slot: int,
    *,
    switch_at: int,
    family: str | None = None,
    on_record: bool = False,
    fetch: Fetch | None = None,
    now: datetime | None = None,
    agent: str = AGENT,
) -> LineReading | None:
    """Account ``slot`` against ``switch_at`` for an agent of ``family``, by a LIVE reading;
    ``None`` when there is none: the account cannot be read, or the reading is a kept one (the
    last good figure of a failed read, or a back-off's), which moves no agent — and with
    ``on_record``, when nothing is on record. A registry that cannot be read is no answer.

    ``on_record`` reads what the cache holds and asks nothing: a hook's read. Otherwise it is
    read through :func:`cached_usage`, :data:`USAGE_MAX_AGE_SECONDS` deep: the worker's.

    ``agent`` is the agent running on ``slot`` (the fleet row's; Claude Code's for a row that
    names none): the account is ``agent``'s in that number, never another agent's account in
    the same number (a 0.9.2 rollback's), and ``None`` when it has none there (#106).
    """
    accounts, note = _read_for_handover()
    if accounts is None or note is not None:
        return None
    account = next((a for a in accounts if account_key(a) == (agent, slot)), None)
    if account is None or account.slot not in signed_in_slots([account], now=now):
        return None
    if on_record:
        reading = _on_record([account], max_age=USAGE_MAX_AGE_SECONDS, now=now).get(slot)
    else:
        reading = cached_usage([account], fetch=fetch, now=now)[slot]
    if reading is None or not reading.available or is_kept(reading):
        return None
    used = headroom_percent(reading, family)
    if used is None:
        return None
    windows = [
        (reading.session_percent, reading.session_resets_at),
        (reading.week_percent, reading.week_resets_at),
    ]
    week = family_week(reading, family)
    if week is not None:
        windows.append((week[1], reading.family_week_resets_at.get(week[0])))
    over = [when for percent, when in windows if percent is not None and percent >= switch_at]
    resets = [when for when in over if when is not None]
    lifts_at = max(resets) if resets and len(resets) == len(over) else None
    return LineReading(account, reading, used, used >= switch_at, lifts_at)


def room_on_record(
    leaving: int,
    *,
    switch_at: int,
    family: str | None = None,
    agent: str = AGENT,
    now: datetime | None = None,
) -> bool:
    """Whether an account of ``agent`` other than ``leaving`` may take an agent of ``family``,
    by what is on record alone (nothing is asked): ``False`` only when every candidate the
    automatic pick would weigh (:func:`choose_for_handover`, among the agent's own accounts) is
    known not to — at a limit mark for the family, its family week spent, or its live reading
    on record at or over ``switch_at`` — or the registry cannot be read, when that pick takes
    nothing. A candidate with no live reading on record may: only a read can say, and that is
    the worker's.

    A hook's question (F2 of #400): with every other account over the line, a turn end then
    reads none of them, however long that lasts, where a pick a minute deep re-read each one a
    minute at every turn end.
    """
    accounts, note = _read_for_handover()
    if accounts is None or note is not None:
        return False
    moment = now or _now()
    marks = limit_marks(now=moment)
    theirs = [account for account in accounts if account.agent == agent]
    signed = signed_in_keys(theirs, now=moment)
    candidates = [
        account
        for account in theirs
        if not account.disabled
        and account.slot != leaving
        and account_key(account) in signed
        and not any(mark.blocks(family) for mark in marks_on(account, marks))
    ]
    readings = by_account(
        candidates,
        lambda batch: _on_record(batch, max_age=USAGE_MAX_AGE_SECONDS, now=moment),
    )
    for account in candidates:
        reading = readings.get(account_key(account))
        if reading is None or not reading.available or is_kept(reading):
            return True
        week = family_week(reading, family)
        if week is not None and week[1] >= 100:
            continue
        used = headroom_percent(reading, family)
        if used is None or used < switch_at:
            return True
    return False


@dataclass(frozen=True)
class MoveRoom:
    """Whether a limited agent can be moved to another account of its agent by hand, and if
    not, when it can (:func:`move_room`)."""

    open: bool
    """An account *Move* may take it to (asq's agent view offers it)."""
    at: datetime | None = None
    """With none open: when the first of those accounts' limits lifts, and one is; ``None``
    when none is shut by a limit (it has no other account enabled and signed in)."""


def move_room(
    leaving: int | None,
    *,
    agent: str = AGENT,
    family: str | None = None,
    now: datetime | None = None,
) -> MoveRoom:
    """Whether an account of ``agent`` other than ``leaving`` can take a limited agent of
    ``family`` by hand: one enabled and signed in (:func:`_move_candidates`), at no limit it
    named for ``family`` (its limit mark). A move by hand takes the least-bad of those whatever
    their usage reads (:func:`choose_for_handover`, not ``automatic``), so no usage is read
    here: the registry, the logins and the marks. The logins are read through the memo that
    keeps each Keychain read a few seconds: a cold read asks the Keychain once for each of
    ``agent``'s accounts with a recorded login, a read the memo still holds asks nothing, and
    it is read only for a failed hand-over's row. With none open, when the first of them is
    again: its marks' latest end. A registry that cannot be read has none open, and no time,
    as the pick takes nothing from it.

    The needs-you lane's words for a failed hand-over (RA16) are read off this, so they say
    what asq's agent view offers when it is opened: *Move*, or the time it is offered, or that
    no account can take the agent. The view's pick leaves out every account this does not
    count (:func:`kept_from_a_move`), so the two read one rule."""
    accounts, note = _read_for_handover()
    if accounts is None or note is not None:
        return MoveRoom(False)
    moment = now or _now()
    candidates = _move_candidates(accounts, leaving, agent=agent, now=moment)
    if not candidates:
        return MoveRoom(False)
    marks = limit_marks(now=moment)
    lifts: list[datetime] = []
    for account in candidates:
        shut = [mark.until for mark in marks_on(account, marks) if mark.blocks(family)]
        if not shut:
            return MoveRoom(True)
        lifts.append(max(shut))
    return MoveRoom(False, min(lifts))


def _move_candidates(
    accounts: Sequence[ClaudeAccount], leaving: int | None, *, agent: str, now: datetime
) -> list[ClaudeAccount]:
    """The accounts a move by hand may take an agent of ``agent`` on ``leaving`` to: that
    agent's (a Codex agent's are Codex accounts), enabled, signed in by their own login
    (:func:`signed_in_keys`), and not the one it leaves. The one rule :func:`move_room` (the
    lane's words) and :func:`kept_from_a_move` (the view's *Move*) read."""
    theirs = [account for account in accounts if account.agent == agent]
    signed = signed_in_keys(theirs, now=now)
    return [
        account
        for account in theirs
        if not account.disabled and account.slot != leaving and account_key(account) in signed
    ]


def kept_from_a_move(
    leaving: int | None, *, agent: str = AGENT, now: datetime | None = None
) -> frozenset[int]:
    """The numbers of ``agent``'s accounts a move by hand may not take an agent on ``leaving``
    to: ``leaving`` itself, and each one :func:`move_room` does not count (disabled, or not
    signed in: :func:`_move_candidates`). asq's *Move* leaves them out of its pick
    (``choose_for_handover``'s ``exclude``), so a role binding or a project default on an
    account that is signed out is skipped there as the lane's words skip it, and *Move* names
    the account the next rung picks, or none (review of #787, m1). A registry that cannot be
    read keeps only ``leaving``: the pick takes nothing from it either."""
    kept = {leaving} if leaving is not None else set()
    accounts, note = _read_for_handover()
    if accounts is None or note is not None:
        return frozenset(kept)
    takes = {
        account.slot
        for account in _move_candidates(accounts, leaving, agent=agent, now=now or _now())
    }
    kept.update(account.slot for account in accounts if account.agent == agent)
    return frozenset(kept - takes)


def account_pin(role: str | None, *, named: bool, agent: str = AGENT) -> str | None:
    """Why an agent of ``role`` stays on its account whatever its usage reads, or ``None``.

    ``named`` is its launch's ``--account`` (``LaunchSpec.account_pinned``). Then the role's
    binding to an account (``team bind <role> --account``), and a binding that sets
    ``agent``'s directory by hand (Claude Code's ``CLAUDE_CONFIG_DIR``, Codex's
    ``CODEX_HOME``), which no default overrides (#9). A hand-over after a limit
    still moves each of them; ``[accounts] before_limit``, which acts on none (F2 of #400),
    asks here. A config that cannot be read pins nothing, as it binds nothing.
    """
    if named:
        return "named with --account"
    bound, _note = _role_binding_ref(role)
    if bound:
        return f"bound to account {bound}"
    if _binding_names_a_directory(role, agent):
        return f"its binding sets {core.kind(agent).home_env}"
    return None


# --- signing in -------------------------------------------------------------------------


def not_installed(agent: str = AGENT) -> ClaudeNotInstalled:
    """The refusal for a missing agent, with the command that installs it."""
    return ClaudeNotInstalled(
        f"{core.agent_label(agent)} is not installed — install it first: "
        f"{core.kind(agent).install_command}"
    )


def begin_sign_in(
    slot: int | str | None,
    *,
    agent: str = AGENT,
    region: str | None = None,
    sign_in: str | None = None,
) -> ClaudeAccount:
    """The account a sign-in is about: a fresh slot of ``agent`` when ``slot`` is ``None``, its
    sign-in pointed at ``region`` where its agent has regions (``AgentAccounts.regions``), or
    made the way ``sign_in`` names where it has several (``AgentAccounts.sign_in_for``).

    ``slot`` is a number, or an agent-qualified one (``codex:5``) where two agents'
    accounts hold it (:func:`account_named`). Refuses without the agent installed, or with one
    too old (:func:`startable`), before making a directory nothing could use.
    """
    found = account_named(slot) if slot is not None else None
    whose = found.agent if found is not None else agent
    startable(whose)
    if slot is None:
        return core.create_account(agent, region=region, sign_in=sign_in)
    if found is None:
        raise NoSuchAccount(
            f"no {_whose(agent, core.list_accounts())} account in slot {slot}"
            + prog.shell_advice(f" — see: {prog.word()} accounts")
        )
    return found


def account_named(ref: int | str) -> ClaudeAccount | None:
    """The account ``ref`` names by its number (:func:`core.find_account`), or as
    ``codex:5``; ``None`` when none holds it. A bare number two agents' accounts hold is
    refused (:class:`AmbiguousAccount`), never taken for the first listed (#100's reopen:
    a row's *Log in* and *Remove* acted on the other account)."""
    text = str(ref).strip()
    number = core.slot_number(text)
    if number is not None:
        held = [account for account in core.list_accounts() if account.slot == number]
        if len(held) > 1:
            raise _two_in_one_number(text, held)
        return core.find_account(number)
    if core.qualified_slot(text) is None:
        return None
    try:
        return _find_in(core.list_accounts(), text, note=None, agent=None)
    except NoSuchAccount:
        return None


def ref_for(account: ClaudeAccount, accounts: Iterable[ClaudeAccount] | None = None) -> str:
    """How a command names ``account``: its number, or ``codex:5`` where another agent's
    account holds that number too (among ``accounts``; by default the added ones, read from
    their folders: a plain home's number is never another's), where the bare number is
    refused (#100's reopen)."""
    listed = core.all_managed_accounts() if accounts is None else accounts
    return core.ref_among(account, listed)


def sign_in_command(account: ClaudeAccount) -> list[str]:
    """What a sign-in window runs: our own ``accounts run``, so one place sets the environment.

    With the agent's own sign-in arguments after the slot: none for Claude Code,
    whose first session signs in; ``login --device-auth`` for Codex (``accounts run <n>
    login --device-auth`` is ``codex login --device-auth`` in the slot's home: a URL and a
    one-time code to enter on any device); the slot's own way for an agent with several
    (``core.sign_in_of``).
    """
    return [
        sys.executable,
        "-m",
        "aisquare",
        "accounts",
        "run",
        ref_for(account),
        *core.sign_in_of(account).args,
    ]


CARRIED_VARS = (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR, core.CONFIG_DIR_VAR, core.TMPDIR_VAR)
"""What decides which directory a slot IS: the aisquare home, and the default's two variables."""


def carried_vars(agent: str = AGENT) -> tuple[str, ...]:
    """:data:`CARRIED_VARS` for a window of ``agent``: the home, and that agent's variables."""
    return (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR, *core.account_vars(core.kind(agent)))


def carry_environment(
    command: Sequence[str],
    environ: Mapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
    agent: str = AGENT,
) -> tuple[list[str], dict[str, str]]:
    """``command`` and the variables to set so a tmux window sees THIS process's slots.

    A tmux window inherits the environment of whoever started the private
    server, which may be another shell entirely: a different ``CLAUDE_CONFIG_DIR``
    would make ``accounts run 1`` (or ``launch --account 1``) open a login other
    than the one this process calls the default, and a different
    ``AISQUARE_HOME`` would resolve a managed slot under the wrong home. So the
    three variables travel with the window as this process sees them:

    - a variable this process HAS is set on the window (``tmux -e``), as an
      absolute path resolved against this process's working directory — the
      window starts somewhere else (the home directory, an agent's worktree),
      and ``CLAUDE_CONFIG_DIR=./profile`` must keep naming the directory the
      page is reading rather than a sibling of the new cwd;
    - a variable this process does NOT have is unset for the child through
      ``env -u``, because ``-e`` can only set and the server's retained value
      must not leak in as ours. A blank value counts as unset, as it does for
      ``core.claude_accounts.default_config_dir``;
    - the two account variables are the plain claude's as this process knows
      them (``core.plain_environment``). A process under one of our slots (a
      hand-over worker, a manager on slot 2 spawning) has them naming that
      slot, and carried as they stood, ``launch --account 1`` in the window
      kept them and ran on the slot (review of #205, sixth round).

    ``agent`` is whose window it is: a Codex window carries ``CODEX_HOME`` (the
    plain codex's, by the same rule) in place of Claude Code's two.
    """
    source = os.environ if environ is None else environ
    view = {
        paths.RLX_HOME_ENV: source.get(paths.RLX_HOME_ENV, ""),
        paths.HOME_ENV_VAR: source.get(paths.HOME_ENV_VAR, ""),
        **core.plain_environment(source, agent=agent),
    }
    carried = carried_vars(agent)
    base = Path.cwd() if cwd is None else cwd
    to_set: dict[str, str] = {}
    for var in carried:
        value = view.get(var, "").strip()
        if value:
            path = paths.expand_user(Path(value))
            # A `~olduser/…` naming a home this machine does not have travels as written,
            # as this shell holds it: expanding it raised, and joined to the cwd it named a
            # directory there for the window's claude to make (review of #257).
            to_set[var] = value if paths.names_no_home(path) else str((base / path).absolute())
    to_unset = [var for var in carried if var not in to_set]
    argv = list(command)
    if to_unset:
        env_binary = shutil.which("env") or "/usr/bin/env"
        argv = [env_binary, *(flag for var in to_unset for flag in ("-u", var)), *argv]
    return argv, to_set


def sign_in_window_command(
    account: ClaudeAccount,
    environ: Mapping[str, str] | None = None,
    *,
    cwd: Path | None = None,
) -> tuple[list[str], dict[str, str]]:
    """The sign-in window's command and variables: ``accounts run <slot>``, this process's view."""
    return carry_environment(sign_in_command(account), environ, cwd=cwd, agent=account.agent)


def open_sign_in_window(
    account: ClaudeAccount,
    server: TmuxServer,
    *,
    cwd: Path | None = None,
    environ: Mapping[str, str] | None = None,
    config: FleetSettings | None = None,
) -> WindowInfo:
    """Start a Claude Code session for ``account`` in the fleet's tmux server, detached.

    For a Codex account the window runs ``codex login --device-auth`` in the slot's home
    instead (:func:`sign_in_command`), which writes ``auth.json`` and exits.

    The UI renders the window in a pane and polls :func:`sign_in_landed`; the
    working directory is the home directory, exactly what a fresh terminal
    would give ``claude``; the environment is this process's view of what the
    slot means (:func:`carry_environment`), resolved against THIS process's
    working directory, not the window's.

    Opened as every window at the fleet's socket is (``fleet.open_window``): it starts the
    fleet's server when none runs, so the rows of a server that exited there forget its
    start first, and a socket path a running server lost refuses it with
    ``fleet.FleetError``. Started past both, after a ``kill-server`` every live row was held
    for good, and over a freed path the agents of the server that lost it were stranded
    (review of #259, round 3). Imported here, as ``fleet`` imports this module. ``config`` is
    the ``[fleet]`` section ``server`` was made for: that check asks the rows of its socket,
    and without it reads ``config.toml`` again (review of #259, round 5).
    """
    from aisquare.services import fleet as fleet_service

    command, env = sign_in_window_command(account, environ)
    return fleet_service.open_window(
        server,
        SIGN_IN_SESSION,
        name=f"account-{account.slot}",
        cwd=cwd if cwd is not None else Path.home(),
        command=command,
        env=env,
        config=config,
        agent=account.agent,  # its login's home: whether SSH may start the server for it
    )


class LoginUnreadable(AccountsError, core.LoginUnreadable):
    """The stored login could not be read (a locked or refusing Keychain): a sign-in window
    opened over it could not tell the login it was opened over from a new one."""


def login_fingerprint(account: ClaudeAccount) -> str | None:
    """A digest of the stored login, or ``None`` when none is stored: the account's agent's
    (``AgentAccounts.login_fingerprint``: Claude Code's token and expiry, Codex's
    ``auth.json`` tokens).

    So a sign-in window opened to RE-authenticate an account can tell the login
    it was opened over from a fresh one: an expired or rejected token is still
    a signed-in directory, and :func:`sign_in_landed` alone would answer at the
    first poll, before the user had done anything. A digest, never the token. Read
    afresh (a login is what changes here), so never on the UI thread. A store that
    would not say raises :class:`LoginUnreadable` with its reason: ``None`` there
    would let the login already stored count as the new one at the first poll.
    """
    try:
        return core.kind(account.agent).login_fingerprint(account)
    except core.LoginUnreadable as exc:
        raise LoginUnreadable(str(exc)) from exc


def _login_digest(creds: core.ClaudeCredentials) -> str:
    """:func:`login_fingerprint` of Claude Code credentials already read (the usage cache's
    key too)."""
    return core.login_digest(creds)


def sign_in_landed(account: ClaudeAccount, *, since: str | None = None) -> ClaudeIdentity | None:
    """Who the directory is now signed in as, once the agent has stored its login.

    ``since`` is :func:`login_fingerprint` as the window opened, for a re-auth:
    the login lands only once the stored one is a different login (a refreshed
    or new token), not the expired or rejected one the window was opened over —
    Claude Code's, or the ``auth.json`` a Codex ``login`` writes over. Read afresh,
    as :func:`login_fingerprint` is, and once. A store that would not say (a
    Keychain locked mid-window) is no landing: the window keeps waiting.
    """
    identity = core.identity(account)
    if identity is None:
        return None
    try:
        stored = core.kind(account.agent).login_fingerprint(account)
    except core.LoginUnreadable:
        return None
    if stored is None or (since is not None and stored == since):
        return None
    return identity


def shared_login_note(account: ClaudeAccount) -> str:
    """What a sign-in on ``account`` adds to its words in a named home, when it is the plain
    login no variable points elsewhere (``~/.claude``, ``~/.codex``): that it signs the agent
    in for the whole computer, shared with the other homes. ``""`` otherwise: a managed
    account is the home's own, and the default home's plain login is the computer's anyway.
    A 0.10.2 known limit (the hub's ruling on #90; docs/home-layout.md); no command (R13)."""
    if account.managed or not paths.this_home_is_named():
        return ""
    machine = core.launched_home(account.agent, {})  # its default folder, no variable set
    if agent_core.dir_identity(account.config_dir) != agent_core.dir_identity(machine):
        return ""
    return (
        f" — this signs {core.agent_label(account.agent)} in for this whole computer, shared "
        "with your other rlx homes"
    )


def refresh_profile(
    account: ClaudeAccount, *, fetch: Fetch | None = None, force: bool = False
) -> None:
    """Ask who ``account``'s login is, for an agent whose login names nobody (``AgentAccounts.
    profile``: Kimi Code's ``/me``, through ``fetch``, :func:`http_get` unless given), when its
    profile is missing, old or another login's: what a sign-in that landed runs before
    :func:`complete_sign_in` (the add command, the Accounts page), so the slot names the login
    that landed rather than nobody until its next usage read. ``force`` asks however fresh it
    is: the person just switched the login's workspace in the agent. Nothing for every other
    agent. Best effort: a failure leaves the profile as it was."""
    kept = core.kind(account.agent).profile
    if kept is None:
        return
    with contextlib.suppress(Exception):
        kept.refresh(account, now=_now(), fetch=fetch or http_get, force=force)


def complete_sign_in(account: ClaudeAccount) -> ClaudeAccountStatus:
    """Wire the newly signed-in directory like any other: aisquare's hooks into its settings.

    ``agents connect <agent> --config-dir <slot>``'s own call, for the slot's agent, in
    the config dir it reads there (``core.agent_config_dir``). Not where another rlx home's
    hooks are (``agent_core.other_home``: a named home's plain account, ``~/.claude``, RB2):
    the login is this one's, the hooks that home's, and they are left as they are. Nothing to
    wire for an agent whose homes take none (``core.ready_home`` writes what it needs).
    """
    if not core.takes_hooks(account.agent):
        try:
            core.ready_home(account)
        except (ValueError, OSError) as exc:
            return describe(account).model_copy(update={"detail": f"Signed in; {exc}"})
        return describe(account)
    home = core.agent_config_dir(account)
    other = agent_core.other_home(account.agent, home)
    if other is not None:
        said = agents_service.other_home_said(other)
        return describe(account).model_copy(update={"detail": f"Signed in; {said}"})
    try:
        agents_service.connect(account.agent, home)
    except (ValueError, OSError) as exc:
        # Login has already landed. Keep the account and report the partial
        # success through both the terminal and the Accounts page.
        return describe(account).model_copy(
            update={"hooks_installed": False, "detail": f"Signed in; hook setup failed: {exc}"}
        )
    return describe(account)


def abandon_sign_in(account: ClaudeAccount) -> bool:
    """A sign-in that never landed leaves no slot behind. Returns whether one was discarded.

    Asked afresh: a login Claude Code stored after the last look (the window's poll a
    second ago) is the slot's, and a slot deleted from under it leaves its Keychain item
    behind for whichever slot takes the number next.
    """
    if not account.managed or core.signed_in(account, fresh=True):
        return False
    core.discard_account(account)
    return True


class LandedNotWired(AccountsError):
    """A cancelled sign-in's login had landed after all, and aisquare's hooks did not install
    there: the slot is kept, signed in (:func:`settle_sign_in`; the cause is chained)."""


def settle_sign_in(account: ClaudeAccount) -> ClaudeAccountStatus | bool:
    """A fresh slot's sign-in, cancelled: kept and wired when its login landed after all
    (:func:`complete_sign_in`'s status), else discarded (:func:`abandon_sign_in`'s answer).

    Kept and not wired raises :class:`LandedNotWired`, so a caller does not read the
    failure as a sign-in that changed nothing: the page said "nothing changed" of a slot it
    had kept (review of #259, round 16)."""
    if sign_in_landed(account) is not None:
        try:
            return complete_sign_in(account)
        except Exception as exc:  # whatever wiring the hooks raised: the slot is kept anyway
            raise LandedNotWired(str(exc)) from exc
    return abandon_sign_in(account)


# --- removing -------------------------------------------------------------------------------


class LiveOnSlot(AccountsError):
    """A removal refused: fleet agents still run on the slot, whose sign-in the removal takes, or
    Claude Code sessions on an Amazon Ergo slot, whose key it deletes."""


class SessionsOnSlot(LiveOnSlot):
    """The same for an Amazon Ergo slot no fleet agent runs on, but Claude Code sessions do."""


def _live_on(account: ClaudeAccount) -> list[FleetAgent]:
    """The fleet rows not ended, in any project, whose agent runs on ``account``."""
    with store_session() as store:
        return [
            row
            for row in store.live_fleet_agents()
            if (row.agent or core.AGENT) == account.agent and row.account_slot == account.slot
        ]


def _bridged_sessions(account: ClaudeAccount) -> int:
    """How many Claude Code sessions run on ``account`` now when its provider is bridged
    (Amazon Ergo's), by the bridge's own check (``provider_bridge.bridge_sessions``); 0 for any
    other slot."""
    found = claude_provider.provider_of(account)
    if found is None or not found.spec.bridged:
        return 0
    from aisquare.services import provider_bridge

    return provider_bridge.bridge_sessions(account)


def _stop_or_reap(rows: Sequence[FleetAgent]) -> str:
    """`` (`rlx fleet stop --project <p> <label>`, …, `rlx fleet reap --project <p>`)``: each
    row's own stop, and a reap for each project they run in, every command naming its project
    (``project_service.fleet_command``). The rows are from every project, and a fleet command
    without ``--project`` acts on the active one. Empty when no row's project is known."""
    from aisquare.services import project as project_service

    with store_session() as store:
        projects = {
            row.project_id: store.get_project(row.project_id, include_forgotten=True)
            for row in rows
        }
    groups = []
    for project_id, project in projects.items():
        if project is None:
            continue
        stops = [
            project_service.fleet_command("stop", project, row.label)
            for row in rows
            if row.project_id == project_id
        ]
        commands = [*stops, project_service.fleet_command("reap", project)]
        groups.append(", ".join(f"`{command}`" for command in commands))
    return f" ({'; '.join(groups)})" if groups else ""


def remove(account: ClaudeAccount, *, notes: list[str] | None = None, force: bool = False) -> Path:
    """Forget a managed slot: hooks out of its settings, the directory renamed beside itself.

    ``notes`` collects what happened to role bindings that named the slot by
    number (see :func:`_retarget_bindings`), for the caller to show.

    A slot fleet agents still run on is refused (:class:`LiveOnSlot`), naming them, unless
    ``force``: its sign-in and its sessions leave with the directory, so they go on on nothing
    and a restart finds no account. A provider-backed slot's refusal (Kimi Code's, Amazon
    Ergo's) names its provider: the removal deletes its key, which their next request reads
    (``apiKeyHelper``, or Ergo's bridge). An Amazon Ergo slot is refused for any Claude Code
    session, a fleet agent's or not, by the bridge's own check (:func:`_bridged_sessions`): the
    removal stops the bridge they send to. Forced, ``notes`` names them.
    """
    if not account.managed:
        raise AccountsError(
            f"slot {account.slot} is the {core.label(account)} of this machine, not an "
            f"account rlx added — sign out of it {core.kind(account.agent).sign_out} instead"
        )
    if live := _live_on(account):
        who = ", ".join(row.label for row in live)
        one = len(live) == 1
        agents, run = (f"agent {who}", "runs") if one else (f"agents {who}", "run")
        # One agent is "it", as the rest of the sentence says it (the #785 pre-review's nit).
        their, them = ("its", "it") if one else ("their", "them")
        if not force:
            if claude_provider.is_provided(account):
                found = claude_provider.provider_of(account)
                label = found.spec.service if found is not None else claude_provider.SERVICE
                on, loses = (
                    f"runs on {label} and",
                    f"deletes its key, so {their} next request fails",
                )
            else:
                on, loses = "is in use:", "takes its sign-in and its sessions away"
            raise LiveOnSlot(
                f"{core.label(account)} (slot {account.slot}) {on} the fleet's {agents} still "
                f"{run} on it: removing it {loses} — stop {them} first, or reap {them} if "
                f"{their} window is gone"
                + prog.shell_advice(f"{_stop_or_reap(live)}, or remove it anyway with --force")
            )
        if notes is not None:
            fails = f": {their} next request fails" if claude_provider.is_provided(account) else ""
            notes.append(f"removed while the fleet's {agents} ran on it{fails}")
    elif sessions := _bridged_sessions(account):
        one = sessions == 1
        said = f"{sessions} Claude Code session{'' if one else 's'}"
        their, them = ("its", "it") if one else ("their", "them")
        if not force:
            raise SessionsOnSlot(
                f"{core.label(account)} (slot {account.slot}) runs on "
                f"{claude_provider.ERGO_LABEL} and {said} still {'runs' if one else 'run'} on "
                f"it: removing it stops its bridge and deletes its key, so {their} next request "
                f"fails — quit {them} first"
                + prog.shell_advice(", or remove it anyway with --force")
            )
        if notes is not None:
            notes.append(f"removed while {said} ran on it: {their} next request fails")
    identity = core.identity(account)  # read before the rename moves the directory
    slot = core.kind(account.agent)
    in_folder = slot.signed_in(account) and slot.keychain_item(account) is None
    # The alias too, from the registry itself: a caller holding a plain
    # directory record (``core.create_account`` hands one out) knows none.
    alias = account.alias or next(
        (
            a.alias
            for a in _read_arranged()[0]
            if (a.agent, a.slot) == (account.agent, account.slot)
        ),
        None,
    )
    # The directory is leaving either way; a settings.json we cannot parse is not a stop.
    with contextlib.suppress(Exception):
        agents_service.disconnect(account.agent, core.agent_config_dir(account))
    # Read before the key goes: a key-signed slot (Kimi Code, Amazon Ergo) is no "slot that
    # had no login".
    provider = claude_provider.provider_of(account)
    signed_by = None
    if provider is not None:
        kimi = claude_provider.names_kimi(provider.name)
        # "a Claude Code on Kimi key account" reads as no kind of account at all.
        signed_by = "an account on a Kimi key" if kimi else f"a {provider.label} key account"
    from aisquare.services import key_denies

    guarding = key_denies.guard_of(account)  # kept in its folder, which is leaving
    if provider is not None and provider.spec.bridged:
        # Its bridge stops and its token goes before the key file and the directory do.
        from aisquare.services import provider_bridge

        provider_bridge.forget(account)
    if claude_provider.forget_key(account) and notes is not None and provider is not None:
        notes.append(_key_deleted(provider))
    elif in_folder and provider is None and notes is not None:
        notes.append("its sign-in is still in that folder: delete the folder to remove it")
    kept = core.kind(account.agent).profile
    if kept is not None:
        # Who rlx said it was goes with the slot (decision 104): never kept in the retired
        # folder, nor handed to the role bindings below.
        for name in kept.files:
            (account.config_dir / name).unlink(missing_ok=True)
    moved = core.remove_account(account)
    with contextlib.suppress(Exception):  # a rule left names a file that is gone: harmless
        key_denies.take_denies_back(guarding)
    # After the rename, never before: the number is free again the moment the
    # directory moves, and a default or alias left behind would be inherited by
    # whatever `add` puts in that slot next.
    forget_arrangement(account.slot, account)
    # Only an email can stand in for the slot: an API-key login reads `API key`; and never one
    # rlx kept for display alone (a profile's, decision 104).
    email = identity.email if identity is not None and "@" in identity.email else None
    if kept is not None:
        email = None
    _retarget_bindings(account.slot, alias, email, notes, signed_by=signed_by)
    return moved


def _key_deleted(provider: claude_provider.SlotProvider) -> str:
    """What a removal says of a provider-backed slot's key file: deleted here, still valid at
    its provider until revoked there."""
    if claude_provider.names_kimi(provider.name):
        return (
            "its Kimi Code key file was deleted (the key itself stays valid in the "
            "Kimi Code Console until you revoke it there)"
        )
    return (
        f"its {provider.spec.key_noun} file was deleted (the key itself stays valid in "
        f"{provider.spec.key_source} until you revoke it there)"
    )


def _retarget_bindings(
    slot: int,
    alias: str | None,
    email: str | None,
    notes: list[str] | None,
    *,
    signed_by: str | None = None,
) -> None:
    """Role bindings that named the removed slot by NUMBER or ALIAS now name its email, or nothing.

    A project default is a row of ours and ``forget_arrangement`` drops it; a
    role binding is a line in ``config.toml`` that stored the reference as
    typed, and a ``2`` left behind would be inherited by whoever the next
    ``add`` signs into slot 2 — the very hazard the registry guards the default
    against (review of #205, finding 8). The alias has the same hazard one
    step later: ``forget_arrangement`` frees it, and naming the next account
    ``work`` again is the ordinary thing to do (second round). The email keeps
    the operator's intent and dangles honestly: ``launch`` refuses with the
    rung named, ``doctor`` flags it, and it resolves again the day that person
    signs back in. With no email to name (a slot that never signed in, or one signed by a
    key: ``signed_by`` says which, ``an account on a Kimi key``), the binding's account is
    cleared instead. Both go through the one config writer, ``bind_role``.
    """
    # The notes, where asq shows them (Settings > Accounts' Remove notice), say *preset*, as
    # its Spawn dialog and App settings do (Q15; tester #4949); a shell's are as they were.
    app = prog.in_app()
    try:
        bindings = settings_service.role_account_bindings()
    except Exception as exc:  # an unreadable config.toml is doctor's to report
        if notes is not None:
            unread = "presets" if app else "role bindings"
            notes.append(f"{unread} not checked ({type(exc).__name__}: {exc})")
        return
    for role, ref in sorted(bindings.items()):
        typed = ref.strip()
        if typed != str(slot) and not _same_alias(alias, typed):
            continue
        named = f"slot {slot}" if typed == str(slot) else f"alias {typed!r} (slot {slot})"
        try:
            if email:
                settings_service.bind_role(role, account=email)
                note = (
                    f"{role}'s preset named {named}; it now names {email} — refused at launch "
                    "until that account is signed in again, or the preset names another"
                    if app
                    else f"role {role} was bound to {named}; it now names {email} — refused at "
                    "launch until that account is signed in again, or re-bound"
                )
            else:
                settings_service.bind_role(role, clear_account=True)
                what = signed_by or "which had no login"
                note = (
                    f"{role}'s preset named {named}, {what} — the preset's account is cleared"
                    if app
                    else f"role {role} was bound to {named}, {what} — the account binding is "
                    "cleared"
                )
        except Exception as exc:
            whose = f"{role}'s preset" if app else f"role {role}"
            note = f"{whose} still names {named} — config.toml could not be written ({exc})"
        if notes is not None:
            notes.append(note)


# --- running ------------------------------------------------------------------------------------


def session_env(account: ClaudeAccount, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a plain session on ``account`` runs with.

    The tracing identity is dropped (``core.spawn.untraced_env``): a session
    started from the Accounts page or from ``accounts run`` is not a board role
    and must not file its work under whichever traced session happened to
    start it.

    With the agent's own switch for a session begun on another of its accounts
    (``account_move_env``: ``accounts run <slot> --resume …`` of a session a switch moved),
    unless ``base`` sets it.

    Without the credentials the agent would hand to every command it runs
    (``capabilities.tool_child_secrets``: Kimi Code's ``KIMI_MODEL_*``…), as
    ``aisquare launch`` leaves them out (``agent_launch.drop_tool_child_secrets``): the
    session runs on the slot's own sign-in, and its sign-in and refresh need none.
    """
    adapter = get_adapter(account.agent)
    env = core.apply_launch_env(untraced_env(base), account, shell=base)
    for name, value in adapter.account_move_env().items():
        env.setdefault(name, value)
    for name in held_secrets(adapter.capabilities.tool_child_secrets, list(env)):
        del env[name]
    return env


def by_hand(
    account: ClaudeAccount,
    argv: Sequence[str],
    base: Mapping[str, str] | None = None,
    *,
    folder: Path | None = None,
) -> tuple[AgentStart, dict[str, str]]:
    """How ``argv``, the account's agent with a person's own words, is started from ``folder``
    (this one), and its environment: :func:`session_env`, with what holds back the project's own
    code until they trust it (``AgentAccounts.by_hand``). ``ValueError`` or ``OSError`` where it
    cannot be: nothing is then started."""
    env = session_env(account, base)
    if not account.managed:
        return AgentStart(list(argv)), env
    slots = core.kind(account.agent)
    return slots.by_hand(account.config_dir, folder or Path.cwd(), argv, env), env


def _leave_it_to_the_child(signum: int, frame: Any) -> None:
    """The parent's SIGINT handler while Claude Code runs: the keypress was for the child."""


def run_session(
    account: ClaudeAccount,
    args: Sequence[str] = (),
    *,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run Claude Code on ``account`` in the foreground and wait; the exit status comes back.

    This is the terminal's sign-in: ``aisquare accounts add`` starts the session
    here, the user signs in inside it and leaves it, and the caller then asks
    :func:`sign_in_landed`. Registered in ``core.spawn.SEAMS`` as excluded.

    Ctrl-C belongs to Claude Code while it runs: the terminal delivers SIGINT
    to the whole foreground group, and a first Ctrl-C only interrupts Claude
    Code's current turn, so a parent that died on it would leave the session
    orphaned and the slot half-made. For the child's lifetime this process
    answers SIGINT with a handler that does nothing — a Python-level handler,
    NOT ``SIG_IGN``: an ignored disposition is inherited across ``exec`` and
    would have made Claude Code itself deaf to the signal, where a handler is
    reset to the default in the child. Main thread only (a signal handler
    cannot be set elsewhere), and the previous disposition is restored after.
    """
    binary = startable(account.agent)
    previous: Any = None
    on_main_thread = threading.current_thread() is threading.main_thread()
    if on_main_thread:
        previous = signal.signal(signal.SIGINT, _leave_it_to_the_child)
    try:
        start, given = by_hand(account, [binary, *args], env)
        completed = subprocess.run(  # argv, never a shell
            start.argv, env=given, cwd=start.folder, check=False
        )
    finally:
        if on_main_thread:
            signal.signal(signal.SIGINT, previous)
    return int(completed.returncode)


# --- what the accounts share: folder trust and settings.json (core.claude_sharing) --------


@dataclass(frozen=True)
class TrustChange:
    """What sharing folder trust did to one account's trust file (``.claude.json``, a
    Codex ``config.toml``)."""

    account: ClaudeAccount
    outcome: Literal["trusted", "already", "skipped", "failed"]
    """``trusted``: entries were written (:attr:`folders`); ``already``: nothing was
    missing; ``skipped``: the agent never started there (Claude Code's), or an agent asked for
    what only a person gives (``services.project_trust``); ``failed``: :attr:`reason`."""
    folders: tuple[str, ...] = ()
    reason: str | None = None


@dataclass(frozen=True)
class SettingsChange:
    """What sharing ``settings.json`` did to one managed account, or what it holds."""

    account: ClaudeAccount
    outcome: Literal["shared", "already", "merged", "kept", "unshared", "own", "none", "failed"]
    """``shared``: linked now; ``already``: was linked; ``merged``: a slot whose own
    settings decide its login (a Kimi one's) holds the plain claude's permissions in its own
    file, merged now or before (:func:`core.claude_sharing.merge_permissions`); ``kept``:
    left as its own, for :attr:`reason`; ``unshared``: its link became its own copy;
    ``own`` / ``none``: what it holds, untouched; ``failed``: :attr:`reason`."""
    backup: Path | None = None
    """The copy of its own settings.json a link replaced, beside it."""
    reason: str | None = None


SHARED_ENV = "AISQUARE_ACCOUNTS_SHARED"
"""The slot ``fleet spawn`` shared into (:func:`share_for_launch`), set on its window, so the
window's ``aisquare launch`` does not read the accounts' ``.claude.json`` files again for the
share just made: files of tens of MB on a long-used account (review of #259, round 21). The
launch takes it out of the agent's environment."""


class SharedNote(str):
    """A :func:`share_for_launch` note that says a share was made (a folder's trust
    copied, settings.json linked), not one that could not be: a receipt shows it as done,
    not as a warning. Still a ``str``, so a caller that prints the notes needs nothing."""

    __slots__ = ()


def share_for_launch(
    folder: Path | sharing.TrustScope | None = None,
    *,
    account: ClaudeAccount | None = None,
    env: Mapping[str, str] | None = None,
    agent: str = AGENT,
) -> list[str]:
    """Share into the account a launch in ``folder`` runs on what ``[accounts]`` says to.

    Right before ``aisquare launch`` replaces itself with the agent, and before ``fleet
    spawn`` opens its window (so the receipt carries the note). The account is ``account``
    when the launch chose one, else the one whose home the launch's ``env`` leads ``agent``
    to (default: this process's), and nothing is done for a directory that is no account
    of ours. ``folder`` defaults to the working directory; a spawn whose worktree is not
    made yet passes the scope it will have (:func:`core.claude_sharing.worktree_scope`).

    - ``share_trust``: when no entry decides the folder there and another account of the
      same agent's trusts it, that entry is copied, by the agent's accounts slot
      (``trust``: Claude Code's ``.claude.json``, ``core.claude_sharing``; Codex's
      ``config.toml``, ``core.codex_sharing``). Trust nobody gave is never written, nor
      over an account's own no: the agent asks, and ``fleet ls`` says it waits.
    - ``share_settings``: a managed Claude Code account's ``settings.json`` becomes a link
      to the plain claude's, its own kept beside it (:func:`share_settings`); Codex's
      settings are its own.

    The notes say what changed, or why it could not; a launch is never refused for it.
    """
    whose = account.agent if account is not None else agent
    try:
        knobs = accounts_settings()
        if not (knobs.share_trust or knobs.share_settings or knobs.share):
            return []
        trust = core.kind(whose).trust if whose in core.account_agents() else None
        accounts = _agent_accounts(whose)
        if len(accounts) < 2:
            return []  # one account: no trust to copy from, no plain claude's settings to link
        target = (
            next((one for one in accounts if one.slot == account.slot), account)
            if account is not None
            else _account_of_env(os.environ if env is None else env, accounts, whose)
        )
        if target is None:
            return []
        notes: list[str] = []
        if knobs.share_trust and trust is not None:
            base = (
                folder
                if isinstance(folder, sharing.TrustScope)
                else sharing.trust_scope(Path.cwd() if folder is None else folder)
            )
            slot = core.kind(whose).project_answers
            notes += (
                _share_trust_into(target, trust.scope(base), accounts, trust)
                if slot is None
                else _share_an_answer_into(target, base, accounts, slot)
            )
        if knobs.share_settings and core.kind(whose).shares_settings and target.managed:
            notes += _share_settings_into(target)
        notes += _share_parts_into(target)
        return notes
    except Exception as exc:  # an observer of the launch: it costs the sharing, never the launch
        return [f"nothing was shared into this launch's account ({exc})"]


def _agent_accounts(agent: str) -> list[ClaudeAccount]:
    """:func:`list_accounts`' accounts of ``agent``: the ones its folder trust is shared
    between, each agent's in its own file (``AgentAccounts.trust``)."""
    return [account for account in list_accounts() if account.agent == agent]


def _claude_code_accounts() -> list[ClaudeAccount]:
    """:func:`list_accounts`' Claude Code accounts: the only ones ``settings.json`` is
    shared between (the plain claude's)."""
    return _agent_accounts(AGENT)


def _account_of_env(
    env: Mapping[str, str], accounts: Sequence[ClaudeAccount], agent: str = AGENT
) -> ClaudeAccount | None:
    """The account whose home ``agent`` started with ``env`` reads, if ours: its accounts
    slot's answer (``AgentAccounts.launched_account``; Claude Code's by the ``.claude.json``
    it reads, the plain one's beside its directory)."""
    return core.kind(agent).launched_account(env, accounts)


def _decided(records: Mapping[str, bool], scope: sharing.TrustScope) -> bool:
    """Whether an entry of ``records`` decides ``scope``'s folder: trusted, or the human's no
    on that account (Codex's ``untrusted``), which no share overrides."""
    return any(key in records for key in scope.covering)


def _share_trust_into(
    target: ClaudeAccount,
    scope: sharing.TrustScope,
    accounts: Sequence[ClaudeAccount],
    trust: FolderTrust,
) -> list[str]:
    """Copy an entry of ``scope`` into ``target`` from the first account with one."""
    name = core.label(target)
    try:
        own = trust.read(target)
    except sharing.NotStartedYet:
        return []  # its first run asks for a login before any folder
    except sharing.SharingError as exc:
        return [_trust_not_shared(target, scope, exc)]
    if _decided(own, scope):
        return []
    for other in accounts:
        if other.slot == target.slot:
            continue
        try:
            key = trusted_by(trust.read(other), scope)
        except sharing.SharingError:
            continue
        if key is None:
            continue
        try:
            trust.grant(target, key)
        except sharing.SharingError as exc:
            return [_trust_not_shared(target, scope, exc)]
        return [SharedNote(f"{key} is trusted on {core.label(other)} — now on {name} too")]
    return []


def _share_an_answer_into(
    target: ClaudeAccount,
    scope: sharing.TrustScope,
    accounts: Sequence[ClaudeAccount],
    slot: ProjectAnswers,
) -> list[str]:
    """:func:`_share_trust_into` for an agent that asks nobody: a person's yes that holds in
    ``scope``'s folder, as they gave it, into ``target`` where it has no answer."""
    try:
        if slot.said(scope, target.config_dir) is not None:
            return []
        others = (each for each in accounts if each.slot != target.slot)
        other = next((each for each in others if _says_yes(each, slot, scope)), None)
        if other is None:
            return []
        slot.copy(other, target, scope.key)
    except sharing.SharingError as exc:
        return [_trust_not_shared(target, scope, exc)]
    whose, name = core.label(other), core.label(target)
    return [SharedNote(f"{scope.key} is trusted on {whose} — now on {name} too")]


def _says_yes(account: ClaudeAccount, slot: ProjectAnswers, scope: sharing.TrustScope) -> bool:
    try:
        return slot.said(scope, account.config_dir) is True
    except sharing.SharingError:
        return False


def trust_command(folder: Path | None) -> str:
    """``rlx accounts trust <folder>``, its first word the program's and quoted for this shell
    (``core.program.words``): ``shlex.quote`` wrapped a Windows path in single quotes, which
    cmd.exe passes on as part of the path (review of #259, round 20). ``<dir>`` for a folder
    not known. The word was a literal ``aisquare`` with a folder, so one row read
    ``aisquare`` or ``rlx`` by whether its folder was found (R19)."""
    if folder is None:
        return f"{prog.word()} accounts trust <dir>"
    return prog.words("accounts", "trust", str(folder))


def held_back(adapter: AgentAdapter, folder: Path, home: Path) -> list[str]:
    """The note of a launch in ``folder`` on config dir ``home`` that goes without what the
    project brings (``AgentAdapter.held_back``), with how a person ends that; ``[]`` for none."""
    said: bool | None = None
    try:
        held = adapter.held_back(folder, home)
        slot = adapter.accounts.project_answers if adapter.accounts is not None else None
        if held and slot is not None:
            with contextlib.suppress(sharing.SharingError):
                said = slot.said(sharing.trust_scope(folder), home)
    except Exception:  # an observer of the launch, which goes without them all the same
        return []
    if not held:
        return []
    note = f"this project brings {', '.join(held)}: "
    if said is None:
        return [
            f"{note}{adapter.label} reads a project's own settings only once you trust the project"
            + prog.shell_advice(
                f". You do that with `{trust_command(folder)}`; an agent cannot",
                app=", which rlx asks you when you start one yourself",
            )
        ]
    return [
        f"{note}{adapter.label} goes without it, as you said"
        + prog.shell_advice(
            f". `{trust_command(folder)}` changes that",
            app=f". You can change that in {places.EXPERIMENTAL_IN_SETTINGS}",
        )
    ]


def _trust_not_shared(target: ClaudeAccount, scope: sharing.TrustScope, exc: Exception) -> str:
    return (
        f"folder trust could not be shared into {core.label(target)}: {exc} — approve "
        f"{core.agent_label(target.agent)}'s question there once"
    ) + prog.shell_advice(f", or `{trust_command(scope.folder)}`")


def _trusting_agents() -> list[tuple[str, FolderTrust]]:
    """Every agent with account slots that records folder trust, with its records' slot."""
    return [
        (agent, trust)
        for agent in core.account_agents()
        if (trust := core.kind(agent).trust) is not None
    ]


def _nobody_asked(agent: str) -> str | None:
    """Without a person to ask there is no yes to a project's own code."""
    from aisquare.services import project_trust

    return project_trust.ONLY_A_PERSON


def trust_everywhere(
    folder: Path, *, ask: Callable[[str], str | None] = _nobody_asked
) -> tuple[sharing.TrustScope, list[TrustChange]]:
    """Trust ``folder`` on every account at once — ``aisquare accounts trust <dir>``.

    Each agent's accounts in its own file (``AgentAccounts.trust``). The entry written is
    the one the agent's own yes there would write (the canonical repository root, else the
    folder: :attr:`~core.claude_sharing.TrustScope.key`). An account any entry already
    trusts it on is left as it is; one whose entry says no to it (Codex's ``untrusted``) is
    left too, and reported, as that is the human's to change. The human's own command, so
    ``[accounts] share_trust`` is not consulted.

    For an agent that runs a project's code and asks nobody (``project_answers``) the record is
    rlx's, and a yes replaces a no. ``ask`` puts the question to the person before anything is
    written, for each such agent with an account that has no yes: ``None`` for their yes, else why
    there is none (``services.project_trust``).
    """
    from aisquare.services import project_trust

    base = sharing.trust_scope(folder)
    changes: list[TrustChange] = []
    why = {
        agent: ask(agent)
        for agent, _ in _trusting_agents()
        if (slot := core.kind(agent).project_answers) is not None
        and _some_without(agent, slot, base)
    }
    for agent, trust in _trusting_agents():
        scope = trust.scope(base)
        slot = core.kind(agent).project_answers
        for account in _agent_accounts(agent):
            try:
                if slot is not None:
                    reason = why.get(agent, _nobody_asked(agent))
                    changes.append(_answered(account, slot, base, reason))
                    if changes[-1].outcome == "trusted":
                        project_trust.yes_to_show(agent, base.key)
                    continue
                records = trust.read(account)
                if trusted_by(records, scope) is not None:
                    changes.append(TrustChange(account, "already"))
                    continue
                if _decided(records, scope):
                    said = next(key for key in scope.covering if key in records)
                    raise sharing.SharingError(
                        f"its {trust.file_name} says not to trust {said} — change it there"
                    )
                written = trust.grant(account, scope.key)
            except sharing.NotStartedYet as exc:
                changes.append(TrustChange(account, "skipped", reason=str(exc)))
                continue
            except sharing.SharingError as exc:
                changes.append(TrustChange(account, "failed", reason=str(exc)))
                continue
            changes.append(TrustChange(account, "trusted", folders=tuple(written)))
    return base, changes


def _some_without(agent: str, slot: ProjectAnswers, base: sharing.TrustScope) -> bool:
    """Whether an account of ``agent`` that can be read has no yes for ``base``'s folder."""
    for account in _agent_accounts(agent):
        with contextlib.suppress(sharing.SharingError):
            if not slot.said(base, account.config_dir):
                return True
    return False


def _answered(
    account: ClaudeAccount, slot: ProjectAnswers, base: sharing.TrustScope, why: str | None
) -> TrustChange:
    """:func:`trust_everywhere` on one account of an agent that asks nobody: a person's yes kept,
    in place of a no too, unless there is a reason ``why`` they gave none."""
    if slot.said(base, account.config_dir):
        return TrustChange(account, "already")
    if why is not None:
        return TrustChange(account, "skipped", reason=why)
    slot.allow(account, base)
    return TrustChange(account, "trusted", folders=(base.key,))


def trust_for_start(folder: Path, *, role: str, agent: str = AGENT) -> ClaudeAccount | None:
    """Trust ``folder`` on the one account a start of ``role`` there runs on, when the person has
    just said to start an agent in it: *Your week*'s own folder, which rlx made and holds only what
    it wrote (``services.share.maker``; the dialog says so before *Start*). Only that account, never
    over a no of theirs, and only that folder: the entry written is the folder's own, not the one a
    yes at the agent's question records (:attr:`~core.claude_sharing.TrustScope.key`), which in a
    home kept in git is the whole repository's. The account; ``None`` where none could be given it,
    and then the agent asks in its pane, as it does of any folder."""
    trust = core.kind(agent).trust if agent in core.account_agents() else None
    if trust is None or core.kind(agent).project_answers is not None:
        return None  # no question of its own to be answered
    account = choose(role=role, agent=agent).account
    if account is None:
        account = _account_of_env(os.environ, _agent_accounts(agent), agent)
    if account is None:
        return None
    scope = trust.scope(sharing.trust_scope(folder))
    spelled = (sharing.project_key(scope.folder), str(scope.folder))
    own = next((key for key in scope.covering if key in spelled), None)
    if own is None:
        return None  # this agent trusts no folder by itself
    try:
        if not _decided(trust.read(account), scope):
            trust.grant(account, own)
    except sharing.SharingError:
        return None
    return account


def sync_trust(
    *, ask: Callable[[str], str | None] = _nobody_asked
) -> tuple[list[TrustChange], int]:
    """Copy every folder an account trusts into every account of its agent —
    ``accounts trust --sync``.

    Folders that no longer exist are not copied; their count comes back beside the
    changes. An account whose own entry already decides a folder (trusted, or the human's
    no) is not given another. One write per account, or one per folder for an account whose
    file refuses one of them, which keeps the rest (:func:`_grant_each`). The yeses for an agent
    that asks nobody are copied where ``ask`` has no reason against it (:func:`trust_everywhere`).
    """
    changes: list[TrustChange] = []
    gone: set[str] = set()
    for agent, trust in _trusting_agents():
        accounts = _agent_accounts(agent)
        slot = core.kind(agent).project_answers
        why = ask(agent) if slot is not None and len(accounts) > 1 else None
        if why is not None:
            changes += [TrustChange(account, "skipped", reason=why) for account in accounts]
            continue
        made, missing = _sync_agent(accounts, trust, slot)
        changes += made
        gone |= missing
    return changes, len(gone)


def _sync_agent(
    accounts: Sequence[ClaudeAccount], trust: FolderTrust, slot: ProjectAnswers | None = None
) -> tuple[list[TrustChange], set[str]]:
    """:func:`sync_trust` among one agent's accounts: the changes, and the folders gone. A
    person's answers rlx keeps (``slot``) are copied as they were given."""
    read: dict[int, dict[str, bool] | sharing.SharingError] = {}
    every: dict[str, None] = {}
    for account in accounts:
        try:
            records = trust.read(account)
        except sharing.SharingError as exc:
            read[account.slot] = exc
            continue
        read[account.slot] = records
        every.update(dict.fromkeys(key for key, yes in records.items() if yes))
    folders = [key for key in every if os.path.isdir(key)]
    scopes = [(key, trust.scope(sharing.trust_scope(Path(key)))) for key in folders]
    changes: list[TrustChange] = []

    def grant(to: ClaudeAccount, *keys: str) -> list[str]:
        if slot is None:
            return trust.grant(to, *keys)
        for key in keys:
            for other in accounts:
                held = read[other.slot]
                if other.slot != to.slot and isinstance(held, dict) and held.get(key):
                    slot.copy(other, to, key)
        return list(keys)

    for account in accounts:
        found = read[account.slot]
        if isinstance(found, sharing.SharingError):
            outcome: Literal["skipped", "failed"] = (
                "skipped" if isinstance(found, sharing.NotStartedYet) else "failed"
            )
            changes.append(TrustChange(account, outcome, reason=str(found)))
            continue
        missing = [
            key
            for key, scope in scopes
            if not (_decided(found, scope) if slot is None else key in found)
        ]
        if not missing:
            changes.append(TrustChange(account, "already"))
            continue
        try:
            written = grant(account, *missing)
        except sharing.SharingError as exc:
            changes += _grant_each(account, grant, missing, exc)
            continue
        changes.append(TrustChange(account, "trusted", folders=tuple(written)))
    return changes, set(every) - set(folders)


def _grant_each(
    account: ClaudeAccount,
    grant: Callable[..., list[str]],
    keys: Sequence[str],
    refused: sharing.SharingError,
) -> list[TrustChange]:
    """``keys`` granted on ``account`` one at a time, once the grant of them all was
    ``refused`` (the file left as it was): what one folder's entry refuses keeps the others.
    A Codex ``config.toml`` with a ``[projects."<key>"]`` table of its own for one of them
    and no ``trust_level`` failed the whole account, every other folder with it (review r16
    of #113, 4/8). What was written, then what was not; ``refused`` alone when nothing was."""
    written: list[str] = []
    reasons: dict[str, None] = {}
    for key in keys:
        try:
            written += grant(account, key)
        except sharing.SharingError as exc:
            reasons[str(exc)] = None
    if not written:
        return [TrustChange(account, "failed", reason=str(refused))]
    changes = [TrustChange(account, "trusted", folders=tuple(written))]
    if reasons:
        changes.append(TrustChange(account, "failed", reason="; ".join(reasons)))
    return changes


def settings_source() -> Path:
    """The ``settings.json`` every managed account shares: the plain claude's."""
    return sharing.settings_path(core.default_account())


def settings_refusal(source: Path | None = None) -> str | None:
    """Why the plain claude's ``settings.json`` cannot be the shared one, or ``None``."""
    source = settings_source() if source is None else source
    if not os.path.isfile(source):
        if os.path.exists(source):  # a folder, a pipe
            return f"the plain claude's settings.json is not a regular file ({source})"
        return f"the plain claude has no settings.json yet ({source})"
    try:
        login = sharing.login_keys(
            sharing.read_settings(source, "the plain claude's settings.json")
        )
    except sharing.SharingError as exc:
        return str(exc)
    if login:
        return (
            f"the plain claude's settings.json sets {', '.join(login)}, which decide a "
            "login — shared, every account would sign in as one"
        )
    return None


def settings_overview() -> tuple[Path, str | None, list[SettingsChange]]:
    """The shared file, why it cannot be shared (if so), and what each managed account holds."""
    source = settings_source()
    held = [
        SettingsChange(account, _settings_held(account, source))
        for account in _claude_code_accounts()
        if account.managed
    ]
    return source, settings_refusal(source), held


def _settings_held(
    account: ClaudeAccount, source: Path
) -> Literal["shared", "merged", "own", "none"]:
    """What ``account``'s settings.json is: :func:`core.claude_sharing.settings_state`, or
    ``merged`` for a slot that takes the plain claude's permissions into its own."""
    state = sharing.settings_state(account, source)
    if state == "own" and _merges_permissions(account) and sharing.merged_into(account):
        return "merged"
    return state


def _merges_permissions(account: ClaudeAccount) -> bool:
    """Whether ``account`` takes the plain claude's permissions into its own settings.json
    rather than linking to it: a slot whose provider is not Anthropic (a Kimi-backed one),
    whose own file decides its login and so is never linked (``claude_provider``)."""
    return claude_provider.provider_of(account) is not None


def share_settings(*, now: datetime | None = None) -> tuple[Path, list[SettingsChange]]:
    """Link every managed account's ``settings.json`` to the plain claude's —
    ``aisquare accounts settings --sync``. :class:`AccountsError` when that file cannot be
    the shared one (:func:`settings_refusal`)."""
    source = settings_source()
    refusal = settings_refusal(source)
    if refusal is not None:
        raise AccountsError(refusal)
    moment = now or _now()
    return source, [
        _link_settings(one, source, moment) for one in _claude_code_accounts() if one.managed
    ]


def _link_settings(account: ClaudeAccount, source: Path, now: datetime) -> SettingsChange:
    if sharing.settings_state(account, source) == "shared":
        return SettingsChange(account, "already")
    if _merges_permissions(account):
        return _merge_settings(account, source)
    try:
        backup = sharing.link_settings(account, source, now=now)
    except sharing.SharingError as exc:
        return SettingsChange(account, "kept", reason=str(exc))
    except OSError as exc:
        return SettingsChange(account, "failed", reason=exc.strerror or str(exc))
    return SettingsChange(account, "shared", backup=backup)


def _merge_settings(account: ClaudeAccount, source: Path) -> SettingsChange:
    """``share_settings`` for a slot that cannot link (:func:`_merges_permissions`): the plain
    claude's permissions merged into its own settings.json, its login and model its own, and
    rlx's board commands made sure of in its own allow, clear of a plain ask broader than they
    are, and the groups it once allowed whole taken out; a plain deny merged whatever it
    catches (``claude_provider.board_rules``, ``retired_board_rules``)."""
    try:
        sharing.merge_permissions(
            account,
            source,
            own_rules=claude_provider.board_rules(),
            retired=claude_provider.retired_board_rules(),
        )
    except sharing.SharingError as exc:
        return SettingsChange(account, "kept", reason=str(exc))
    except OSError as exc:
        return SettingsChange(account, "failed", reason=exc.strerror or str(exc))
    return SettingsChange(account, "merged")


def _share_settings_into(target: ClaudeAccount) -> list[str]:
    """``share_settings`` at a launch: link ``target``'s, saying why not when it cannot."""
    source = settings_source()
    if sharing.settings_state(target, source) == "shared":
        return []
    name = core.label(target)
    refusal = settings_refusal(source)
    if refusal is not None:
        return [f"settings.json is not shared into {name}: {refusal}"]
    if _merges_permissions(target):
        try:
            changed = sharing.merge_permissions(
                target,
                source,
                own_rules=claude_provider.board_rules(),
                retired=claude_provider.retired_board_rules(),
            )
        except (sharing.SharingError, OSError) as exc:
            return [f"the plain claude's permissions are not merged into {name}: {exc}"]
        return [SharedNote(f"{name} now holds the plain claude's permissions")] if changed else []
    change = _link_settings(target, source, _now())
    if change.outcome == "shared":
        kept = f" (its own kept as {change.backup.name})" if change.backup is not None else ""
        return [SharedNote(f"{name} now reads the plain claude's settings.json{kept}")]
    return [f"settings.json is not shared into {name}: {change.reason}"]


def unshare_settings() -> tuple[Path, list[SettingsChange]]:
    """Give every linked managed account its own copy again — ``accounts settings --unshare``.

    Each keeps the settings it has now; none follows the plain claude's any more. With
    ``[accounts] share_settings`` still on, the next launch links it again.
    """
    source = settings_source()
    changes: list[SettingsChange] = []
    for account in _claude_code_accounts():
        if not account.managed:
            continue
        try:
            unlinked = sharing.unlink_settings(account, source)
        except OSError as exc:
            changes.append(SettingsChange(account, "failed", reason=exc.strerror or str(exc)))
            continue
        state = sharing.settings_state(account, source)
        changes.append(SettingsChange(account, "unshared" if unlinked else state))
    return source, changes


# --- [accounts] share: what an agent's accounts have in common (P2-W7; its adapter's parts) --
#
# Which parts an agent shares is its adapter's (``AgentAccounts.share_parts``: Claude Code's
# memory, skills, agents, commands, CLAUDE.md and plugins; Codex's AGENTS.md and skills); that
# a linked part is linked, and a merged one merged, is the same for every agent
# (``core.account_sharing``). One switch names a part, and applies to every agent that has it.


@dataclass(frozen=True)
class PartChange:
    """What ``accounts share`` did to one part on one account, or what it holds there."""

    account: ClaudeAccount
    part: str
    outcome: Literal[
        "linked",
        "already",
        "unlinked",
        "restored",
        "refused",
        "failed",
        "shared",
        "own",
        "none",
        "elsewhere",
        "merged",
    ]
    detail: str | None = None
    """The kept copy's name, the reason a part was refused, or what a memory merge noted."""

    def as_json(self) -> dict[str, object]:
        return {
            "slot": self.account.slot,
            "account": core.label(self.account),
            "part": self.part,
            "outcome": self.outcome,
            "detail": self.detail,
        }


def share_part_names() -> list[str]:
    """Every part any agent with accounts shares, by name, each once, in the order the
    agents are registered and declare them."""
    return list(
        dict.fromkeys(
            part.name for agent in core.account_agents() for part in core.kind(agent).share_parts
        )
    )


def _part_of(agent: str, name: str) -> SharePart | None:
    return next((part for part in core.kind(agent).share_parts if part.name == name), None)


def entry_dir(account: ClaudeAccount) -> Path:
    """The folder ``account``'s agent keeps its entries in (``AgentAccounts.config_dir``)."""
    return core.kind(account.agent).config_dir(account.config_dir)


def plain_entry_dir(agent: str) -> Path:
    """The same, for the plain home of ``agent``: what its managed accounts link to."""
    return core.kind(agent).config_dir(core.default_account(agent=agent).config_dir)


def merged_part(agent: str) -> str | None:
    """The name of the part ``agent``'s accounts share by merging (Claude Code's ``memory``,
    the fake agent's ``scratch``), or ``None`` for an agent that shares none that way."""
    return next((p.name for p in core.kind(agent).share_parts if p.how == "merge"), None)


def _memory_agent() -> str | None:
    """The agent whose accounts share a merged part, if any (one: Claude Code's)."""
    return next((a for a in core.account_agents() if core.kind(a).memory is not None), None)


def shared_memory_root(agent: str | None = None) -> Path:
    """Where ``memory`` keeps each project's auto memory: under the aisquare home, outside
    every ``.claude`` path on purpose (anthropics/claude-code#98044: since 2.1.280 every
    auto-memory write prompts when it lands under a linked ``.claude`` directory).
    ``agent`` defaults to the one that has such a part."""
    whose = agent or _memory_agent()
    memory = core.kind(whose).memory if whose is not None else None
    if memory is None:
        raise ValueError("no agent here shares its memory")
    return paths.shared_memory_dir(memory.root_name)


def shared_memory_directory(agent: str, cwd: Path) -> Path | None:
    """The directory ``[accounts] share = ["memory"]`` gives a launch of ``agent`` in ``cwd``
    for its auto memory, or ``None`` (the part is off, or ``agent`` has no such part). Every
    launch gets it, the plain home's too, so all of them read and write one directory per
    project; the launch hands it over by ``AgentAccounts.memory.apply``."""
    try:
        memory = core.kind(agent).memory if agent in core.account_agents() else None
        if memory is None:
            return None
        if merged_part(agent) not in accounts_settings().share:
            return None
        return shared_memory_root(agent) / memory.key(cwd)
    except Exception:  # an unreadable config shares nothing
        return None


def share_status() -> list[PartChange]:
    """What every account holds for every part its agent shares: the linked parts per
    managed slot, and a merged part (``memory``) as on (``shared``) or off (``none``) for
    the machine."""
    knobs = accounts_settings()
    held: list[PartChange] = []
    for account in list_accounts():
        for part in core.kind(account.agent).share_parts:
            if part.how == "merge":
                state: PartChange = PartChange(
                    account, part.name, "shared" if part.name in knobs.share else "none"
                )
            elif account.managed:
                state = PartChange(
                    account,
                    part.name,
                    sharing.part_state(entry_dir(account), part, plain_entry_dir(account.agent)),
                )
            else:
                continue
            held.append(state)
    return held


def enable_share(parts: Sequence[str], *, now: datetime | None = None) -> list[PartChange]:
    """Turn ``parts`` on: write them into ``[accounts] share`` and apply them now, to every
    agent that has them.

    Linked parts link every managed slot's entry (its own kept beside it); one linked
    anywhere else is refused and left as it is. ``memory`` merges every account's
    ``projects/<key>/memory/`` into the shared directory the first time it is turned on
    (nothing overwritten; a file that differs is kept as ``<name>.slot<N>.md``).
    Idempotent: a part already on changes nothing. A part no agent here shares is a
    ``ValueError``.
    """
    unknown = [name for name in parts if name not in share_part_names()]
    if unknown:
        raise ValueError(f"no account here shares {', '.join(unknown)}")
    config = load_config()
    fresh = [name for name in parts if name not in config.accounts.share]
    config.accounts.share = list(dict.fromkeys([*config.accounts.share, *parts]))
    save_config(config)
    moment = now or _now()
    changes: list[PartChange] = []
    for name in parts:
        for agent in core.account_agents():
            part = _part_of(agent, name)
            if part is None:
                continue
            if part.how == "merge":
                changes += _merge_memory(agent) if name in fresh else []
                continue
            for account in _agent_accounts(agent):
                if account.managed:
                    changes.append(_link_part(account, part, plain_entry_dir(agent), moment))
    return changes


def disable_share(parts: Sequence[str]) -> list[PartChange]:
    """Turn ``parts`` off: out of ``[accounts] share``, and every linked entry back to the
    slot's own copy (the one :func:`enable_share` kept), exactly as it was. ``memory``
    stops being passed to launches; the shared directory stays where it is."""
    config = load_config()
    config.accounts.share = [part for part in config.accounts.share if part not in parts]
    save_config(config)
    changes: list[PartChange] = []
    for name in parts:
        for agent in core.account_agents():
            part = _part_of(agent, name)
            if part is None or part.how == "merge":
                continue
            source = plain_entry_dir(agent)
            for account in _agent_accounts(agent):
                if not account.managed:
                    continue
                here = entry_dir(account)
                was = sharing.part_state(here, part, source)
                if was != "shared":  # nothing of ours to undo: say what it holds
                    changes.append(PartChange(account, name, was))
                    continue
                try:
                    restored = sharing.unlink_part(here, part, source)
                except OSError as exc:
                    changes.append(PartChange(account, name, "failed", exc.strerror or str(exc)))
                    continue
                if restored is not None:
                    changes.append(PartChange(account, name, "restored", restored.name))
                else:
                    changes.append(PartChange(account, name, "unlinked"))
    return changes


def _link_part(
    account: ClaudeAccount, part: SharePart | str, source: Path, now: datetime
) -> PartChange:
    """Link ``account``'s entry for ``part`` (a part of its agent's, or its name) to the plain
    home's ``source``; what happened."""
    found = _part_of(account.agent, part) if isinstance(part, str) else part
    name = part if isinstance(part, str) else part.name
    if found is None:
        return PartChange(account, name, "refused", f"{core.label(account)} shares no {name}")
    here = entry_dir(account)
    try:
        if sharing.part_state(here, found, source) == "shared":
            return PartChange(account, name, "already")
        kept = sharing.link_part(here, found, source, now=now)
    except sharing.SharingError as exc:
        return PartChange(account, name, "refused", str(exc))
    except OSError as exc:
        return PartChange(account, name, "failed", exc.strerror or str(exc))
    return PartChange(account, name, "linked", kept.name if kept is not None else None)


def _merge_memory(agent: str) -> list[PartChange]:
    """Every account's per-project memory into the shared root, once (:func:`enable_share`)."""
    memory = core.kind(agent).memory
    merged = merged_part(agent)
    if memory is None or merged is None:
        return []
    root = shared_memory_root(agent)
    changes: list[PartChange] = []
    accounts = _agent_accounts(agent)
    held = {account.slot: memory.projects(account) for account in accounts}
    for key in sorted({key for projects in held.values() for key in projects}):
        sources = [
            (f"slot{account.slot}", held[account.slot][key])
            for account in accounts
            if key in held[account.slot]
        ]
        by_label = {f"slot{account.slot}": account for account in accounts}
        for label, note in sharing.merge_memory(sources, root / key):
            changes.append(PartChange(by_label[label], merged, "merged", f"{key}: {note}"))
    return changes


def _share_parts_into(target: ClaudeAccount) -> list[str]:
    """``[accounts] share`` at a launch: link the parts ``target`` does not have yet (a slot
    made after they were turned on), saying what changed or why it could not."""
    knobs = accounts_settings()
    linked = [
        part
        for part in core.kind(target.agent).share_parts
        if part.how == "link" and part.name in knobs.share
    ]
    if not linked or not target.managed:
        return []
    notes: list[str] = []
    for part in linked:
        change = _link_part(target, part, plain_entry_dir(target.agent), _now())
        name = core.label(target)
        if change.outcome == "linked":
            kept = f" (its own kept as {change.detail})" if change.detail else ""
            plain = core.kind(target.agent).plain_label
            notes.append(SharedNote(f"{name} now shares the {plain}'s {part.name}{kept}"))
        elif change.outcome in ("refused", "failed"):
            notes.append(f"{part.name} is not shared into {name}: {change.detail}")
    return notes
