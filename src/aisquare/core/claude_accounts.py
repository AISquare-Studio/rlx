"""Claude Code accounts the CLI owns: one config directory per numbered slot.

Claude Code keeps a login inside the directory ``CLAUDE_CONFIG_DIR`` names
(``~/.claude`` when the variable is unset), so a second account is a second
directory and a launch that points the variable at it. Operators have run that
by hand as shell aliases (``alias c2='CLAUDE_CONFIG_DIR=~/.claude-c2 claude'``)
for as long as parallel installs have existed; this module is the CLI owning
the same mechanism, so that ``asq`` can add, list, launch and remove accounts
without anyone writing an alias.

Layout (:func:`accounts_root` / :func:`tmp_root`, each under the accounts' ``dir_name``)::

    ~/.rlx/accounts/claude/<n>/                    CLAUDE_CONFIG_DIR of slot n (n ≥ 2)
    ~/.rlx/accounts/claude/<n>/.aisquare-account.json   the marker: slot, created_at
    ~/.rlx/accounts/claude/<n>.removed-<stamp>/    a removed slot, kept but never listed
    ~/.rlx/cache/claude-accounts/<n>/              CLAUDE_CODE_TMPDIR of slot n

**Slot 1 is never a directory of ours.** It is whatever a plain ``claude`` in
this shell is — ``CLAUDE_CONFIG_DIR`` when the environment sets it,
``~/.claude`` otherwise — and launching it changes nothing about the
environment. Pointing ``CLAUDE_CONFIG_DIR`` at ``~/.claude`` would NOT be a
no-op: Claude Code keeps the default install's ``.claude.json`` at
``~/.claude.json``, beside the directory, and moves it inside only when the
variable is set — so a "default" launched that way re-onboards into an empty
config and diverges from the one the user has.

**Under one of our slots, slot 1 is still the launching shell's.** An agent
launched on slot 2 runs with both variables naming slot 2, and so does every
hook it fires, the hand-over worker it detaches and any ``fleet spawn`` it
runs. There the variables are the slot's, not the plain claude's: a launch
onto a managed slot keeps the launching shell's own two beside them
(:data:`PLAIN_VARS`), and :func:`plain_environment` reads slot 1 from those.

**Both variables, always.** ``CLAUDE_CODE_TMPDIR`` goes with ``CLAUDE_CONFIG_DIR``
because the config dir alone leaves the account on the shared scratch
directory, where two parallel sessions collide (README, "Several accounts, one
team").

**The directories are the record; there is no registry file.** A slot is a
directory named by its number that carries our marker; the account's identity
is read from the files Claude Code itself writes there. A registry would be a
second copy of facts the filesystem already holds, and the two would drift the
first time someone moved a directory by hand.

**Read-only towards Claude Code's own files.** ``.claude.json`` (email,
organisation, ids) and ``.credentials.json`` (the OAuth tokens; on macOS the
login Keychain item Claude Code keeps them in, :func:`read_keychain`) are read to
describe an account; nothing here writes either. Claude Code refreshes its own
tokens — a token found expired is reported as such, never refreshed, because a
second writer racing the agent for that file is how a login gets corrupted. The
one write into an existing ``.claude.json`` is ``core.claude_sharing``'s: a folder's trust,
copied from another account under Claude Code's own lock, and nothing else. A Kimi-backed
slot's (``services.kimi_slots``) is the one ``.claude.json`` rlx creates: in the new slot,
before Claude Code ever ran there, saying onboarding is done; its key is a file of the slot's
own (``agent_adapters.claude_provider``), never a login of Claude Code's.

**Codex logins are slots too.** Every agent whose adapter has an accounts
slot (``core.agent_adapters.types.AgentAccounts``) keeps its managed homes the
same way, under its own directory (``~/.rlx/accounts/codex/<n>``, whose
marker also names ``"agent": "codex"``), and the per-agent facts — the
variables, the plain home, the identity, the usage — are the adapter's. ONE
LADDER numbers the managed slots of every agent: a new slot takes the lowest
number no agent's directory uses, so a number names one account whatever the
agent, and ``--account 4`` can never mean two logins. Each agent's plain home
has a reserved number of its own: slot 1 is the plain ``claude``, slot 0 the
plain ``codex`` (listed once its home exists — Codex makes it on first run).
Claude Code's numbers, directories and variables are exactly what they were.

This is not the "accounts" cut that ``core.config.RoleLaunchProfile`` records
deleting. That one expanded a bare name into the OPERATOR's directory layout —
a convention the tool had no business knowing. These directories are the
tool's own, created here and nowhere else; a role bound with ``team bind
--env`` to some other layout keeps working untouched.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aisquare.core import claude_sharing, home_mark, paths, tls
from aisquare.core.harness import MODEL_FAMILIES, model_family
from aisquare.core.names import name_flaw, name_key
from aisquare.core.parsed_files import forget_under, json_object, parsed_or
from aisquare.core.version import __version__
from aisquare.models import (
    ClaudeAccount,
    ClaudeIdentity,
    ClaudeUsage,
    SignIn,
    UsageCause,
    session_and_week,
)

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.claude_provider import SlotProvider
    from aisquare.core.agent_adapters.types import (
        AgentAccounts,
        AgentStart,
        ProjectAnswers,
        SharedMemory,
        SharePart,
        SlotProfile,
        UsageFetch,
    )

AGENT = "claude-code"
"""The adapter id of Claude Code, whose slots this module has always kept."""

DEFAULT_SLOT = 1
"""The slot that is the machine's plain ``claude`` — never a directory of ours."""

FIRST_MANAGED_SLOT = 2

MARKER = ".aisquare-account.json"
"""Written into every directory this module creates; a numbered directory without it is a stray."""

PLAIN_MARKER = ".plain-home"
"""In an agent's slots folder (:func:`accounts_root`), for an agent whose plain home is not
listed until aisquare takes it on (:func:`plain_home_counts`): written when aisquare signs
that home in itself (Welcome's *Sign in*), so the sign-in it starts has a slot to land in, and
when its person arranges it. It holds their *Enable* too, for an agent whose accounts wait for one
(``claude_kimi.set_auto``): rlx writes no such word into a home it did not make."""

CONFIG_DIR_VAR = "CLAUDE_CONFIG_DIR"
TMPDIR_VAR = "CLAUDE_CODE_TMPDIR"
HOME_DIR = ".claude"
"""The config dir a plain ``claude`` uses under the user's home, ``CLAUDE_CONFIG_DIR`` unset."""
CLAUDE_JSON = ".claude.json"
"""Its account file: the login it records, its folder trust (``core.claude_sharing``)."""
CREDENTIALS = ".credentials.json"
"""Where it keeps the login's tokens off macOS's Keychain."""

INSTALL_COMMAND = "curl -fsSL https://claude.ai/install.sh | bash"
"""The native installer — the layout ``services.diagnostics.claude_code_version`` reads first."""
INSTALL_ALTERNATIVE = "npm install -g @anthropic-ai/claude-code"

_SLOT_DIR = re.compile(r"^\d+$")
_REMOVED_STAMP = "%Y%m%dT%H%M%SZ"


def _home() -> Path:
    """The user's home directory (indirection so tests can redirect it)."""
    return Path.home()


def _now() -> datetime:
    return datetime.now(tz=UTC)


# --- which agents keep slots ----------------------------------------------------------


def kind(agent: str) -> AgentAccounts:
    """The adapter's accounts slot for ``agent``; ``ValueError`` when it has none.

    Imported lazily: the adapters import this module for Claude Code's own.
    """
    from aisquare.core.agent_adapters import get_adapter

    accounts = get_adapter(agent).accounts
    if accounts is None:
        raise ValueError(f"{get_adapter(agent).label} has no account slots")
    return accounts


def account_agents() -> tuple[str, ...]:
    """Every agent with account slots, in registration order (Claude Code first)."""
    from aisquare.core.agent_adapters import adapters

    return tuple(adapter.id for adapter in adapters() if adapter.accounts is not None)


def has_a_switch(agent: str) -> bool:
    """Whether ``agent`` ships behind a switch its owner turns on (``AgentCapabilities.
    experimental``: opencode's), rather than being there on every machine, as Claude Code, Codex
    and Kimi Code are."""
    from aisquare.core.agent_adapters import get_adapter

    return get_adapter(agent).capabilities.experimental is not None


def offered_agents() -> tuple[str, ...]:
    """:func:`account_agents` as rlx offers them to a person: each, installed or not, but one
    with a switch of its own (:func:`has_a_switch`) only where it is installed or has a slot
    here (decision 103). ``aisquare accounts`` lists the installs of these and names their
    ``--agent``, and the SSH refusal names these, so a machine with no such agent reads as it
    did before it had accounts."""
    from aisquare.core.agent_adapters import get_adapter

    return tuple(
        agent
        for agent in account_agents()
        if not has_a_switch(agent)
        or has_accounts(agent)
        or shutil.which(get_adapter(agent).binary) is not None
    )


def agents_to_add() -> tuple[str, ...]:
    """The agents *Add account* lists: :func:`offered_agents`, and each whose box in Settings'
    *Experimental* (``AgentSwitch.about``) is on, installed or not: a person who ticked it finds
    it there, with where to get it. Off, it is none of :func:`account_agents`."""
    from aisquare.core.agent_adapters import get_adapter

    def ticked(agent: str) -> bool:
        switch = get_adapter(agent).capabilities.experimental
        return switch is not None and bool(switch.about)

    offered = offered_agents()
    return tuple(agent for agent in account_agents() if agent in offered or ticked(agent))


def has_accounts(agent: str) -> bool:
    """Whether ``agent`` has an account here: a slot rlx made, or its plain home once rlx took
    it on (:func:`plain_home_counts`)."""
    return bool(managed_accounts(agent)) or plain_home_counts(
        default_account(agent=agent), managed=False
    )


def account_agents_named(word: str = "or") -> str:
    """Every agent with account slots by its name, the last after ``word``: ``Claude Code,
    Codex or Kimi Code``. What a help that says whose accounts an option takes names."""
    labels = [agent_label(agent) for agent in account_agents()]
    return f"{', '.join(labels[:-1])} {word} {labels[-1]}" if len(labels) > 1 else labels[0]


def account_homes_named() -> str:
    """The variable each agent with account slots reads its home from: ``CLAUDE_CONFIG_DIR,
    CODEX_HOME``."""
    return ", ".join(kind(agent).home_env for agent in account_agents())


def agent_label(agent: str) -> str:
    """``Claude Code`` / ``Codex`` — the adapter's own name; the id for an unknown one."""
    from aisquare.core.agent_adapters import get_adapter

    try:
        return get_adapter(agent).label
    except ValueError:
        return agent


def with_article(name: str) -> str:
    """``a Codex`` / ``an opencode``: ``name``, an agent's or a provider's, as one of its."""
    return f"an {name}" if name[:1].lower() in "aeiou" else f"a {name}"


def agent_noun(agent: str | None) -> str:
    """``Claude`` / ``Codex``: what prose calls ``agent``'s accounts and sessions, its accounts'
    ``noun``, else the adapter's label (an agent with no account slots). A row that names no
    agent ran the default one; an id this build does not know is named as it is."""
    from aisquare.core.agent_adapters import default_adapter, get_adapter

    try:
        adapter = get_adapter(agent) if agent else default_adapter()
    except ValueError:
        return str(agent)
    return adapter.accounts.noun if adapter.accounts is not None else adapter.label


# --- where things are -------------------------------------------------------------


def accounts_root(agent: str = AGENT) -> Path:
    """Where ``agent``'s slots are: its accounts' ``dir_name`` under the aisquare home
    (``claude-accounts``, ``codex-accounts``)."""
    return paths.agent_accounts_dir(kind(agent).dir_name)


def tmp_root(agent: str = AGENT) -> Path:
    """Where the scratch dirs of ``agent``'s slots are, one per slot, for its accounts'
    ``extra_env`` (Claude Code's ``CLAUDE_CODE_TMPDIR``): disposable, under the cache."""
    return paths.cache_dir() / kind(agent).dir_name


SCRATCH = "s"
"""The folder in a slot's ``claude-<uid>`` that holds sessions' own scratch folders, each named
by a number (:func:`scratch_number`), as Claude Code has named them since December 2026. Before,
each was ``<project>/<session id>``; a session's other temp files still are."""


def scratch_number(session_id: str) -> str:
    """The name Claude Code gives the scratch folder of ``session_id``: twelve digits, the
    first 16 hex digits of the id's SHA-256 as a number, modulo 10^12. Seen, not documented: it
    held for 847 of 849 folders whose session's transcript named one, and the other two belong
    to sessions rlx has no row for. So a number that follows from no session is no one's
    (DK1), and a Claude Code that names them otherwise is only not recognised."""
    digest = hashlib.sha256(session_id.encode()).hexdigest()
    return f"{int(digest[:16], 16) % 10**12:012d}"


def default_config_dir(env: Mapping[str, str] | None = None) -> Path:
    """What a plain ``claude`` from this environment uses: the variable, else ``~/.claude``.

    The variable as :func:`plain_environment` reads it (from ``env``, this process's
    when ``None``), so a process running under one of our slots answers the launching
    shell's directory, not the slot's.
    """
    value = plain_environment(env).get(CONFIG_DIR_VAR, "").strip()
    if value:
        return paths.expand_user(Path(value))  # a `~olduser/…` reads as written (sweep of #257)
    return home_config_dir()


def home_config_dir() -> Path:
    """``~/.claude``: the directory a plain ``claude`` uses with ``CLAUDE_CONFIG_DIR`` unset."""
    return _home() / HOME_DIR


def default_account(env: Mapping[str, str] | None = None, *, agent: str = AGENT) -> ClaudeAccount:
    """``agent``'s plain slot: whatever its binary uses in the shell (:func:`plain_home`)."""
    accounts = kind(agent)
    return ClaudeAccount(
        slot=accounts.plain_slot, config_dir=plain_home(agent, env), managed=False, agent=agent
    )


def plain_home(agent: str, env: Mapping[str, str] | None = None) -> Path:
    """The home a plain run of ``agent``'s binary from this environment uses.

    Read as :func:`default_config_dir` reads Claude Code's: from the shell's OWN
    variables (:func:`plain_environment`), so a process under one of our slots
    answers the launching shell's home, not the slot's.
    """
    return kind(agent).plain_home(_home(), plain_environment(env, agent=agent))


def own_homes(agents: Iterable[str]) -> list[ClaudeAccount]:
    """The homes of the person's own that rlx starts none of ``agents`` on and that they use
    (``AgentAccounts.plain_in_use``): their own opencode."""
    return [
        default_account(agent=agent)
        for agent in agents
        if not kind(agent).plain_runs
        and kind(agent).plain_in_use(_home(), plain_environment(agent=agent))
    ]


def launched_home(agent: str, env: Mapping[str, str]) -> Path:
    """The home ``agent``'s binary started with ``env`` itself reads: its variable there
    (``CODEX_HOME``), else its default under the user's home. Not :func:`plain_home`, which
    reads the shell's own variables back from under a slot."""
    accounts = kind(agent)
    return accounts.plain_home(_home(), {accounts.home_env: env.get(accounts.home_env, "")})


def account_in_home(
    agent: str, env: Mapping[str, str], accounts: Sequence[ClaudeAccount]
) -> ClaudeAccount | None:
    """The one of ``accounts`` whose home ``agent``'s binary started with ``env`` reads
    (:func:`launched_home`): ``AgentAccounts.launched_account`` for an agent whose home is
    all its login and trust are kept in (Codex's)."""
    home = launched_home(agent, env)
    return next((one for one in accounts if _same_file(one.config_dir, home)), None)


def _same_file(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _managed(slot: int, agent: str = AGENT) -> ClaudeAccount:
    """Slot ``slot`` of ``agent``'s, with a scratch dir where its accounts keep variables of
    their own beside the home (``extra_env``; Codex keeps its temporary files in its home)."""
    return ClaudeAccount(
        slot=slot,
        config_dir=accounts_root(agent) / str(slot),
        tmp_dir=tmp_root(agent) / str(slot) if kind(agent).extra_env else None,
        managed=True,
        agent=agent,
    )


def managed_accounts(agent: str = AGENT) -> list[ClaudeAccount]:
    """Every slot the CLI made for ``agent``, lowest first. Removed slots (renamed) are not slots.

    Asked with ``os.path.isdir`` and ``os.path.isfile``, which never raise: ``Path``'s
    raised PermissionError on 3.11 to 3.13 for a slot linked into a folder this user
    cannot enter, or one it may list but not enter, and every reader of the slots ended
    in a traceback (uninstall's plan among them). Such a slot is not one of these.
    """
    root = accounts_root(agent)
    if not os.path.isdir(root):
        return []
    found: list[ClaudeAccount] = []
    for child in root.iterdir():
        if not _SLOT_DIR.match(child.name) or not os.path.isdir(child):
            continue
        slot = int(child.name)
        if slot < FIRST_MANAGED_SLOT or not os.path.isfile(child / MARKER):
            continue
        found.append(_managed(slot, agent))
    return sorted(found, key=lambda account: account.slot)


def all_managed_accounts() -> list[ClaudeAccount]:
    """Every agent's managed slots, Claude Code's first, each agent's lowest first."""
    return [account for agent in account_agents() for account in managed_accounts(agent)]


def list_accounts() -> list[ClaudeAccount]:
    """Each agent's plain slot, then every managed slot of its in order, Claude Code's first.

    Claude Code's plain slot is listed always, as it always was (``AgentAccounts.
    legacy_slots``). Another agent's plain home only once aisquare has taken it on
    (:func:`plain_home_counts`).
    """
    found: list[ClaudeAccount] = []
    for agent in account_agents():
        managed = managed_accounts(agent)
        plain = default_account(agent=agent)
        if plain_home_counts(plain, managed=bool(managed)):
            found.append(plain)
        found.extend(managed)
    return found


def plain_home_counts(plain: ClaudeAccount, *, managed: bool | None = None) -> bool:
    """Whether ``plain``, an agent's plain home, is one of the accounts: listed, in the one
    order, picked by a launch nothing pins, crossed to by a hand-over, and read by the
    headroom pick, Welcome, the doctor and the Spawn dialog.

    Always for an agent whose slots predate the others (``AgentAccounts.legacy_slots``:
    Claude Code's ``~/.claude``, as 0.9.2 listed it). Never for one rlx starts no agent on
    (``AgentAccounts.plain_runs``). Another agent's only once its home
    exists and aisquare has taken it on: an account of that agent was added (``accounts add
    --agent``: ``managed`` says whether it has a slot, read when ``None``), aisquare's hooks
    are in the home (``agents connect``, and install.sh ``--agent``, which connects it:
    :func:`hooks_in`), or aisquare signed it in itself (Welcome's *Sign in*:
    :data:`PLAIN_MARKER`). A Codex that is merely installed and logged in on a Claude Code
    user's machine is none of these: counted, it took that user's unpinned launches and
    crossed a one-account limit to it, the brief going to another provider, where 0.9.2
    waited for the reset (review r40 of #113, finding 1). And a launch would have refused
    that home anyway, as one of the user's that aisquare does not connect at a launch.
    """
    agent = plain.agent
    if kind(agent).legacy_slots:
        return True
    if not kind(agent).plain_runs:
        return False
    if not os.path.isdir(plain.config_dir):
        return False
    if managed if managed is not None else managed_accounts(agent):
        return True
    return os.path.isfile(accounts_root(agent) / PLAIN_MARKER) or hooks_in(plain)


def take_on_plain_home(agent: str) -> None:
    """Record that aisquare took ``agent``'s plain home on as an account (:data:`PLAIN_MARKER`),
    for a sign-in aisquare starts there itself; nothing for an agent that always lists it."""
    if kind(agent).legacy_slots:
        return
    root = accounts_root(agent)
    paths.ensure_home()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    marker = root / PLAIN_MARKER
    if not marker.is_file():
        marker.write_text(
            json.dumps({"taken_on_at": _now().isoformat(), "by": f"aisquare-cli {__version__}"})
            + "\n",
            encoding="utf-8",
        )


def takes_hooks(agent: str) -> bool:
    """Whether aisquare installs hooks in the homes of ``agent``: not opencode's, whose every
    launch brings rlx's plugin with it."""
    from aisquare.core import agents as agent_core

    spec = agent_core.spec(agent)
    return spec is not None and spec.connectable


def ready_home(account: ClaudeAccount) -> None:
    """Bring what rlx keeps in the home of ``account`` up to its sign-ins, before a person opens
    it by hand: a launch does so itself. Only for an agent rlx installs nothing in
    (:func:`takes_hooks`): opencode's settings name what the account may use. ``ValueError`` or
    ``OSError`` for a home whose files cannot be read or written."""
    if account.managed and not takes_hooks(account.agent):
        kind(account.agent).prepare_slot(account.config_dir, None)


def hooks_in(account: ClaudeAccount) -> bool:
    """Whether aisquare runs in ``account``'s home: the one shared answer, which never raises.
    Always for an agent with none to install there (:func:`takes_hooks`).

    The one "connected?" answer (``core.agents.connected``, the plugin route included). An
    agent that runs a hook only once it is trusted (``capabilities.requires_hook_trust``) is
    read by its hooks file alone, every hook in it (``core.agents.hooks_installed``: Codex's
    ``hooks.json``, which Codex then asks the operator to trust once): its plugin's hooks
    are trusted apart from them. A settings file that cannot be read is "not installed".
    """
    from aisquare.core import agents as agent_core
    from aisquare.core.agent_adapters import get_adapter

    home = agent_config_dir(account)
    try:
        if not takes_hooks(account.agent):
            return True
        if get_adapter(account.agent).capabilities.requires_hook_trust:
            return agent_core.hooks_installed(account.agent, home)
        return agent_core.connected(account.agent, home)
    except Exception:
        return False


def find_account(slot: int, agent: str | None = None) -> ClaudeAccount | None:
    """The account in ``slot``. A slot that names an agent's plain home (``AgentAccounts.
    plain_slot``) finds it once the home exists, listed or not (:func:`plain_home_counts`):
    an operator who names it (``--account 0``) asked for that home, and a launch there says
    what it lacks (``agents connect``) rather than that there is no such account.

    Given ``agent``, only that agent's account in ``slot``: a Claude Code account and a Codex
    account can share a number (a 0.9.2 rollback's), and the other agent's is never it."""
    found = next(
        (
            account
            for account in list_accounts()
            if account.slot == slot and (agent is None or account.agent == agent)
        ),
        None,
    )
    if found is not None:
        return found
    for each in account_agents():
        if agent is not None and each != agent:
            continue
        if kind(each).plain_slot == slot:
            plain = default_account(agent=each)
            return plain if os.path.isdir(plain.config_dir) else None
    return None


def managed_slot(config_dir: Path | str, agent: str | None = AGENT) -> int | None:
    """The slot number when ``config_dir`` is one of ``agent``'s (any agent's for ``None``):
    a slot's directory, or the config dir its agent reads there (:func:`agent_config_dir`)."""
    path = Path(config_dir)
    for each in account_agents() if agent is None else (agent,):
        try:
            root = accounts_root(each).resolve()
            relative = path.resolve().relative_to(root)
        except (ValueError, OSError, RuntimeError):  # RuntimeError: a symlink loop, on 3.11/3.12
            continue
        parts = relative.parts
        if not parts or not _SLOT_DIR.match(parts[0]):
            continue
        if len(parts) > 1 and kind(each).config_dir(root / parts[0]) != root.joinpath(*parts):
            continue
        slot = int(parts[0])
        if slot >= FIRST_MANAGED_SLOT:
            return slot
    return None


def transcript_home(transcript: Path) -> tuple[str, Path] | None:
    """The agent, and the config dir, whose transcript roots (``AgentAccounts.
    transcript_roots``) hold ``transcript`` as its path spells it: the nearest of its folders
    one of an agent's roots is under (Claude Code's ``<dir>/projects/…``, Codex's
    ``<home>/sessions/…``), agents in registration order; ``None`` under none. Nothing is
    resolved and no file is read, so a path through a ``projects`` link into another home
    names the folder it went through, as main's ``account_slot`` read ``parents[2]``."""
    agents = account_agents()
    for folder in transcript.parents:
        for agent in agents:
            roots = kind(agent).transcript_roots(folder)
            if any(transcript != root and transcript.is_relative_to(root) for root in roots):
                return agent, folder
    return None


def agent_config_dir(account: ClaudeAccount) -> Path:
    """The config dir ``account``'s agent reads in its home (``AgentAccounts.config_dir``):
    where its hooks, settings and login are. ``account.config_dir`` is the home the launch
    variable names, which is the config dir itself for Claude Code and Codex."""
    return kind(account.agent).config_dir(account.config_dir)


def label(account: ClaudeAccount) -> str:
    """What the board, the UI and a launch line call the slot.

    The alias when the operator gave it one; else ``plain claude`` for slot 1
    and ``account N`` for a managed slot. Slot 1 was called ``default`` until
    #145 gave "default" a meaning of its own — the account a launch picks when
    nothing more specific says — and a slot that is NOT the default could not
    keep wearing the word. "Plain claude" is what it is: whatever ``claude``
    already is in the shell ``asq`` was started from.
    """
    if account.alias:
        return account.alias
    plain = kind(account.agent)
    return plain.plain_label if account.slot == plain.plain_slot else f"account {account.slot}"


def default_label(slot: int) -> str:
    """What slot ``slot`` is called while it has no alias (:func:`label`)."""
    return "plain claude" if slot == DEFAULT_SLOT else f"account {slot}"


def slot_name(slot: int) -> str:
    """The built-in name of a slot known only by its number: what :func:`label` says unaliased.

    ``plain claude`` for 1, an agent's plain name for its reserved number
    (``plain codex`` for 0), ``account N`` otherwise — for the surfaces that hold
    a number and no account (``fleet ls``, the board's account chip). Every agent this build
    has names its own, one whose experimental switch is off too (``agent_adapters.registered``):
    a slot is what it is, and an agent still running after its switch was turned off read
    "account -3" (NIT-3 of the test of #993).
    """
    if slot == DEFAULT_SLOT:
        return default_label(slot)
    from aisquare.core.agent_adapters import registered

    for adapter in registered():
        accounts = adapter.accounts
        if accounts is not None and slot == accounts.plain_slot:
            return accounts.plain_label
    return default_label(slot)


def slot_number(text: str) -> int | None:
    """The slot ``text`` names by its number, ``None`` when it names none that way: digits, or a
    minus and digits. Claude Code's plain slot is 1, Codex's 0 and the managed ladder runs from
    :data:`FIRST_MANAGED_SLOT` up, so an agent registered after them has a negative plain slot
    (``AgentAccounts.plain_slot``): ``--account -2`` names it, as ``--account 3`` slot 3."""
    stripped = text.strip()
    return int(stripped) if stripped.removeprefix("-").isdecimal() else None


def qualified_slot(text: str) -> tuple[str, int] | None:
    """The agent and slot ``text`` names as ``<agent>:<slot>`` (``codex:5``, ``claude-code:5``),
    ``None`` when it names none that way. Where two agents' accounts hold one number (0.9.2,
    after a rollback, numbers its own by Claude Code's alone), it names exactly one; it is
    taken wherever a slot is (#100's reopen, D)."""
    agent, sep, number = text.strip().partition(":")
    if not sep:
        return None
    slot = slot_number(number)
    named = agent.strip().lower()  # `CODEX:5` as `codex:5` (#100's reopen 2)
    if slot is None or named not in account_agents():
        return None
    return named, slot


def qualified_ref(account: ClaudeAccount) -> str:
    """``<agent>:<slot>``: the reference that names ``account`` alone (:func:`qualified_slot`)."""
    return f"{account.agent}:{account.slot}"


def ref_among(account: ClaudeAccount, accounts: Iterable[ClaudeAccount]) -> str:
    """How a command names ``account`` among ``accounts``: its number, or ``codex:5`` where
    another agent's account holds that number too, where a bare number is refused (#100's
    reopen)."""
    shared = any(o.slot == account.slot and o.agent != account.agent for o in accounts)
    return qualified_ref(account) if shared else str(account.slot)


def _labelled_slot(name: str) -> int | None:
    """The slot whose :func:`default_label` ``name`` reads as, whatever its case, spacing and
    variation selectors (:func:`core.names.name_key`): ``account 3`` U+FE00 prints as slot 3's.

    Only a label a slot prints: ``account 1`` is no slot's (slot 1 is ``plain claude``), nor
    is ``account 03`` (slot 3 is ``account 3``). Each was refused as that slot's name, which
    it is not (review of #259, round 21)."""
    words = name_key(name).split()
    if words == ["plain", "claude"]:
        return DEFAULT_SLOT
    if len(words) == 2 and words[0] == "account" and words[1].isdecimal():
        slot = int(words[1])
        if slot >= FIRST_MANAGED_SLOT and words == name_key(default_label(slot)).split():
            return slot
    return None


ALIAS_MAX = 64
"""The longest alias, in characters, after trimming."""
ALIAS_HINT = "any name up to 64 characters, not only digits, no @"
"""``normalise_alias``'s rules in words: ``accounts alias --help`` and asq's name field."""


def normalise_alias(raw: str, *, slot: int | None = None) -> str:
    """``slot``'s alias as stored — trimmed, its case kept — or ``ValueError`` saying why not.

    Free text, because a name is the operator's to choose ("anything I want"):
    ``Work laptop`` is as good as ``work``. Two rules keep it from shadowing the
    other spellings ``--account`` takes, since a reference that could be read
    two ways is a launch that could land on two accounts: it is never all
    digits (a slot number) and has no ``@`` (an email). Nor is it ANOTHER slot's
    :func:`default_label` — ``account 3`` on slot 2, ``Plain Claude`` on any slot
    but 1 — which the board, a headroom note and ``fleet switch`` print for that
    slot, so two accounts would go by one name and a manager's ``--to "account
    3"`` would land on slot 2. Whether that slot exists yet or not: a removed
    slot's number is the next one ``accounts add`` gives out. Without ``slot``,
    no slot's label is taken. Nothing :func:`core.names.name_flaw` refuses in a
    project's nickname too — a control character, a lone surrogate, a character
    that prints nothing or turns the text round (a zero-width space, a
    right-to-left override) — so it stays one line on every surface that prints
    it and never prints the same as another; any emoji is a name. The case is
    kept as typed and compared without it (``services.claude_accounts``
    refuses ``WORK`` beside ``work``, and resolves either spelling).
    """
    alias = raw.strip()
    if not alias:
        raise ValueError("an alias cannot be empty")
    if len(alias) > ALIAS_MAX:
        raise ValueError(f"{raw!r} is {len(alias)} characters — an alias is at most {ALIAS_MAX}")
    if name_key(alias).isdigit() or slot_number(name_key(alias)) is not None:
        raise ValueError(
            f"{raw!r} reads as a slot number — an alias cannot be only digits, signed or not"
        )
    if "@" in alias:
        raise ValueError(f"{raw!r} reads as an email — an alias cannot contain '@'")
    if qualified_slot(alias) is not None:
        raise ValueError(f"{raw!r} reads as an agent's slot — an alias cannot be <agent>:<slot>")
    flaw = name_flaw(alias)
    if flaw == "control":
        raise ValueError(f"{raw!r} has a control character — an alias is one line of text")
    if flaw == "undecodable":
        raise ValueError(
            f"{raw!r} has bytes the terminal's encoding could not decode — an alias is text"
        )
    if flaw == "invisible":
        raise ValueError(
            f"{raw!r} has an invisible formatting character — an alias prints as it is typed"
        )
    labelled = _labelled_slot(alias)
    if labelled is not None and labelled != slot:
        raise ValueError(
            f"{raw!r} is what slot {labelled} is called without an alias — "
            "an alias cannot be another account's name"
        )
    return alias


# --- creating and removing ----------------------------------------------------------


def next_free_slot() -> int:
    """The lowest number from :data:`FIRST_MANAGED_SLOT` up that no agent's slot uses.

    A removed slot's directory was renamed, so its number is free again; the
    next account added takes the lowest gap rather than growing forever. One
    ladder for every agent: a Codex slot never takes a number a Claude slot
    has, so ``--account 3`` names one login. A home started anew without the disk of the
    one before goes on above that one's numbers (``core.home_mark``).
    """
    taken = {account.slot for account in all_managed_accounts()}
    roots = [accounts_root(agent) for agent in account_agents()]
    slot = home_mark.first_account_number(FIRST_MANAGED_SLOT)
    while slot in taken or any((root / str(slot)).exists() for root in roots):
        slot += 1
    return slot


def highest_slot() -> int:
    """The highest number an agent's slot has, or a folder where slots are; 0 for none."""
    numbers = [account.slot for account in all_managed_accounts()]
    for agent in account_agents():
        with contextlib.suppress(OSError):
            numbers += [int(name) for name in os.listdir(accounts_root(agent)) if name.isdecimal()]
    return max(numbers, default=0)


def create_account(
    agent: str = AGENT, *, region: str | None = None, sign_in: str | None = None
) -> ClaudeAccount:
    """Make the next slot's directories (0700) and its marker; nothing is signed in yet. Its
    agent readies the home first (``AgentAccounts.prepare_slot``: Kimi Code's names the
    ``region``, one of its ``regions``, its sign-in goes to). ``sign_in`` names the way it is to
    be signed in (``AgentAccounts.sign_in_for``), kept in the marker (:func:`sign_in_of`)."""
    account = _managed(next_free_slot(), agent)
    paths.ensure_home()
    account.config_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    if account.tmp_dir is not None:
        account.tmp_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    kind(agent).prepare_slot(account.config_dir, region)
    marker: dict[str, Any] = {
        "slot": account.slot,
        "created_at": _now().isoformat(),
        "created_by": f"aisquare-cli {__version__}",
    }
    if not kind(agent).legacy_slots:
        marker["agent"] = agent  # Claude Code's slots' markers have always gone without
    if sign_in is not None:
        marker["sign_in"] = sign_in
    (account.config_dir / MARKER).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    reserve_number(account)
    home_mark.note_account_number(account.slot)
    forget_keychain_reads(account)  # a read kept for a slot on this number before it
    return account


def sign_in_of(account: ClaudeAccount) -> SignIn:
    """How ``account`` is signed in, or signed in again: the way its login was made, else the
    one it was added for, else its agent's one."""
    chosen: str | None = None
    with contextlib.suppress(OSError, ValueError, AttributeError):
        chosen = json.loads((account.config_dir / MARKER).read_text("utf-8")).get("sign_in")
    accounts = kind(account.agent)
    return accounts.sign_in_for(chosen, account) or SignIn(
        name="", label="", args=accounts.sign_in_args(), steps=accounts.sign_in_steps
    )


def _legacy_number_paths(account: ClaudeAccount) -> list[Path]:
    """Where a release that numbers by the legacy agent's slots alone (0.9.2:
    ``AgentAccounts.legacy_slots``) would look for ``account``'s number: ``<its root>/<n>``,
    for an account of another agent; none for the legacy agent's own."""
    if kind(account.agent).legacy_slots or not account.managed:
        return []
    return [
        accounts_root(agent) / str(account.slot)
        for agent in account_agents()
        if kind(agent).legacy_slots
    ]


def reserve_number(account: ClaudeAccount) -> list[str]:
    """Keep ``account``'s number from an account 0.9.2 adds after a rollback: its
    ``next_free_slot`` takes the lowest number with no ``claude-accounts/<n>``, whatever is
    in ``codex-accounts``, and the two accounts then shared it (seq 11271, #100). A small
    FILE there, which no release lists (both list folders alone) and 0.9.2 reads as taken.
    Best effort: an account is added all the same, and the order reads a shared number.
    What could not be written, said (``[]`` when nothing failed)."""
    failed: list[str] = []
    for path in _legacy_number_paths(account):
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not os.path.lexists(path):
                body = {"slot": account.slot, "agent": account.agent, "reserved": True}
                path.write_text(json.dumps(body) + "\n", encoding="utf-8")
        except OSError as exc:
            failed.append(f"{path} could not be written ({exc.strerror or exc})")
    return failed


def reserve_every_number() -> list[str]:
    """:func:`reserve_number` for every account aisquare added of an agent that does not
    number by Claude Code's slots, read from their folders: what an upgrade's last step and a
    move back to 0.9.2's first run, with no read of the order between them, so that a Codex
    account a build before the reserve made keeps its number too (#100's reopen 2, A2). A home
    with Claude Code's accounts alone is not touched. What could not be written, said."""
    try:
        accounts = all_managed_accounts()
    except OSError as exc:
        return [f"the accounts could not be listed ({exc.strerror or exc})"]
    return [failure for account in accounts for failure in reserve_number(account)]


def _release_number(account: ClaudeAccount) -> None:
    """Free the number :func:`reserve_number` kept, once its account is gone: the file
    alone, never a folder (an account 0.9.2 already added in it)."""
    for path in _legacy_number_paths(account):
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
        except OSError:
            continue


def remove_account(account: ClaudeAccount) -> Path:
    """Retire a managed slot: its directory is RENAMED beside itself, its scratch dir deleted.

    ``<n>.removed-<UTC stamp>`` keeps the login, the settings and the transcripts
    exactly as they were, so a removal is reversible by hand (move it back) and
    costs nothing if it was a mistake; ``aisquare accounts`` never lists it and
    the number is free for the next add. The scratch directory is cache and
    goes. Refuses the default slot, which was never ours to move.

    A Kimi Code-backed slot's key is deleted before this, by its one caller
    (``services.claude_accounts.remove``, ``claude_provider.forget_key``), so it never
    stays in the kept directory: retire a slot through that, never through this alone.
    """
    if not account.managed:
        raise ValueError("the default account is not a directory of ours to remove")
    forget_keychain_reads(account)  # the next slot on its number has the same item
    stamp = _now().strftime(_REMOVED_STAMP)
    target = account.config_dir.with_name(f"{account.slot}.removed-{stamp}")
    counter = 1
    while target.exists():
        counter += 1
        target = account.config_dir.with_name(f"{account.slot}.removed-{stamp}-{counter}")
    account.config_dir.rename(target)
    if account.tmp_dir is not None:
        shutil.rmtree(account.tmp_dir, ignore_errors=True)
    _release_number(account)
    return target


def discard_account(account: ClaudeAccount) -> None:
    """Delete a managed slot that never signed in — an abandoned add leaves no trace."""
    if not account.managed:
        raise ValueError("the default account is not a directory of ours to discard")
    forget_keychain_reads(account)  # the next slot on its number has the same item
    shutil.rmtree(account.config_dir, ignore_errors=True)
    if account.tmp_dir is not None:
        shutil.rmtree(account.tmp_dir, ignore_errors=True)
    _release_number(account)


# --- what Claude Code wrote there ---------------------------------------------------


def claude_json_path(
    account: ClaudeAccount,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Where this account's ``.claude.json`` is.

    Inside the directory whenever ``CLAUDE_CONFIG_DIR`` names it — every managed
    slot, and a default that the environment redirects — and at ``~/.claude.json``
    for the plain default, which is where Claude Code keeps it.
    """
    if (
        account.managed
        or CONFIG_DIR_VAR in plain_environment(env)
        or account.config_dir != home_config_dir()
    ):
        return account.config_dir / CLAUDE_JSON
    return _home() / CLAUDE_JSON


def credentials_path(account: ClaudeAccount) -> Path:
    return account.config_dir / CREDENTIALS


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        loaded: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def claude_json(account: ClaudeAccount) -> dict[str, Any] | None:
    """The account's ``.claude.json`` as a dict; ``None`` when it is missing or not an object."""
    return _read_json(claude_json_path(account))


def identity(
    account: ClaudeAccount,
    *,
    env: Mapping[str, str] | None = None,
) -> ClaudeIdentity | None:
    """The signed-in account, or ``None`` when the directory has no login recorded: its
    agent's accounts slot's answer (``AgentAccounts.identity``)."""
    return kind(account.agent).identity(account, env=env)


def read_identity(path: Path) -> ClaudeIdentity | None:
    """Read stable account identity without using or fingerprinting rotating tokens. The file
    is read only once its stat changes; until then the parse kept for it is reused
    (``core.parsed_files``), and each caller gets its own copy."""
    identity = parsed_or(path, _identity_in_file, None)
    return identity.model_copy() if identity is not None else None


def _identity_in_file(path: Path, text: str) -> ClaudeIdentity | None:
    return identity_in(json_object(path, text))


def forget_unlisted_identities(accounts: Iterable[ClaudeAccount]) -> None:
    """Drop the identities :func:`read_identity` keeps for files under :func:`accounts_root`
    that are in none of ``accounts``' directories: an overview's sweep of removed slots."""
    forget_under(accounts_root(), [account.config_dir for account in accounts])


def identity_in(data: Mapping[str, Any] | None) -> ClaudeIdentity | None:
    """The signed-in account a parsed ``.claude.json`` records, or ``None``: for a reader
    that has parsed the file for something else, which can be tens of MB."""
    if data is None:
        return None
    oauth = data.get("oauthAccount")
    if not isinstance(oauth, dict):
        return None
    email = oauth.get("emailAddress")
    if not isinstance(email, str) or not email:
        return None
    organization = oauth.get("organizationName")
    uuid = oauth.get("accountUuid")
    return ClaudeIdentity(
        email=email,
        organization=organization if isinstance(organization, str) and organization else None,
        account_uuid=uuid if isinstance(uuid, str) and uuid else None,
    )


@dataclass(frozen=True)
class ClaudeCredentials:
    """The OAuth material Claude Code stores — the token never leaves this process.

    Deliberately not a pydantic model and not in ``models``: those are dumped
    under ``--json`` and logged, and this carries a bearer token. ``repr`` shows
    everything but the token.
    """

    access_token: str
    expires_at: datetime | None
    subscription_type: str | None
    rate_limit_tier: str | None

    def __repr__(self) -> str:
        return (
            f"ClaudeCredentials(access_token=<redacted>, expires_at={self.expires_at!r}, "
            f"subscription_type={self.subscription_type!r}, "
            f"rate_limit_tier={self.rate_limit_tier!r})"
        )

    def expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (now or _now()) >= self.expires_at


def credentials(account: ClaudeAccount, *, fresh: bool = False) -> ClaudeCredentials | None:
    """The stored OAuth credentials, or ``None`` when none are stored or they cannot be read.

    :func:`stored_login`'s credentials, for a reader that needs no reason when there are
    none. ``fresh`` reads the Keychain again rather than take the read this process kept.
    """
    return stored_login(account, fresh=fresh).credentials


def credentials_in(data: Mapping[str, Any] | None) -> ClaudeCredentials | None:
    """The OAuth credentials a parsed credentials document holds (``.credentials.json``, or
    the Keychain item, which holds the same JSON), or ``None`` when it holds no usable token."""
    if data is None:
        return None
    oauth = data.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return None
    token = oauth.get("accessToken")
    if not isinstance(token, str) or not token:
        return None
    raw_expiry = oauth.get("expiresAt")
    expires_at: datetime | None = None
    if isinstance(raw_expiry, int | float) and raw_expiry > 0:
        # Milliseconds since the epoch, as Claude Code writes it. A number the
        # clock cannot represent (``1e300``) is a damaged file, and a damaged
        # credentials file is not one to lift a token out of.
        try:
            expires_at = datetime.fromtimestamp(raw_expiry / 1000, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    subscription = oauth.get("subscriptionType")
    tier = oauth.get("rateLimitTier")
    return ClaudeCredentials(
        access_token=token,
        expires_at=expires_at,
        subscription_type=subscription if isinstance(subscription, str) else None,
        rate_limit_tier=tier if isinstance(tier, str) else None,
    )


@dataclass(frozen=True)
class StoredLogin:
    """What the store Claude Code keeps an account's login in answered.

    ``credentials`` is ``None`` both when no login is stored and when the store would not
    say; ``unreadable`` tells the two apart, and says why in a line the Accounts page and
    ``accounts usage`` show as they stand: a locked or refusing Keychain is not a login to
    do again, so it is not a missing token. It never carries the token.
    """

    credentials: ClaudeCredentials | None
    unreadable: str | None = None
    problem: KeychainProblem | None = None
    """The kind of :attr:`unreadable`, when it is set."""


class LoginUnreadable(Exception):
    """The store an account's login is kept in would not say (a locked or refusing
    Keychain): raised by an accounts slot's ``login_fingerprint``
    (``agent_adapters.types.AgentAccounts``), with the reason, and the Keychain's kind of it
    (``problem``) when the store is a Keychain item (``keychain_item``): a ``locked`` one
    takes its login from the row a process that could read it said (``services.
    claude_accounts._logins``)."""

    def __init__(self, reason: str, *, problem: KeychainProblem | None = None) -> None:
        super().__init__(reason)
        self.problem = problem


def auto_selectable(account: ClaudeAccount) -> bool:
    """Whether an automatic pick (headroom, the order past rank 1, a hand-over, one crossing
    agents) may take ``account``: every slot that needs no opt-in (:func:`needs_opt_in`), and
    one that does once the owner opted it in (``accounts enable``:
    ``agent_adapters.claude_kimi.auto_selectable``). A flag, a role binding and a default take
    any slot."""
    from aisquare.core.agent_adapters import claude_kimi

    return claude_kimi.auto_selectable(account)


def enabled_before(account: ClaudeAccount) -> bool:
    """Whether ``account`` was enabled by a release whose agent for it still had a switch, and by
    no one since (``agent_adapters.claude_kimi.enabled_before``): :func:`auto_selectable` takes
    it only where that switch was left on."""
    from aisquare.core.agent_adapters import claude_kimi

    return claude_kimi.enabled_before(account)


def needs_opt_in(account: ClaudeAccount) -> bool:
    """Whether an automatic pick takes ``account`` only once the owner opted it in: a Claude
    Code slot on another provider's key (a Kimi-backed one, decision 9; an Amazon Ergo one) and
    every slot of an agent whose accounts slot says so (``AgentAccounts.opt_in``: Kimi Code
    CLI's, decision 100). An account of an agent with no slots (a later release's) needs none:
    no pick lists it."""
    from aisquare.core.agent_adapters import claude_provider

    try:
        held = kind(account.agent).opt_in
    except ValueError:
        held = False
    return held or claude_provider.is_provided(account)


def provider_fingerprint(account: ClaudeAccount) -> str | None:
    """The login fingerprint of a slot whose model provider is not Anthropic's: the digest of a
    Kimi-backed slot's key its accounts slot answers (``login_fingerprint``), which its usage
    readings are cached under as an Anthropic slot's are under its token's. ``None`` for
    every other slot, which :func:`login_digest` and its Keychain item answer as before."""
    provider = _provider(account)
    return _provider_key_digest(provider) if provider is not None else None


def login_digest(creds: ClaudeCredentials) -> str:
    """A digest of a Claude Code login (its token and expiry), never the token: the accounts
    slot's ``login_fingerprint``, and the usage cache's key."""
    stamp = creds.expires_at.isoformat() if creds.expires_at is not None else ""
    return hashlib.sha256(f"{creds.access_token}\0{stamp}".encode()).hexdigest()


def stored_login(
    account: ClaudeAccount, *, fresh: bool = False, again: str | None = None
) -> StoredLogin:
    """The ONE credential source: the account's login where Claude Code keeps it.

    On macOS that is the login Keychain, in the item :func:`keychain_service` names for
    the account (:func:`read_keychain`); a Keychain with no such item is not the end of
    it, since some setups write ``.credentials.json`` there too (Claude Code falls back
    to the file when it cannot write the Keychain), so the file is read then
    (:func:`plaintext_credentials_path`), as on Linux, where Claude Code writes it (0600)
    into the config dir and nothing else. ``fresh`` is :func:`credentials`'.

    The item's read is the one this process kept until something could have changed it
    (:func:`forget_keychain_reads`). A token it holds that has expired since is read once
    more: Claude Code renews it in the item, and the token renewed is the one to use.
    ``again`` is a login that could not be used otherwise, by its :func:`login_digest` (the
    endpoint refused it): read once more too. A read of a login that failed (none, expired,
    refused) is asked again once it is :data:`USAGE_MAX_AGE_SECONDS` old (:func:`_remembered`).

    Another agent's account keeps no Claude Code login: none is read for it, from the
    Keychain or a file (its adapter's accounts slot reads its own).
    """
    if not _claude_codes(account):
        return StoredLogin(None)
    if keychain_platform():
        service, user = keychain_service(account), keychain_account()
        read = read_keychain(service, user, fresh=fresh, again=again)
        if not fresh and read.credentials is not None and read.credentials.expired():
            read = read_keychain(service, user, again=login_digest(read.credentials))
        if read.found or read.unreadable is not None:
            return StoredLogin(read.credentials, read.unreadable, read.problem)
        return StoredLogin(credentials_in(_read_json(plaintext_credentials_path(account))))
    return StoredLogin(credentials_in(_read_json(credentials_path(account))))


def keychain_item(account: ClaudeAccount) -> str | None:
    """The login Keychain item ``account``'s login is kept in on macOS, as its agent's
    accounts slot names it (``AgentAccounts.keychain_item``), which keys the row a process
    that can read it says the login in (``services.claude_accounts._seen_key``): Claude
    Code's is :func:`keychain_service`'s. ``None`` for an agent whose login is no Keychain
    item (``keychain_login`` False: Codex's ``auth.json``), for one whose slot names none,
    and for an agent this install does not know: no Keychain is locked for its slot then,
    and no row says its login."""
    try:
        accounts = kind(account.agent)
    except ValueError:
        return None
    return accounts.keychain_item(account) if accounts.keychain_login else None


def has_stored_login(account: ClaudeAccount) -> bool:
    """Whether ``account``'s login is kept in a Keychain item this install can name
    (:func:`keychain_item`): its slot's Keychain rows are read and said."""
    return keychain_item(account) is not None


@dataclass(frozen=True)
class ItemLogin:
    """What a slot's Keychain item (:func:`keychain_item`) held, read here: its login's
    fingerprint (``token``, :func:`login_digest` for Claude Code's; ``None``: no login stored)
    and when it expires where that is known; or, with ``token`` ``None``, why the store would
    not say (``unreadable``) and its kind (``problem``). Never the token itself."""

    token: str | None = None
    expires_at: datetime | None = None
    unreadable: str | None = None
    problem: KeychainProblem | None = None


def item_login(account: ClaudeAccount, *, fresh: bool = False) -> ItemLogin:
    """The login ``account``'s Keychain item holds, read here (:class:`ItemLogin`).

    Claude Code's from :func:`stored_login` (its token's digest and expiry, through the
    Keychain memo unless ``fresh``), as the rows always read it; another agent's by the
    fingerprint its accounts slot answers (``AgentAccounts.login_fingerprint``), a
    ``LoginUnreadable`` it raises being the store that would not say. That fingerprint goes
    through the same memo, by the item its slot names (:func:`keychain_item`), for this
    store: asked once, and again only once something can have changed the item
    (:func:`forget_keychain_reads`), or ``fresh``, or once a read of no login is
    :data:`USAGE_MAX_AGE_SECONDS` old (:func:`_remembered`). Before, it was asked on every
    two-second tick of every slot, a Keychain read each (r37 finding 7 of #113). It carries
    no expiry: the slot says none, so the row a locked process serves by holds none either.
    Asked only of a slot that names an item."""
    if _claude_codes(account):
        login = stored_login(account, fresh=fresh)
        if login.unreadable is not None:
            return ItemLogin(unreadable=login.unreadable, problem=login.problem)
        creds = login.credentials
        if creds is None:
            return ItemLogin()
        return ItemLogin(token=login_digest(creds), expires_at=creds.expires_at)
    item = keychain_item(account)
    if item is None:
        return _fingerprinted(account)
    return _remembered(
        _ITEM_LOGINS,
        _ITEM_ASKING,
        (str(paths.db_path()), item, keychain_account()),
        lambda: _fingerprinted(account),
        fresh=fresh,
    )


def _fingerprinted(account: ClaudeAccount) -> ItemLogin:
    """:func:`item_login` of another agent's slot, asked of it now."""
    try:
        return ItemLogin(token=kind(account.agent).login_fingerprint(account))
    except LoginUnreadable as exc:
        return ItemLogin(unreadable=str(exc), problem=exc.problem)
    except ValueError:
        return ItemLogin()


def _claude_codes(account: ClaudeAccount) -> bool:
    """Whether ``account``'s agent keeps its slots as Claude Code does (its accounts slot is
    :class:`ClaudeCodeAccounts`); ``False`` for any other, one this install does not know
    included."""
    try:
        return isinstance(kind(account.agent), ClaudeCodeAccounts)
    except ValueError:
        return False


def plaintext_credentials_path(
    account: ClaudeAccount, environ: Mapping[str, str] | None = None
) -> Path:
    """Where a Claude Code on macOS writes the file it falls back to without a Keychain item.

    Its ``wx()``: the directory ``CLAUDE_SECURESTORAGE_CONFIG_DIR`` names when set (an empty
    one is ``~/.claude``), NFC, as the item is keyed on it (:func:`keychain_service`); else
    the account's config dir, :func:`credentials_path`. On Linux aisquare reads the config
    dir's file whatever that variable says, as it always has.
    """
    import unicodedata

    source = os.environ if environ is None else environ
    directory = _users_secure_storage(source)
    if directory is None and account.managed:
        directory = keychain_pin(account)
    if directory is None:
        return credentials_path(account)
    base = Path(unicodedata.normalize("NFC", directory)) if directory else home_config_dir()
    return base / CREDENTIALS


def keychain_platform() -> bool:
    """Whether this platform keeps Claude Code's credentials in the Keychain (macOS)."""
    return sys.platform == "darwin"


def over_ssh(environ: Mapping[str, str] | None = None) -> bool:
    """Whether this process runs in an SSH login (:data:`SSH_MARKERS`): a locked Keychain is
    then the rule, and the Mac's own asq is what reads it (``services.claude_accounts``)."""
    source = os.environ if environ is None else environ
    return any(source.get(marker) for marker in SSH_MARKERS)


# --- the macOS Keychain -------------------------------------------------------------------
#
# Claude Code on macOS keeps each config dir's login in one generic-password item of the
# login Keychain, as the same JSON `.credentials.json` holds elsewhere. Read from its
# bundle (2.1.300, chunks 0jv9mjsf and v2e77mt7; the same since 2.1.296):
#
#   service  "Claude Code" + OAUTH_FILE_SUFFIX ("" in a release build) + "-credentials"
#            + ("" when CLAUDE_SECURESTORAGE_CONFIG_DIR is set but empty, or is unset and
#               CLAUDE_CONFIG_DIR is unset or empty;
#               else "-" + sha256(dir.normalize("NFC")).hex[:8], where dir is
#               CLAUDE_SECURESTORAGE_CONFIG_DIR when set, else the RAW CLAUDE_CONFIG_DIR:
#               not resolved, no trailing slash stripped, no ~ expanded)
#   account  $USER, else the login name; "claude-code-user" when that is not
#            /^[a-zA-Z0-9._-]+$/
#
# and it writes the item through `security add-generic-password -U -a … -s … -X <hex>`,
# so `/usr/bin/security` is the item's own creator, and reading through it asks nothing.

KEYCHAIN_TOOL = "/usr/bin/security"
"""The program that reads the item: never a shell, always this path, never one on PATH."""
KEYCHAIN_TIMEOUT_SECONDS = 5.0
"""How long a read may take: a locked Keychain in a desktop session asks to be unlocked."""
SECURE_STORAGE_VAR = "CLAUDE_SECURESTORAGE_CONFIG_DIR"
"""Claude Code's override of the directory its secure storage is keyed on: it wins."""
KEYCHAIN_ACCOUNT_FALLBACK = "claude-code-user"
KEYCHAIN_LOCKED_REASON = "the login Keychain is locked"
KEYCHAIN_LOCKED = f"{KEYCHAIN_LOCKED_REASON} — unlock it (or log in to the Mac) and refresh"
KEYCHAIN_LOCKED_SSH_REASON = "the login Keychain is locked in this SSH session"
"""Said for a locked read in an SSH login (:func:`over_ssh`): the Mac's own login unlocks the
Keychain for its own session, not for one that came in over SSH, which is why it says locked."""
SSH_MARKERS = ("SSH_CONNECTION", "SSH_TTY")
"""Set in an SSH login's environment (``core.clipboard``'s attach markers)."""
KEYCHAIN_REFUSED_REASON = "macOS refused rlx access to the Claude Code item"
KEYCHAIN_REFUSED = f"{KEYCHAIN_REFUSED_REASON} — allow it in Keychain Access"
"""Said for errSecAuthFailed (51): the Deny button on the item's access prompt."""
KeychainProblem = Literal["locked", "refused", "timeout", "failed"]
"""The kind of a Keychain that would not say (:attr:`KeychainRead.problem`), beside its words:
a usage reading's cause is read from it, never from the words (``services.claude_accounts``).
``*_REASON`` is what is wrong alone, for a reading whose fix is said apart from it."""

_KEYCHAIN_SERVICE = "Claude Code"
_KEYCHAIN_OAUTH_SUFFIX = ""
"""``OAUTH_FILE_SUFFIX``: empty in a release build (``-local-oauth``, ``-custom-oauth`` else)."""
_KEYCHAIN_CREDENTIALS_SUFFIX = "-credentials"
_KEYCHAIN_ACCOUNT_NAME = re.compile(r"[a-zA-Z0-9._-]+")
# `security` exits with the low byte of the OSStatus it got.
_ITEM_NOT_FOUND = 44  # errSecItemNotFound (-25300)
_NO_KEYCHAIN = frozenset({37, 50})  # errSecNoDefaultKeychain, errSecNoSuchKeychain
_LOCKED = frozenset(
    {
        36,  # errSecInteractionNotAllowed (-25308): locked, and no dialog to unlock it with
        128,  # errSecUserCanceled (-128): the unlock dialog cancelled (/usr/bin/security made
        # the item, so reading it asks nothing else)
    }
)
_REFUSED = frozenset({51})  # errSecAuthFailed (-25293): Deny on the item's access prompt
_HEX = re.compile(r"(?:[0-9a-fA-F]{2})+")


def keychain_account(environ: Mapping[str, str] | None = None) -> str:
    """The item's account, as Claude Code names it: ``$USER``, else this user's login name."""
    source = os.environ if environ is None else environ
    name = source.get("USER") or _login_name()
    if name is None or not _KEYCHAIN_ACCOUNT_NAME.fullmatch(name):
        return KEYCHAIN_ACCOUNT_FALLBACK
    return name


def _login_name() -> str | None:
    """This user's login name as ``os.userInfo().username`` reads it (the effective user's
    passwd entry), or ``None`` without one. Never asked on Windows, which has no passwd."""
    if sys.platform == "win32":
        return None
    import pwd

    try:
        return pwd.getpwuid(os.geteuid()).pw_name
    except (KeyError, OSError):
        return None


def keychain_service(account: ClaudeAccount, environ: Mapping[str, str] | None = None) -> str:
    """The Keychain item a Claude Code launched on ``account`` keeps its login in.

    Hashed from the ``CLAUDE_CONFIG_DIR`` a launch on the account is given, byte for byte:
    a managed slot's is :func:`launch_env`'s; the plain claude's is this shell's own as
    :func:`plain_environment` reads it, unexpanded, which is none for ``~/.claude`` (the
    item without a suffix). ``CLAUDE_SECURESTORAGE_CONFIG_DIR``, which every launch from
    this environment inherits, wins over both, as it does in Claude Code.
    """
    source = os.environ if environ is None else environ
    directory = _users_secure_storage(source)
    if directory is None:
        if account.managed:
            launched = launch_env(account)
            directory = launched.get(SECURE_STORAGE_VAR, launched[CONFIG_DIR_VAR])
        else:
            directory = plain_environment(source).get(CONFIG_DIR_VAR, "")
    suffix = f"-{_js_sha256(directory)[:8]}" if directory else ""
    return f"{_KEYCHAIN_SERVICE}{_KEYCHAIN_OAUTH_SUFFIX}{_KEYCHAIN_CREDENTIALS_SUFFIX}{suffix}"


def _js_sha256(text: str) -> str:
    """``createHash("sha256").update(text.normalize("NFC")).digest("hex")`` for ``text`` read
    from the environment: Node decodes it as UTF-8, each byte it cannot as U+FFFD, where
    Python keeps that byte as a lone surrogate (which no macOS path can hold anyway)."""
    import hashlib
    import unicodedata

    try:
        text = text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except UnicodeEncodeError:
        text = text.encode("utf-8", "replace").decode("utf-8")
    return hashlib.sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class KeychainRead:
    """What one read of a Keychain item answered: never the item's text, which also holds
    the refresh token and every MCP server's, only the credentials lifted out of it."""

    found: bool
    """The item exists (it may still hold no usable login: a ``/logout`` keeps the item)."""
    credentials: ClaudeCredentials | None = None
    unreadable: str | None = None
    """Why the Keychain would not say: locked, refused, timed out (:func:`read_keychain`)."""
    problem: KeychainProblem | None = None
    """The kind of :attr:`unreadable`, when it is set."""


USAGE_MAX_AGE_SECONDS = 300.0
"""Five minutes: how old a recorded usage reading may be and still be served (the
service's cache, ``services.claude_accounts.USAGE_MAX_AGE_SECONDS``), and how long a kept
Keychain read of a login that failed stands (:func:`_remembered`). A sign-in done outside rlx
shows within it in a process no focus event reaches: the service, the tray, an asq nobody
looks at."""

_Kept = TypeVar("_Kept")
_Memo = dict[tuple[str, ...], tuple[_Kept, str | None, float]]
"""A Keychain memo: each item's last read, by its key, with the login it was asked again for
(``again``, or ``None``) and when it was kept (:func:`_monotonic`)."""


def _monotonic() -> float:
    return time.monotonic()


_KEYCHAIN_READS: _Memo[KeychainRead] = {}
"""The last read of each (service, account), kept until something can have changed the item
(:func:`forget_keychain_reads`), with the login it was asked again for, if it was
(``again``: :func:`_remembered`), and when it was kept: a login that failed lapses."""
_KEYCHAIN_READS_LOCK = threading.Lock()
_KEYCHAIN_GENERATION = [0]
"""Bumped by each :func:`forget_keychain_reads`: a read that began before one that covers its
item is not kept, or a refusal from before an unlock would stand after the refresh that asked
again."""
_FORGOTTEN_ALL = [0]
"""The :data:`_KEYCHAIN_GENERATION` of the last forget of every item."""
_FORGOTTEN: dict[tuple[str, ...], int] = {}
"""The :data:`_KEYCHAIN_GENERATION` of the last forget of each item alone, by its key."""
_FORGOTTEN_LOGINS = [0]
"""The :data:`_KEYCHAIN_GENERATION` of the last :func:`forget_keychain_logins` (the app's
focus-in): a login read that began before it is not kept; an answer the store would not give
still is."""
_KEYCHAIN_ASKING: dict[tuple[str, ...], threading.Lock] = {}
"""One lock per (service, account), held from the look at the memo to the keeping of the
answer (:func:`read_keychain`); made under ``_KEYCHAIN_READS_LOCK``."""
_ITEM_LOGINS: _Memo[ItemLogin] = {}
"""The last :func:`item_login` of another agent's Keychain item, by (store, item, account): its
slot's ``login_fingerprint``, kept as Claude Code's read is."""
_ITEM_ASKING: dict[tuple[str, ...], threading.Lock] = {}
""":data:`_KEYCHAIN_ASKING` for :data:`_ITEM_LOGINS`, apart from it: a slot that reads its
item through :func:`read_keychain` takes that item's lock inside this one."""

_Read = TypeVar("_Read", KeychainRead, ItemLogin)


def forget_keychain_reads(account: ClaudeAccount | None = None) -> None:
    """Drop the remembered Keychain reads, so the next reader asks the Keychain: every item's,
    or ``account``'s alone. A read stands until something can have changed its item, and
    these are those things (AC4):

    - the Accounts page opens: the person may have signed in or out elsewhere meanwhile,
      unlocked the Keychain, or allowed rlx in at the row's word;
    - the app gains focus, through :func:`forget_keychain_logins`, which keeps a locked or
      refused answer;
    - *↻ Refresh usage* (``cached_usage(force=True)``), and the home's move;
    - rlx adding or removing a slot (``account``'s alone): the next slot on its number has
      the same item. rlx's own sign-in reads its slot afresh (``fresh``) as its window waits.

    A process starts with nothing kept, and a token that cannot be used is read once more
    (``again``, :func:`stored_login`). The one timer is for a login that failed: a read of
    no login, an expired one, or one the endpoint refused that the item still held is asked
    again once it is :data:`USAGE_MAX_AGE_SECONDS` old (:func:`_remembered`), so the service
    and the tray, which get no focus event, see a sign-in done elsewhere. Another agent's
    item logins (:func:`item_login`) are dropped with them."""
    keys = None if account is None else _memo_keys(account)
    with _KEYCHAIN_READS_LOCK:
        _KEYCHAIN_GENERATION[0] += 1
        if keys is None:
            _KEYCHAIN_READS.clear()
            _ITEM_LOGINS.clear()
            _FORGOTTEN_ALL[0] = _KEYCHAIN_GENERATION[0]
            return
        for key in keys:
            _KEYCHAIN_READS.pop(key, None)
            _ITEM_LOGINS.pop(key, None)
            _FORGOTTEN[key] = _KEYCHAIN_GENERATION[0]


def forget_keychain_logins() -> None:
    """:func:`forget_keychain_reads` of every item for the app's focus-in, keeping each answer
    the store would not give (``unreadable``: locked, refused, timed out): the person may have
    signed in or out elsewhere meanwhile, so each login is read again, but asking a locked
    Keychain again puts its unlock dialog up again. That dialog takes the focus, and Cancel
    gives it back: dropped on focus-in, a locked answer was asked again at once, once per slot,
    a loop for anyone whose login Keychain stays locked (RR1, MAJOR 3). Such an answer is asked
    again on the person's own word: *↻ Refresh usage*, which its row says, the Accounts page
    opened, a sign-in. A read in flight across this is kept if the store would not give it,
    so the answer of the dialog the focus came back from stands too."""
    with _KEYCHAIN_READS_LOCK:
        _KEYCHAIN_GENERATION[0] += 1
        for key in [key for key, kept in _KEYCHAIN_READS.items() if kept[0].unreadable is None]:
            del _KEYCHAIN_READS[key]
        for key in [key for key, kept in _ITEM_LOGINS.items() if kept[0].unreadable is None]:
            del _ITEM_LOGINS[key]
        _FORGOTTEN_LOGINS[0] = _KEYCHAIN_GENERATION[0]


def _memo_keys(account: ClaudeAccount) -> list[tuple[str, ...]]:
    """The keys ``account``'s item is remembered by: Claude Code's (service, account), another
    agent's (store, item, account), as :func:`read_keychain` and :func:`item_login` keep it."""
    user = keychain_account()
    if _claude_codes(account):
        return [(keychain_service(account), user)]
    item = keychain_item(account)
    return [] if item is None else [(str(paths.db_path()), item, user)]


def _remembered(
    reads: _Memo[_Read],
    asking: dict[tuple[str, ...], threading.Lock],
    key: tuple[str, ...],
    ask: Callable[[], _Read],
    *,
    fresh: bool,
    again: str | None = None,
) -> _Read:
    """``ask()``'s answer for ``key``, through ``reads``: the last one until
    :func:`forget_keychain_reads` drops it, unless ``fresh``; else asked, under ``key``'s own
    lock in ``asking``, and kept unless a forget of its item came meanwhile.

    ``again`` is a login the last answer gave that could not be used (expired, refused), by
    its :func:`login_digest`: the item is asked once more, unless the last answer is already
    what asking again for that login answered. One re-read per login that failed, not a
    loop: a renewed login that fails in its turn is asked again once.

    A kept answer of a login that failed (:func:`_failed`: none, or the one asked again for,
    expired or refused, still held) lapses once it is :data:`USAGE_MAX_AGE_SECONDS` old: the
    next reader asks once, so a sign-in done outside rlx shows in a process no focus event
    reaches. Asked again, the same failed login is kept as it was asked again for, and lapses
    in its turn: one read per lapse, never one per tick. An answer the store would not give
    (locked, refused, timed out) stands until a forget, but the focus-in's, which keeps it
    (:func:`forget_keychain_logins`): asked again, a locked Keychain puts its unlock dialog
    up again."""
    with _KEYCHAIN_READS_LOCK:
        lock = asking.setdefault(key, threading.Lock())
    with lock:
        with _KEYCHAIN_READS_LOCK:
            remembered = None if fresh else reads.get(key)
            generation = _KEYCHAIN_GENERATION[0]
        lapsed = False
        if remembered is not None:
            read, asked_again_for, kept_at = remembered
            lapsed = (
                _failed(read, asked_again_for) and _monotonic() - kept_at >= USAGE_MAX_AGE_SECONDS
            )
            if not lapsed and (again is None or asked_again_for == again):
                return read
        read = ask()
        if remembered is None:
            asked_for = None
        elif again is not None:
            asked_for = again
        else:  # lapsed: the same failed login is still the one asked again for
            asked_for = remembered[1] if _login_of(read) == remembered[1] else None
        with _KEYCHAIN_READS_LOCK:
            forgotten = max(_FORGOTTEN_ALL[0], _FORGOTTEN.get(key, 0))
            if read.unreadable is None:
                forgotten = max(forgotten, _FORGOTTEN_LOGINS[0])
            if forgotten <= generation:
                reads[key] = (read, asked_for, _monotonic())
        return read


def _worked(account: ClaudeAccount, creds: ClaudeCredentials) -> None:
    """The endpoint took ``creds`` (:func:`endpoint_usage`): a kept read of that login, asked
    again for after a refusal, is no longer one that failed (:func:`_failed`), and stands as
    a good one does. Without this, a token refused once that then worked was read again
    every :data:`USAGE_MAX_AGE_SECONDS` until an event (review of be7a2d2a, n1)."""
    if not (_claude_codes(account) and keychain_platform()):
        return
    key, login = (keychain_service(account), keychain_account()), login_digest(creds)
    with _KEYCHAIN_READS_LOCK:
        kept = _KEYCHAIN_READS.get(key)
        if kept is not None and kept[1] == login and _login_of(kept[0]) == login:
            _KEYCHAIN_READS[key] = (kept[0], None, kept[2])


def _login_of(read: KeychainRead | ItemLogin) -> str | None:
    """The login ``read`` holds, by its digest (:func:`login_digest`, or an item login's
    fingerprint); ``None`` when it holds none."""
    if isinstance(read, ItemLogin):
        return read.token
    return None if read.credentials is None else login_digest(read.credentials)


def _failed(read: KeychainRead | ItemLogin, asked_again_for: str | None) -> bool:
    """Whether ``read`` is of a login that failed, which :func:`_remembered` lets lapse: none
    (signed out, never signed in), or the one it was asked again for, which the item still
    held: expired (:func:`stored_login`) or refused by the endpoint (:func:`endpoint_usage`).
    Not an answer the store would not give (``unreadable``)."""
    if read.unreadable is not None:
        return False
    login = _login_of(read)
    return login is None or login == asked_again_for


def read_keychain(
    service: str, account: str, *, fresh: bool = False, again: str | None = None
) -> KeychainRead:
    """The item ``service``/``account`` of the login Keychain, read through ``security``.

    ``security find-generic-password -a <account> -w -s <service>``, run as an argument
    list (never a shell) under :data:`KEYCHAIN_TIMEOUT_SECONDS`, prints the item's text,
    the same JSON as ``.credentials.json``. Nothing it prints is logged, kept or put into
    a reason or an exception; the credentials lifted out of it are kept in this process
    until something can have changed the item (:func:`forget_keychain_reads`), unless
    ``fresh``; ``again`` asks once more for a login that could not be used, and a login that
    failed is asked again once its read is :data:`USAGE_MAX_AGE_SECONDS` old
    (:func:`_remembered`). A read is a subprocess, which callers run off the UI thread.

    No item (exit 44), or no login Keychain at all (37, 50), is ``found=False``; a locked
    Keychain, one that refused, a timeout and anything else is ``unreadable``, in words.

    One ask per item is in flight at a time: the look at the memo, the ask and the keeping
    of what it answered are under the item's own lock, so a second reader of a cold item
    (the shell's frame and the headroom it triggers are threads) waits for the first's
    answer and takes it from the memo. Without that, each looked, found nothing, and asked,
    and a user with a locked login Keychain got its unlock dialog twice at startup (r24 1).
    A ``fresh`` read still asks, after the one in flight; the reads of other items go on.
    """
    return _remembered(
        _KEYCHAIN_READS,
        _KEYCHAIN_ASKING,
        (service, account),
        lambda: _ask_keychain(service, account),
        fresh=fresh,
        again=again,
    )


def _ask_keychain(service: str, account: str) -> KeychainRead:
    import subprocess

    from aisquare.core.spawn import spawn_close_fds

    argv = [KEYCHAIN_TOOL, "find-generic-password", "-a", account, "-w", "-s", service]
    try:
        done = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=KEYCHAIN_TIMEOUT_SECONDS,
            check=False,
            close_fds=spawn_close_fds(argv),  # no fork on macOS: no line over asq's panes
        )
    except subprocess.TimeoutExpired:  # carries what it printed so far: dropped here
        return KeychainRead(
            found=False,
            unreadable=f"could not read the Keychain (no answer in {KEYCHAIN_TIMEOUT_SECONDS:g} s)",
            problem="timeout",
        )
    except OSError as exc:
        why = exc.strerror or "not run"
        return KeychainRead(
            found=False,
            unreadable=f"could not read the Keychain ({KEYCHAIN_TOOL}: {why})",
            problem="failed",
        )
    if done.returncode == 0:
        text = done.stdout.decode("utf-8", "replace").strip()
        if not text:
            return KeychainRead(found=False)
        return KeychainRead(found=True, credentials=credentials_in(_item_json(text)))
    if done.returncode == _ITEM_NOT_FOUND or done.returncode in _NO_KEYCHAIN:
        return KeychainRead(found=False)
    problem, said = _keychain_problem(done.returncode, done.stderr)
    return KeychainRead(found=False, unreadable=said, problem=problem)


def _item_json(text: str) -> dict[str, Any] | None:
    """The item's JSON: as ``security -w`` printed it, or from the hex it prints instead
    for a password with a byte it will not print as it stands."""
    for candidate in (text, _unhex(text)):
        if candidate is None:
            continue
        try:
            loaded: Any = json.loads(candidate)
        except ValueError:
            continue
        return loaded if isinstance(loaded, dict) else None
    return None


def _unhex(text: str) -> str | None:
    if not _HEX.fullmatch(text):
        return None
    try:
        return bytes.fromhex(text).decode("utf-8")
    except ValueError:
        return None


def _keychain_problem(code: int, stderr: bytes) -> tuple[KeychainProblem, str]:
    """Why ``security`` exited ``code``: its kind, and the row's words. By the exit code
    first, which is the OSStatus's low byte, then by what it said, as Claude Code
    classifies it."""
    said = stderr.decode("utf-8", "replace").lower()
    if code in _LOCKED or any(
        words in said
        for words in ("interaction is not allowed", "interactionnotallowed", "canceled")
    ):
        return "locked", KEYCHAIN_LOCKED
    if code in _REFUSED or any(words in said for words in ("name or passphrase", "authfailed")):
        return "refused", KEYCHAIN_REFUSED
    if "locked" in said or "unlock" in said:
        return "locked", KEYCHAIN_LOCKED
    return "failed", f"could not read the Keychain (security exited {code})"


# --- a slot's login kept under its old Keychain name: the home's move (#31) ------------------
#
# A login too long to copy without putting it on a command line (``KEYCHAIN_LINE_LIMIT``) stays
# where it is: the slot is PINNED to the directory its old place's item is named by, recorded in
# its marker (``MARKER``'s ``keychain_dir``), and every launch on it sets
# ``CLAUDE_SECURESTORAGE_CONFIG_DIR`` to that directory, which Claude Code keys its item on.

KEYCHAIN_PIN_KEY = "keychain_dir"
"""The marker's key for a slot's pin: the raw ``CLAUDE_CONFIG_DIR`` its item is named by."""
KEYCHAIN_PIN_VAR = "AISQUARE_KEYCHAIN_PIN"
"""Set beside ``CLAUDE_SECURESTORAGE_CONFIG_DIR`` by a pinned slot's launch, to its value: the
variable is then rlx's pin, not the user's, so a read or a launch of another account in that
environment names that account's own item (:func:`_users_secure_storage`)."""
_PINS: dict[str, tuple[int, str | None]] = {}
"""Each marker's pin as last read, by its path, with the file's ``st_mtime_ns``."""


def keychain_pin(account: ClaudeAccount) -> str | None:
    """The directory ``account``'s Keychain item is named by when the home's move pinned it
    (:data:`KEYCHAIN_PIN_KEY` in its marker), else ``None``: every slot but one whose login was
    too long to copy. Read again only when the marker changed."""
    if not account.managed:
        return None
    marker = account.config_dir / MARKER
    try:
        changed = marker.stat().st_mtime_ns
    except OSError:
        return None
    kept = _PINS.get(str(marker))
    if kept is not None and kept[0] == changed:
        return kept[1]
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    pin = data.get(KEYCHAIN_PIN_KEY) if isinstance(data, dict) else None
    found = pin if isinstance(pin, str) and pin else None
    _PINS[str(marker)] = (changed, found)
    return found


def pin_keychain_dir(account: ClaudeAccount, directory: str | None) -> None:
    """Record (``directory``) or take away (``None``) ``account``'s pin in its marker, keeping
    everything else the marker says. Raises ``OSError`` when it cannot be written."""
    from aisquare.core.atomic import write_replacing

    marker = account.config_dir / MARKER
    if directory is None and not marker.is_file():
        return  # no slot there: nothing pinned to take away
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if directory is None:
        data.pop(KEYCHAIN_PIN_KEY, None)
    else:
        data[KEYCHAIN_PIN_KEY] = directory
    write_replacing(marker, json.dumps(data, indent=2) + "\n")
    _PINS.pop(str(marker), None)


def _users_secure_storage(source: Mapping[str, str]) -> str | None:
    """``CLAUDE_SECURESTORAGE_CONFIG_DIR`` as the user set it in ``source``; ``None`` when unset
    or when it is a pinned slot's (:data:`KEYCHAIN_PIN_VAR`), which names that slot's item only."""
    directory = source.get(SECURE_STORAGE_VAR)
    if directory is not None and source.get(KEYCHAIN_PIN_VAR) == directory:
        return None
    return directory


def keychain_copy_fits(service: str, account: str, data: bytes) -> bool:
    """Whether :func:`add_keychain_item` can write ``data`` on one ``security -i`` line."""
    return len(_add_line(service, account, data)) <= KEYCHAIN_LINE_LIMIT


# --- an item copied to another name: the home's move (#31, H2) ----------------------------------
#
# A managed slot's item is named by its config dir (`keychain_service`), so a slot the home's
# move takes elsewhere is signed out unless its item is copied to the name its new place
# hashes to. Copied as Claude Code writes an item: `add-generic-password -U -a <account>
# -s <service> -X <hex>`, given to `security -i` on its stdin, so the secret is never on a
# command line, where any process of this user could read it. `security -i` reads a command
# line of at most 4096 bytes; Claude Code keeps its own to 4,032, and so does this.

KEYCHAIN_LINE_LIMIT = 4032
"""The longest command :func:`add_keychain_item` gives ``security -i``: Claude Code's own limit."""
_ITEM_NAME = re.compile(r"[A-Za-z0-9 ._-]+")
"""What a service or account may hold to be quoted on ``security -i``'s line as it stands."""


@dataclass(frozen=True)
class KeychainItemData:
    """What an item holds, as Claude Code's own lookup reads it (:func:`keychain_item_data`): its
    bytes, ``None`` with no item; or why the Keychain would not say."""

    data: bytes | None
    printed: bytes = b""
    """What ``security -w`` printed for it, as printed: a copy is the same item when the same
    lookup prints the same."""
    unreadable: str | None = None


def keychain_item_data(service: str, account: str) -> KeychainItemData:
    """The item ``service``/``account`` as Claude Code reads it, ``security
    find-generic-password -a <account> -w -s <service>``, undecoded: the bytes ``-w`` printed,
    or those of the hex it prints instead for data it will not print as it stands. Never
    logged, never kept, never in a reason."""
    done = _run_security(["find-generic-password", "-a", account, "-w", "-s", service])
    if isinstance(done, str):
        return KeychainItemData(None, unreadable=done)
    code, stdout, stderr = done
    if code == _ITEM_NOT_FOUND or code in _NO_KEYCHAIN:
        return KeychainItemData(None)
    if code != 0:
        return KeychainItemData(None, unreadable=_keychain_problem(code, stderr)[1])
    return KeychainItemData(_printed_item_bytes(stdout.removesuffix(b"\n")), printed=stdout)


def _printed_item_bytes(printed: bytes) -> bytes:
    """The data ``security -w`` printed as ``printed``: hex for data with a byte it will not
    print (as :func:`_item_json` reads it), the bytes as printed else."""
    text = printed.decode("ascii", "replace")
    if not _HEX.fullmatch(text):
        return printed
    data = bytes.fromhex(text)
    printable = all(0x20 <= byte < 0x7F or byte in (0x09, 0x0A, 0x0D) for byte in data)
    return printed if printable else data


def add_keychain_item(service: str, account: str, data: bytes) -> str | None:
    """Write ``data`` as the item ``service``/``account``, as Claude Code writes one, through
    ``security -i`` on its stdin (never a command line): ``None`` when ``security`` took it,
    otherwise why not. What it took is to be read back (:func:`keychain_item_data`): ``security -i``
    goes on past a command that failed."""
    if not (_ITEM_NAME.fullmatch(service) and _ITEM_NAME.fullmatch(account)):
        return "its name cannot be given to security as it stands"
    line = _add_line(service, account, data)
    if len(line) > KEYCHAIN_LINE_LIMIT:
        return f"it is {len(data):,} bytes, too long to copy without putting it on a command line"
    done = _run_security(["-i"], stdin=line.encode("ascii"))
    if isinstance(done, str):
        return done
    code, _stdout, stderr = done
    return None if code == 0 else _keychain_problem(code, stderr)[1]


def _add_line(service: str, account: str, data: bytes) -> str:
    """The ``security -i`` line that writes ``data`` as the item, as Claude Code writes one."""
    return f'add-generic-password -U -a "{account}" -s "{service}" -X "{data.hex()}"\n'


def delete_keychain_item(service: str, account: str) -> str | None:
    """Delete the item ``service``/``account``: ``None`` when it is gone (or was never
    there), otherwise why not."""
    done = _run_security(["delete-generic-password", "-a", account, "-s", service])
    if isinstance(done, str):
        return done
    code, _stdout, stderr = done
    if code in (0, _ITEM_NOT_FOUND) or code in _NO_KEYCHAIN:
        return None
    return _keychain_problem(code, stderr)[1]


def _run_security(args: list[str], *, stdin: bytes | None = None) -> tuple[int, bytes, bytes] | str:
    """``security <args>`` (:data:`KEYCHAIN_TOOL`, never a shell), given ``stdin``: its exit
    code and what it printed, or why it did not run. What it printed is never logged."""
    import subprocess

    from aisquare.core.spawn import spawn_close_fds

    argv = [KEYCHAIN_TOOL, *args]
    try:
        done = subprocess.run(
            argv,
            input=stdin,
            stdin=None if stdin is not None else subprocess.DEVNULL,
            capture_output=True,
            timeout=KEYCHAIN_TIMEOUT_SECONDS,
            check=False,
            close_fds=spawn_close_fds(argv),  # as _ask_keychain's
        )
    except subprocess.TimeoutExpired:  # carries what it printed so far: dropped here
        return f"the Keychain gave no answer in {KEYCHAIN_TIMEOUT_SECONDS:g} s"
    except OSError as exc:
        return f"{KEYCHAIN_TOOL}: {exc.strerror or 'not run'}"
    return done.returncode, done.stdout, done.stderr


def token_state(creds: ClaudeCredentials | None, now: datetime | None = None) -> str:
    if creds is None:
        return "missing"
    return "expired" if creds.expired(now) else "ok"


def signed_in(account: ClaudeAccount, *, fresh: bool = False) -> bool:
    """A login is recorded AND its credentials are where this platform keeps them.

    Identity alone is not enough: ``/logout`` deletes the credentials (the file on Linux,
    the item's login on macOS), and a stale ``oauthAccount`` left behind would read as a
    working login that Claude Code itself would refuse. A Keychain that would not say
    (:attr:`StoredLogin.unreadable`: locked, refused) is not a logout, so the recorded
    identity answers then, and the row says why its usage cannot be read rather than
    offer a log-in that would not help. ``fresh`` is :func:`credentials`'. Another agent's
    is its accounts slot's answer (``AgentAccounts.signed_in``).
    """
    return kind(account.agent).signed_in(account, fresh=fresh)


def _claude_signed_in(account: ClaudeAccount, *, fresh: bool = False) -> bool:
    """:func:`signed_in` for a Claude Code slot (``ClaudeCodeAccounts.signed_in``)."""
    if read_identity(claude_json_path(account)) is None:
        return False
    login = stored_login(account, fresh=fresh)
    return login.credentials is not None or login.unreadable is not None


PLAN_UNITS: Mapping[str, float] = MappingProxyType({"max 20x": 4.0, "max 5x": 1.0, "pro": 0.2})
"""Capacity units per Claude Code plan, as :func:`subscription_label` names it: a Max 5x is one
unit, a Max 20x four, a Pro about a fifth (``AgentAccounts.plan_units``)."""


def subscription_label(creds: ClaudeCredentials | None) -> str | None:
    """``max 5x`` from ``default_claude_max_5x``; the plain subscription type otherwise."""
    if creds is None:
        return None
    tier = creds.rate_limit_tier or ""
    match = re.search(r"claude_([a-z]+)_(\d+x)$", tier)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return creds.subscription_type


# --- what a usage-limit error says (#146) ----------------------------------------------------

BEFORE_LIMIT_REASON = "before limit"
"""The reason of a hand-over ``[accounts] before_limit = "switch"`` makes (F2 of #400): the
agent's account read over ``switch_at`` at a turn end, and no limit was hit. The ``switched``
line says it, ``(before limit)``, and the replacement is told it moved before its limit."""

# The time is matched by a BOUNDED pattern (an optional weekday or date, a clock
# time, am/pm — the shape ``_RESET_TIME`` reads) and nothing anchors the end: the
# rendered line can carry a period, a second sentence or more lines after the
# zone ("… (America/Toronto).\nUpgrade for more usage."), and an anchor made the
# whole match fail, which recorded the limit with no window and no reset
# (review of #205, finding 7). The window is a word, or ``5-hour``: Claude Code
# 2.1.312 renamed its five-hour window from "session limit" to "5-hour limit"
# (SMOKE11 1c), and ``[A-Za-z]+`` read no window, so no mark and no hand-over.
# A reset more than a day out is a date, ``Nov 1 at 2:09am`` (``Nov 1, 2027 at
# 2am`` in another year; ``Nov 1, 2:09am`` where the runtime's dates have no
# "at"), in 2.1.311 and 2.1.312 alike: read as a weekday was, a weekly or a
# model's limit kept no reset, so no mark either.
_DAY = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+"
_DATE = (
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}"
    r"(?:,\s*\d{4})?(?:,|\s+at)?\s+"
)
_CLOCK = r"\d{1,2}(?::\d{2})?\s*(?:am|pm)"
_LIMIT_MESSAGE = re.compile(
    r"hit your (?P<window>5-hour|[A-Za-z]+) limit"
    rf"(?:\s*·\s*resets\s+(?P<when>(?:{_DAY}|{_DATE})?{_CLOCK}))?"
    r"(?:\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+\-0-9]+)*)\))?",
    re.IGNORECASE,
)
_RESET_TIME = re.compile(
    r"^(?:(?P<day>mon|tue|wed|thu|fri|sat|sun)[a-z]*\s+"
    r"|(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<date>\d{1,2})"
    r"(?:,\s*(?P<year>\d{4}))?(?:,|\s+at)?\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)$",
    re.IGNORECASE,
)
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_WINDOW_NAMES = {"5-hour": "session"}
"""A window a notice names in another word than the one a limit mark keeps: 2.1.312's
``5-hour`` is the ``five_hour`` window 2.1.311 called ``session`` (Claude Code's own
classifier reads both as ``session``). The weekly, Opus, Sonnet and Fable names are
2.1.311's in 2.1.312."""


@dataclass(frozen=True)
class LimitNotice:
    """What a Claude Code usage-limit error told us: which window, and when it lifts."""

    window: str
    """``session``, ``weekly``, ``opus``, ``sonnet``… — lowercased, as the message named it."""
    resets_at: datetime | None
    """The reset as an aware UTC datetime, or ``None`` when the message named no time
    (or one this parser could not read — the raw text stays on the board event)."""


@dataclass(frozen=True)
class FailedTurn:
    """A turn the session's transcript records as ended on an error the agent fired no hook
    for (``AgentAccounts.failed_turn``): the agent's id for the turn, the error as a
    ``turn_failed`` event names it (``rate_limit`` for a usage limit, as Claude Code's
    ``StopFailure`` does; its window and reset are ``limit_from_transcript``'s), its
    text, and when the transcript recorded its end."""

    turn_id: str | None
    error: str
    message: str
    at: datetime | None = field(default=None, compare=False)


def parse_limit_notice(
    text: str | None,
    *,
    now: datetime | None = None,
    reading: ClaudeUsage | None = None,
    account: ClaudeAccount | None = None,
) -> LimitNotice | None:
    """Read ``You've hit your session limit · resets 12:30am (America/Toronto)``, or ``None``.

    That is the rendered text Claude Code shows — and hands a ``StopFailure``
    hook as ``last_assistant_message`` — when a subscription's rolling allowance
    runs out (measured in this machine's own transcripts, 2026-09-13; the errors
    reference documents the same four shapes: session, weekly, Opus, Sonnet,
    the weekly one with a weekday, ``resets Mon 12:00am``). Claude Code 2.1.312
    names the session window ``5-hour``, ``You've hit your 5-hour limit · resets
    5:36am (America/Toronto)``, and that reads as ``session`` too. The time is a clock
    time in the zone named in parentheses, or the local zone when none is; it
    is resolved to the next such moment at or after ``now``, on the named
    weekday when there is one. A reset more than a day out is a date, as 2.1.311
    and 2.1.312 render a weekly or a model's limit (``resets Nov 1 at 2:09am``):
    that day, in the year it names or the nearest. A ``rate_limit`` that is not a usage limit —
    ``Request rejected (429)`` from an API key, the server's own throttle —
    does not match, and the caller treats it as a limit with no reset time.

    A Kimi-backed slot's quota message (``You've reached your 5-hour usage limit. …``, which
    Claude Code hands on as ``API Error: Request rejected (429) · …``) is read by
    :func:`kimi_limit_notice` when Claude Code's own wording is not there and ``account`` is
    such a slot (:func:`provider_fingerprint`): ``reading`` is the slot's Kimi reading on
    record, whose window says the reset the message does not. An Amazon Ergo slot's is read by
    :func:`ergo_limit_notice` alone, and a Kimi slot's never by it, so a Kimi 429 never reads as
    Bedrock's one-minute throttle. Any other account's message, or
    one no account is named for, is read as Claude Code's alone (#824's review, NIT 12). No
    caller in rlx names one today (``services.hooks``, ``services.team``): the StopFailure
    hook's Kimi path is ``services.claude_accounts.provider_limit_notice``, asked first, whose
    notice they hand in; this fallback is for a caller that holds the slot itself.
    """
    if not text:
        return None
    match = _LIMIT_MESSAGE.search(text)
    if match is None:
        if account is None or provider_fingerprint(account) is None:
            return None
        from aisquare.core.agent_adapters import claude_provider

        if claude_provider.is_ergo(account):  # Bedrock's throttle is Ergo's, never Kimi's
            return ergo_limit_notice(text, now=now)
        return kimi_limit_notice(text, now=now, reading=reading)
    window = match.group("window").lower()
    window = _WINDOW_NAMES.get(window, window)
    when = (match.group("when") or "").strip()
    if not when:
        return LimitNotice(window, None)
    resets_at = _resolve_reset(when, match.group("zone"), now or _now())
    return LimitNotice(window, resets_at)


def kimi_limit_notice(
    text: str | None, *, now: datetime | None = None, reading: ClaudeUsage | None = None
) -> LimitNotice | None:
    """A Kimi quota message as a :class:`LimitNotice` (``agent_adapters.claude_kimi``): its
    window (``session``, ``weekly``, ``monthly``) and the reset of that window in ``reading``
    when one is on record, else the most the window can still run
    (``claude_kimi.WINDOW_BOUNDS``: five hours, seven days, and 31 days for a monthly limit,
    whose billing cycle Kimi does not name), so every Kimi limit leaves a mark. ``None`` for
    any other text."""
    from aisquare.core.agent_adapters import claude_kimi

    window = claude_kimi.limit_window(text)
    if window is None:
        return None
    return LimitNotice(window, claude_kimi.limit_reset(window, now=now or _now(), reading=reading))


def ergo_limit_notice(text: str | None, *, now: datetime | None = None) -> LimitNotice | None:
    """An Amazon Ergo slot's throttle (Bedrock's 429 ``ThrottlingException``, a per-minute
    quota per profile and Region) as a :class:`LimitNotice`: window ``per-minute``, lifting a
    minute on (``agent_adapters.claude_ergo``), so a pick passes the slot over for that minute
    and no longer. ``None`` for any other text: a refused key or a wrong Region is no limit."""
    from aisquare.core.agent_adapters import claude_ergo

    window = claude_ergo.limit_window(text)
    if window is None:
        return None
    return LimitNotice(window, claude_ergo.limit_reset(window, now=now or _now()))


UNNAMED_LIMIT_WAIT = timedelta(minutes=30)
"""How long a Kimi quota error whose words name no window keeps its slot out of picks when the
slot's reading shows no window spent, or none could be read (:func:`unnamed_limit_notice`): a
short mark of the session window, the shortest one, so a guess costs little and the next
automatic pick does not take the slot straight back (decision 32: every Kimi limit marks)."""


def unnamed_limit_notice(
    reading: ClaudeUsage | None, *, now: datetime | None = None
) -> LimitNotice:
    """A Kimi quota error whose words name no window (``APIProviderQuotaExhaustedError`` in
    words outside Kimi's three, another language's): the window ``reading`` shows spent, 100 %
    used and resetting ahead of ``now``, with that reset (the latest of several, which binds),
    else :data:`UNNAMED_LIMIT_WAIT` of the session window."""
    from aisquare.core.agent_adapters import claude_kimi

    moment = now or _now()
    spent: list[tuple[datetime, str]] = []
    for name, shown in claude_kimi.READING_WINDOWS.items():
        found = reading.window(shown) if reading is not None and reading.available else None
        if (
            found is not None
            and found.used_percent is not None
            and found.used_percent >= 100
            and found.resets_at is not None
            and found.resets_at > moment
        ):
            spent.append((found.resets_at, name))
    if spent:
        until, name = max(spent)
        return LimitNotice(name, until)
    return LimitNotice(claude_kimi.SESSION, moment + UNNAMED_LIMIT_WAIT)


def _resolve_reset(when: str, zone_name: str | None, now: datetime) -> datetime | None:
    clock = _RESET_TIME.match(when.strip())
    if clock is None:
        return None
    raw_hour = int(clock.group("hour"))
    minute = int(clock.group("minute") or 0)
    if raw_hour > 12 or minute > 59:  # `13:00pm` is no clock time; `12:30am` is 00:30
        return None
    hour = raw_hour % 12
    if clock.group("ampm").lower() == "pm":
        hour += 12
    try:
        zone: tzinfo = ZoneInfo(zone_name) if zone_name else _local_zone(now)
    except (ZoneInfoNotFoundError, ValueError):
        zone = _local_zone(now)
    local_now = now.astimezone(zone)
    candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    day = clock.group("day")
    month = clock.group("month")
    if month is not None:
        # `resets Nov 1 at 2:09am`: that date, in the year it names, else the one that puts
        # it nearest now (`Jan 2` read on Dec 30 is next year's; a notice read a little
        # late stays in the past, where a mark is simply not read, not a year away).
        year = clock.group("year")
        dates: list[datetime] = []
        for each in (
            (int(year),) if year else (local_now.year - 1, local_now.year, local_now.year + 1)
        ):
            try:
                dates.append(
                    datetime(
                        each,
                        _MONTHS.index(month.lower()[:3]) + 1,
                        int(clock.group("date")),
                        hour,
                        minute,
                        tzinfo=zone,
                    )
                )
            except ValueError:  # no such day (`Feb 30`, `Feb 29` in a common year)
                continue
        if not dates:
            return None
        return min(dates, key=lambda d: abs(d - local_now)).astimezone(UTC)
    if day is not None:
        # `resets Mon 12:00am`: the next Monday at that time — today if it is
        # Monday and the time is still ahead, else up to a week out.
        wanted = _WEEKDAYS.index(day.lower()[:3])
        ahead = (wanted - candidate.weekday()) % 7
        candidate += timedelta(days=ahead)
        if candidate < local_now:
            candidate += timedelta(days=7)
    elif candidate < local_now:
        candidate += timedelta(days=1)
    return candidate.astimezone(UTC)


_LOCALTIME = Path("/etc/localtime")
"""Where Linux and macOS keep the machine's zone: a TZif file, or a link to one."""


def _local_zone(now: datetime) -> tzinfo:
    """The local zone WITH its rules, so a moment days away gets the offset in force then.

    ``now.astimezone().tzinfo`` is a fixed offset — the one in force NOW — and a
    weekly reset read against it on the far side of a DST change came out an
    hour off, and with it the board's ``⏳ limited`` line, ``format_reset`` and
    the grace ``_derive`` gives a parked row (review of #205, fourth round). The
    zone is ``TZ``'s when the process has one, since that is what the clock
    itself honours, else ``/etc/localtime``'s. Only a zone neither can load —
    a POSIX rule string in ``TZ``, a machine without the file (Windows) — falls
    back to the offset in force now.
    """
    raw = os.environ.get("TZ")
    key = raw.strip().removeprefix(":") if raw is not None else None
    try:
        if key is None:
            if _LOCALTIME.is_file():
                with _LOCALTIME.open("rb") as handle:
                    return ZoneInfo.from_file(handle, key="localtime")
        elif Path(key).is_absolute():  # `TZ=:/usr/share/zoneinfo/America/Toronto`
            with Path(key).open("rb") as handle:
                return ZoneInfo.from_file(handle, key=key)
        elif key:  # an empty TZ is UTC, which the offset below already is
            return ZoneInfo(key)
    except (OSError, ValueError, ZoneInfoNotFoundError):
        pass
    return now.astimezone().tzinfo or UTC


def format_reset(when: datetime | None, *, now: datetime | None = None, clock: bool = True) -> str:
    """When a rate-limit window lifts, as a distance AND a clock time: ``in 3h 10m (18:00)``.

    The ONE formatter for every surface that shows a reset — ``accounts usage``
    / ``list --usage``, the Accounts page, the board's ``limited`` line, the
    agent's ``limit resets …`` detail and doctor's parked-agents line — because
    copies drifted (#152): two printed a bare ``HH:MM``, which for the seven-day
    window can be six days away and read as tonight. It lives in core so the
    services can call it too (review of #205, finding 9).

    The rules, each chosen so nobody has to do calendar arithmetic:

    - under an hour: ``in 12m`` — the clock time adds nothing;
    - later the same LOCAL day: ``in 3h 10m (18:00)``;
    - another day: ``in 2d 4h (Tue 02:00)`` — the weekday is what tells a
      weekly reset from tonight's, and it is never a bare ``HH:MM`` again;
    - already past (the endpoint's reading is a little stale): ``now``.

    ``now`` is the clock to measure against; production reads the wall clock,
    tests pass one so the midnight boundary can be pinned. Returns ``""`` for
    ``None`` so callers can append it unconditionally. ``clock=False`` is the
    distance alone, ``in 3h 10m``, for a reader whose clock is not this
    machine's: the Remote's phone, which tells the time itself.
    """
    if when is None:
        return ""
    moment = now if now is not None else datetime.now(tz=UTC)
    # In UTC on purpose: two aware datetimes that share one tzinfo subtract by
    # their WALL CLOCKS (Python ignores the offsets then), so a reset across a
    # DST change would read an hour long; the endpoint's UTC stamps never hit
    # this, a caller's zoned pair would (review of #205, second round).
    remaining = when.astimezone(UTC) - moment.astimezone(UTC)
    if remaining <= timedelta(0):
        return "now"
    total_minutes = int(remaining.total_seconds() // 60)
    days, rest = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    # The clock time is shown to the nearest MINUTE. Measured against the live
    # endpoint (2026-09-13): the same window's ``resets_at`` came back as
    # 08:59:59.86, 09:00:00.26 and 08:59:59.62 on three calls seconds apart —
    # it jitters across the second boundary — so a truncated ``%H:%M`` flickered
    # between 04:59 and 05:00 from one refresh to the next. Rounding says what
    # a person means by the time of a reset, and the distance still moves.
    local_when = (when.astimezone() + timedelta(seconds=30)).replace(second=0, microsecond=0)
    # Each instant in the local zone AS OF THAT INSTANT. ``astimezone()`` with no
    # argument attaches the fixed offset in force at the value it converts, and
    # reusing the reset's offset for ``now`` compared the two dates an hour apart
    # across a DST change — a next-day reset printed as a bare clock time, the
    # very drift #152 removed (review of #205, second round).
    local_now = moment.astimezone()
    if remaining < timedelta(hours=1):
        return f"in {max(minutes, 1)}m"
    if days == 0:
        distance = f"{hours}h" if minutes == 0 else f"{hours}h {minutes:02d}m"
    else:
        distance = f"{days}d" if hours == 0 else f"{days}d {hours}h"
    if not clock:
        return f"in {distance}"
    if local_when.date() == local_now.date():
        return f"in {distance} ({local_when:%H:%M})"
    return f"in {distance} ({local_when:%a %H:%M})"


def format_age(when: datetime | None, *, now: datetime | None = None) -> str:
    """`` · as of 3h ago`` for a reading taken a while back; ``""`` when recent or unknown.

    The one formatter for a reading's age, as :func:`format_reset` is for a reset:
    a Codex account's usage is what its newest session recorded, as fresh as that
    account's last turn, and ``accounts usage`` and the Accounts page both say so.
    Under ten minutes it adds nothing.
    """
    if when is None:
        return ""
    moment = now if now is not None else datetime.now(tz=UTC)
    minutes = int((moment.astimezone(UTC) - when.astimezone(UTC)).total_seconds() // 60)
    if minutes < 10:
        return ""
    if minutes < 120:
        return f" · as of {minutes}m ago"
    if minutes < 48 * 60:
        return f" · as of {minutes // 60}h ago"
    return f" · as of {minutes // (24 * 60)}d ago"


# --- launching ------------------------------------------------------------------------


LAUNCH_VARS = (CONFIG_DIR_VAR, TMPDIR_VAR)
"""The two variables an account IS, for a launch."""

PLAIN_VARS = {
    CONFIG_DIR_VAR: "AISQUARE_PLAIN_CLAUDE_CONFIG_DIR",
    TMPDIR_VAR: "AISQUARE_PLAIN_CLAUDE_CODE_TMPDIR",
}
"""Where a launch onto a managed slot keeps the launching shell's own two variables.

The launch overwrites both with the slot's, and nothing started under the slot
could otherwise tell which directory the plain claude is. A variable the shell
did not have gets no copy.
"""


def _launch_vars(agent: str) -> tuple[tuple[str, ...], Mapping[str, str]]:
    """The variables an account of ``agent`` IS (:func:`account_vars`: Claude Code's
    :data:`LAUNCH_VARS`), and where a launch keeps the shell's own (``plain_vars``: Claude
    Code's :data:`PLAIN_VARS`)."""
    accounts = kind(agent)
    return account_vars(accounts), accounts.plain_vars


def account_vars(accounts: AgentAccounts) -> tuple[str, ...]:
    """Every variable that says which of ``accounts`` a process runs on: its home's first,
    then its ``extra_env`` and its ``home_paths``."""
    return (accounts.home_env, *accounts.extra_env, *accounts.home_paths)


def plain_environment(
    environ: Mapping[str, str] | None = None, *, agent: str = AGENT
) -> dict[str, str]:
    """The plain claude's two variables as ``environ`` (default: this process's) has them.

    ``agent`` asks the same of another agent's (``CODEX_HOME`` for Codex), read
    by the same rule against that agent's own slots and copies.

    Each one ``environ`` sets to a non-blank value, as a plain ``claude`` started
    from it would read them, except in an environment that runs under one of
    OUR slots: ``CLAUDE_CONFIG_DIR`` names the slot there, and both variables
    are the slot's. The plain claude's are then the :data:`PLAIN_VARS` copies
    the launch kept, or none when the launching shell had none (``~/.claude``).
    Read as they stood, every hook of an agent on slot 2 took slot 2 for slot 1.
    The automatic hand-over then read slot 2's usage under slot 1's name and
    relaunched the limited agent on slot 2 as ``--account 1`` (review of #205,
    sixth round).
    """
    source = os.environ if environ is None else environ
    launch_vars, plain_vars = _launch_vars(agent)
    own = {var: source[var] for var in launch_vars if source.get(var, "").strip()}
    config_dir = own.get(launch_vars[0])
    if (
        config_dir is None
        or managed_slot(paths.expand_user(Path(config_dir.strip())), agent) is None
    ):
        return own
    return {var: source[kept] for var, kept in plain_vars.items() if source.get(kept, "").strip()}


def launch_env(account: ClaudeAccount) -> dict[str, str]:
    """The two variables that make a launch run under ``account`` — none for the default.

    The default slot is "whatever this shell's ``claude`` is", so it ADDS
    nothing: see the module docstring for why ``CLAUDE_CONFIG_DIR=~/.claude``
    would not be the same thing. A launch that may already carry another
    account's variables (a role binding) wants :func:`apply_launch_env`.
    """
    if not account.managed:
        return {}
    accounts = kind(account.agent)
    env = {accounts.home_env: str(account.config_dir)}
    if account.tmp_dir is not None:
        # Each of its scratch variables names the slot's scratch dir; Codex has none, and
        # keeps its temporary files under its home.
        env.update(dict.fromkeys(accounts.extra_env, str(account.tmp_dir)))
    env.update({name: str(account.config_dir / at) for name, at in accounts.home_paths.items()})
    pin = keychain_pin(account)
    if pin is not None:
        # Its login stays under the Keychain name its old place hashed to (#31): Claude Code
        # keys its item on this variable when it is set. Said as ours beside it, so no other
        # account's launch or read in this environment takes it for the user's own.
        env[SECURE_STORAGE_VAR] = pin
        env[KEYCHAIN_PIN_VAR] = pin
    return env


def apply_launch_env(
    env: dict[str, str], account: ClaudeAccount, *, shell: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Make ``env`` launch under ``account``, in place, and return it.

    A managed slot sets both variables, and keeps the shell's own beside them
    under :data:`PLAIN_VARS`. The default slot RESTORES the shell's own: each
    variable becomes what the launching shell had, and one the shell did not
    have is removed — so ``--account 1`` means "the plain claude of this shell"
    even when the role's binding had pointed the launch at another directory.
    Without the restore a launch announced as the default ran on whatever the
    binding said, which is the one thing the flag exists to override. "The
    shell's own" is :func:`plain_environment`'s reading, so a shell that itself
    runs under one of our slots restores the plain claude, never that slot.
    ``shell`` defaults to this process's environment.
    """
    launch_vars, plain_vars = _launch_vars(account.agent)
    plain = plain_environment(shell, agent=account.agent)
    pin = env.pop(KEYCHAIN_PIN_VAR, None)
    if pin is not None and env.get(SECURE_STORAGE_VAR) == pin:
        del env[SECURE_STORAGE_VAR]  # another slot's pin (#31): set again below only for its own
    wanted: dict[str, str | None]
    if account.managed:
        env.update(launch_env(account))
        wanted = {kept: plain.get(var) for var, kept in plain_vars.items()}
        # A Kimi-backed slot signs in by its key helper alone: a key or token the shell
        # carries would win over it in Claude Code, and send Kimi's requests elsewhere.
        wanted.update(dict.fromkeys(_launch_drops(account)))
    else:
        wanted = {var: plain.get(var) for var in launch_vars}
        wanted.update(dict.fromkeys(plain_vars.values()))  # restored in place: no copy to go stale
    for var, value in wanted.items():
        if value is None:
            env.pop(var, None)
        else:
            env[var] = value
    return env


def _launch_drops(account: ClaudeAccount) -> tuple[str, ...]:
    from aisquare.core.agent_adapters import claude_provider

    return claude_provider.launch_drops(account)


# --- Claude Code's accounts slot (core.agent_adapters.types.AgentAccounts) ---------------

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
"""What Claude Code's ``/usage`` reads; ``anthropic-beta: oauth-2025-04-20`` is required."""
OAUTH_BETA = "oauth-2025-04-20"
USAGE_TIMEOUT_SECONDS = 10.0


def _window(raw: Any) -> tuple[float | None, datetime | None]:
    """One window's percent USED and its reset; a non-null ``locked_reason`` reads 100 %: the
    endpoint says the window refuses requests, whatever its figure (#277)."""
    if not isinstance(raw, dict):
        return None, None
    percent = raw.get("utilization")
    resets = raw.get("resets_at")
    when: datetime | None = None
    if isinstance(resets, str) and resets:
        try:
            when = datetime.fromisoformat(resets)
        except ValueError:
            when = None
    value = float(percent) if isinstance(percent, int | float) else None
    if raw.get("locked_reason") is not None:
        value = 100.0
    return value, when


RETRY_AFTER_MAX_SECONDS = 6 * 3600.0
"""The longest ``Retry-After`` honoured: a header asking for days is a broken header."""


def _retry_after(headers: Mapping[str, str], now: datetime) -> float | None:
    """The seconds an answer's ``Retry-After`` asks to wait — a number, or an HTTP date —
    clamped to [1 s, :data:`RETRY_AFTER_MAX_SECONDS`]; ``None`` when it sent none we read."""
    raw = next((value for key, value in headers.items() if key.lower() == "retry-after"), None)
    if raw is None or not raw.strip():
        return None
    seconds: float | None
    try:
        seconds = float(raw.strip())
    except ValueError:
        from email.utils import parsedate_to_datetime

        try:
            when = parsedate_to_datetime(raw.strip())
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - now).total_seconds()
    if seconds != seconds:  # NaN
        return None
    return min(RETRY_AFTER_MAX_SECONDS, max(1.0, seconds))


_FAMILY_WEEK = "seven_day_"
"""The prefix of a per-family weekly window in the usage payload: ``seven_day_opus``…"""
MODEL_FAMILY_NAMES = frozenset(MODEL_FAMILIES.values())
"""The model families a per-family window or limit can name (``opus``, ``sonnet``…)."""
_SESSION_KINDS = frozenset({"session", "five_hour"})
_WEEK_KINDS = frozenset({"weekly", "weekly_all", "week", "seven_day"})
_SCOPED_KIND = "weekly_scoped"
"""The ``limits[]`` kind of a per-family week (P0-W0, Claude Code 2.1.309): its
``scope.model.display_name`` names the family ("Fable", "Opus")."""


def _fuller(a: float | None, b: float | None) -> float | None:
    return b if a is None else a if b is None else max(a, b)


@dataclass(frozen=True)
class _Limit:
    """One ``limits[]`` entry: its kind, percent USED, the model family a ``weekly_scoped``
    entry is scoped to (``None`` otherwise, or when the name is no family), and its reset."""

    kind: str
    percent: float
    family: str | None = None
    resets_at: datetime | None = None


def _family_weeks(payload: Mapping[str, Any]) -> tuple[dict[str, float], dict[str, datetime]]:
    """Every per-family week in ``payload``, keyed by family, the fuller figure winning.

    Two places can say it. ``limits[]`` entries of kind ``weekly_scoped``, scoped to a
    model by ``scope.model.display_name``, are where the endpoint really sends it (P0-W0:
    every ``seven_day_<family>`` key was null). A top-level ``seven_day_<family>`` window
    is read too, but only for a known family: ``seven_day_breakdown`` and its like are
    ``seven_day_*`` dicts that are no window (#277, P0-W3c). A ``limits[]`` kind named
    after a family (``opus``, ``seven_day_opus``) counts as that family's week as well.
    """
    percents: dict[str, float] = {}
    resets: dict[str, datetime] = {}
    for key, raw in payload.items():
        family = key.removeprefix(_FAMILY_WEEK)
        if not key.startswith(_FAMILY_WEEK) or family not in MODEL_FAMILY_NAMES:
            continue
        percent, when = _window(raw)
        if percent is not None:
            percents[family] = percent
        if when is not None:
            resets[family] = when
    for limit in _limits(payload):
        named = limit.kind.removeprefix(_FAMILY_WEEK)
        scoped = limit.family or (named if named in MODEL_FAMILY_NAMES else None)
        if scoped is None:
            continue
        percents[scoped] = max(percents.get(scoped, limit.percent), limit.percent)
        if limit.resets_at is not None and scoped not in resets:
            resets[scoped] = limit.resets_at
    return percents, resets


def _limits(payload: Mapping[str, Any]) -> list[_Limit]:
    """``limits[]`` as :class:`_Limit`: an entry without a string kind or a number is
    skipped — the field is undocumented, and an unknown shape costs it, never the reading."""
    raw = payload.get("limits")
    found: list[_Limit] = []
    for entry in raw if isinstance(raw, list) else []:
        if not isinstance(entry, dict):
            continue
        kind, percent = entry.get("kind"), entry.get("percent", entry.get("utilization"))
        if not isinstance(kind, str) or not isinstance(percent, int | float):
            continue
        family = _scoped_family(entry) if kind.lower() == _SCOPED_KIND else None
        _percent, when = _window({"resets_at": entry.get("resets_at")})
        found.append(_Limit(kind.lower(), float(percent), family, when))
    return found


def _scoped_family(entry: Mapping[str, Any]) -> str | None:
    """The family a ``weekly_scoped`` entry's ``scope.model.display_name`` names, or ``None``."""
    scope = entry.get("scope")
    model = scope.get("model") if isinstance(scope, dict) else None
    name = model.get("display_name") if isinstance(model, dict) else None
    return model_family(name) if isinstance(name, str) else None


def _limit_of(payload: Mapping[str, Any], kinds: frozenset[str]) -> float | None:
    return max((limit.percent for limit in _limits(payload) if limit.kind in kinds), default=None)


TOKEN_EXPIRED_REASON = "the stored token has expired"
TOKEN_REJECTED_REASON = "the token was rejected (HTTP 401)"
TLS_BUNDLE_REASON = "TLS: the CA bundle could not be loaded"
"""Why there is no reading when ``SSL_CERT_FILE`` / ``SSL_CERT_DIR`` will not load (#403)."""
TLS_CERT_REASON = "TLS certificate could not be verified"
"""Why there is no reading when the endpoint's certificate did not verify (#403)."""
KEYCHAIN_CAUSES: dict[KeychainProblem, tuple[UsageCause, str | None]] = {
    "locked": (UsageCause.keychain_locked, KEYCHAIN_LOCKED_REASON),
    "refused": (UsageCause.keychain_refused, KEYCHAIN_REFUSED_REASON),
    "timeout": (UsageCause.keychain_timeout, None),
    "failed": (UsageCause.keychain_failed, None),
}
"""A Keychain's kind of refusal as a reading's cause, and its reason when the words of
:func:`stored_login` carry a fix of their own (``None``: its words stand)."""


def keychain_cause(problem: KeychainProblem) -> tuple[UsageCause, str | None]:
    """:data:`KEYCHAIN_CAUSES`' answer, a locked Keychain in an SSH login said as one: its fix
    is the Mac's own asq, not an unlock this session cannot see (:func:`over_ssh`)."""
    if problem == "locked" and over_ssh():
        return UsageCause.keychain_locked_ssh, KEYCHAIN_LOCKED_SSH_REASON
    return KEYCHAIN_CAUSES[problem]


def no_login_reason() -> str:
    """Why an account with no stored login has no reading."""
    if keychain_platform():
        return "no login in the Keychain or a credentials file — not signed in"
    return "no credentials file — not signed in"


def _unread(cause: UsageCause, reason: str, **fields: Any) -> ClaudeUsage:
    """A reading with nothing to show, its ``cause`` set: the service stamps the fix
    (``services.claude_accounts.usage``), the one place it is."""
    return ClaudeUsage(available=False, reason=reason, cause=cause, **fields)


def endpoint_usage(
    account: ClaudeAccount, *, now: datetime | None, fetch: UsageFetch, fresh: bool = False
) -> ClaudeUsage:
    """The account's five-hour and seven-day windows, or why they cannot be read.

    Reads the token where Claude Code keeps it (:func:`stored_login`: the
    credentials file, or on macOS the login Keychain) and sends it to
    :data:`USAGE_URL` only, through ``fetch`` (the service's HTTP GET: core opens
    no socket); a token that has already expired is not sent at all: only Claude
    Code refreshes it, on the account's next session or when the service's
    ``read_usage`` has it do so. A Keychain that would not show the token says why
    (locked, refused; locked in an SSH login, :func:`keychain_cause`), and asks for
    no log-in. No reason ever carries the token. ``fresh`` reads the login again
    rather than take the read this process kept: after a refresh, the token it left.
    ``fetched_at`` is left for the caller to stamp.

    A token the endpoint refused (a 401) may be one Claude Code has renewed since this
    process read the item: the item is read once more (``again``, :func:`stored_login`),
    and a token it holds now, another, is sent once. One the item still holds is refused
    as it stands, and not read again for it until something can have changed the item, or
    its read is :data:`USAGE_MAX_AGE_SECONDS` old (:func:`_remembered`). A token the
    endpoint takes is a login that works, whatever it answered before: its kept read no
    longer lapses (:func:`_worked`).

    Every window the endpoint sends is read (#277): the per-family weeks
    (``seven_day_opus``, ``seven_day_sonnet``: :attr:`ClaudeUsage.family_week_percent`),
    the ``limits[]`` entries, folded into the window of their kind as the fuller figure,
    and a ``locked_reason``, which reads that window 100 % used. Keys it does not know
    are ignored. A plan with one of the two windows has that one alone
    (:func:`session_and_week`): a ``five_hour`` that is null, left out or says
    nothing is a plan with a weekly limit alone, read by its week. An answer with neither
    window is no reading.
    """
    login = stored_login(account, fresh=fresh)
    reading = _usage_of(login, now=now, fetch=fetch)
    creds = login.credentials
    if not fresh and creds is not None and reading.cause is UsageCause.token_rejected:
        renewed = stored_login(account, again=login_digest(creds))
        if renewed.credentials is not None and renewed.credentials != creds:
            reading = _usage_of(renewed, now=now, fetch=fetch)
    elif creds is not None and reading.available:
        _worked(account, creds)
    return reading


def _usage_of(login: StoredLogin, *, now: datetime | None, fetch: UsageFetch) -> ClaudeUsage:
    """:func:`endpoint_usage` of the login ``login`` holds: the endpoint's answer to its
    token, or why it was not asked."""
    creds = login.credentials
    if creds is None:
        if login.unreadable is None:
            return _unread(UsageCause.token_missing, no_login_reason())
        cause, said = keychain_cause(login.problem or "failed")
        return _unread(cause, said or login.unreadable)
    if creds.expired(now):
        return _unread(UsageCause.token_expired, TOKEN_EXPIRED_REASON, needs_login=True)
    headers = {
        "Authorization": f"Bearer {creds.access_token}",
        "anthropic-beta": OAUTH_BETA,
        "Accept": "application/json",
        "User-Agent": f"aisquare-cli/{__version__}",
    }
    try:
        answer = fetch(USAGE_URL, headers, USAGE_TIMEOUT_SECONDS)
    except OSError as exc:  # URLError, a refused connection, a timeout
        # #403's two TLS failures, each with its own cause: the fix is tls.BUNDLE_FIX /
        # tls.CERT_HINT (the service's USAGE_FIXES), shown beside the reason, not inside it.
        if isinstance(exc, tls.CABundleError):
            return _unread(UsageCause.tls_bundle, TLS_BUNDLE_REASON)
        if tls.cert_failure(exc):
            return _unread(UsageCause.tls_cert, TLS_CERT_REASON)
        return _unread(
            UsageCause.unreachable, f"could not reach the usage endpoint ({type(exc).__name__})"
        )
    status, body = answer[0], answer[1]
    answered: Mapping[str, str] = answer[2] if len(answer) == 3 else {}
    wait = _retry_after(answered, now or datetime.now(tz=UTC))
    if status == 429 or (status == 503 and wait is not None):
        # Not a login problem: the wait is recorded by the service's ``read_usage`` (F1 of #400).
        moment = now or datetime.now(tz=UTC)
        return _unread(
            UsageCause.rate_limited,
            f"HTTP {status} from the usage endpoint — rate-limited",
            rate_limited=True,
            rate_limited_until=moment + timedelta(seconds=wait) if wait is not None else None,
        )
    if status == 401:
        return _unread(UsageCause.token_rejected, TOKEN_REJECTED_REASON, needs_login=True)
    if status != 200:
        return _unread(UsageCause.http_error, f"HTTP {status} from the usage endpoint")
    try:
        payload: Any = json.loads(body)
    except ValueError:
        return _unread(UsageCause.bad_answer, "the usage endpoint did not answer with JSON")
    if not isinstance(payload, dict):
        return _unread(UsageCause.bad_answer, "the usage endpoint answered in an unknown shape")
    session_percent, session_resets = _window(payload.get("five_hour"))
    week_percent, week_resets = _window(payload.get("seven_day"))
    if session_percent is None and week_percent is None:
        return _unread(UsageCause.bad_answer, "the usage endpoint answered without the two windows")
    family_percent, family_resets = _family_weeks(payload)
    return ClaudeUsage(
        available=True,
        # The windows the plan HAS: a Max plan with a weekly limit alone answers with no
        # five-hour window (2026-11-13), and is ranked, counted and shown by its week.
        windows=session_and_week(
            _fuller(session_percent, _limit_of(payload, _SESSION_KINDS)),
            session_resets,
            _fuller(week_percent, _limit_of(payload, _WEEK_KINDS)),
            week_resets,
        ),
        family_week_percent=family_percent,
        family_week_resets_at=family_resets,
        fetched_at=now,
    )


class ClaudeFolderTrust:
    """Claude Code's folder trust: ``projects["<folder>"].hasTrustDialogAccepted`` in each
    account's ``.claude.json``, under its own lock (``core.claude_sharing``)."""

    file_name = CLAUDE_JSON

    def scope(self, base: claude_sharing.TrustScope) -> claude_sharing.TrustScope:
        return base  # core.claude_sharing's rules are Claude Code's

    def read(self, account: ClaudeAccount) -> dict[str, bool]:
        data = claude_sharing.read_claude_json(claude_json_path(account))
        return dict.fromkeys(claude_sharing.trusted_folders(data), True)

    def grant(self, account: ClaudeAccount, *keys: str) -> list[str]:
        return claude_sharing.grant_trust(claude_json_path(account), *keys)


# --- a slot whose model provider is not Anthropic (agent_adapters.claude_provider) ----------
#
# A provider-backed slot (Kimi Code's, Amazon Ergo's) is a Claude Code slot signed in by a key
# file of its own, not an OAuth login: no `.claude.json` identity, no credentials file, no
# Keychain item. Its provider says who it is and whether it is signed in; every other answer is
# as for any slot.


def _provider(account: ClaudeAccount) -> SlotProvider | None:
    from aisquare.core.agent_adapters import claude_provider  # it imports this module

    return claude_provider.provider_of(account)


def _provider_identity(provider: SlotProvider) -> ClaudeIdentity:
    """What a provider-backed slot reads as where an email would be: ``Claude Code on Kimi`` or
    ``Amazon Bedrock key`` (its provider's row), where it runs as the organisation (``Kimi
    Code · global (kimi.ai)``, ``Amazon Ergo · us-west-2 · global profile (Bedrock)``), and a
    digest of its key as the account id (two slots with one key are one login), never the
    key."""
    return ClaudeIdentity(
        email=provider.spec.identity,
        organization=provider.place_label,
        account_uuid=_provider_key_digest(provider),
    )


def _provider_key_digest(provider: SlotProvider) -> str | None:
    """A digest of the slot's key (its login's fingerprint), never the key; ``None`` with no
    key in its file."""
    from aisquare.core.agent_adapters import claude_provider

    key = claude_provider.read_key(provider)
    if key is None:
        return None
    return f"{provider.name}:" + hashlib.sha256(key.encode()).hexdigest()[:24]


# --- a stale token, refreshed quietly ----------------------------------------------------------
#
# Claude Code's, never ours: exchanging the refresh token here would rotate it under every
# session running on the account. Measured on Claude Code 2.1.314 against a fake login and a
# local endpoint that answered nothing real (the task's result has the run): `auth status`
# never refreshes; every other subcommand's startup refreshes an expired token, but
# `plugin list`, `auto-mode config` and `doctor` exit with the refresh still in flight,
# where the server may already have rotated the refresh token. `mcp get` waits for the
# answer — it reads the account's claude.ai connectors with the token — and so does
# `mcp list`, which starts every MCP server to check it; `mcp get` of a name no server can
# have (a space: `claude mcp add` refuses it) starts none. No request to the model API.
# A 401 on a token Claude Code holds unexpired is not refreshed by it outside a session;
# the read after it then catches a token another session has renewed meanwhile.

TOKEN_REFRESH_ARGS = ("mcp", "get", "aisquare token refresh")
"""Claude Code's ``refresh_args`` (``AgentAccounts``): ``claude mcp get`` of a server no one
can have (see above), what runs on a slot whose token went stale. Its exit status says
nothing; the login read again after it does."""


class ClaudeCodeAccounts:
    """Claude Code's answers to the accounts slot: the functions above, as they were."""

    agent = AGENT
    home_env = CONFIG_DIR_VAR
    extra_env: tuple[str, ...] = (TMPDIR_VAR,)
    home_paths: Mapping[str, str] = MappingProxyType({})
    plain_vars: Mapping[str, str] = PLAIN_VARS
    dir_name = "claude-accounts"
    plain_slot = DEFAULT_SLOT
    plain_label = "plain claude"
    plain_runs = True
    install_command = INSTALL_COMMAND
    network_usage = True
    legacy_slots = True
    noun = "Claude"
    relogin = "/login"
    sign_out = "inside Claude Code (/logout)"
    shares_settings = True
    keychain_login = True  # on macOS: the login Keychain's item (`stored_login`)
    plan_units: Mapping[str, float] = PLAN_UNITS
    reserves_for_person = True  # its sessions report to the status line (`asq-statusline`)

    def __init__(
        self, share_parts: tuple[SharePart, ...] = (), memory: SharedMemory | None = None
    ) -> None:
        # What it shares is its adapter's to say (``agent_adapters.claude_shared``), handed
        # in: that package imports this module.
        self.share_parts = share_parts
        self.memory = memory

    def keychain_item(self, account: ClaudeAccount) -> str | None:
        if _provider(account) is not None:
            return None  # a key file in the slot, no Keychain item (`_provider`)
        return keychain_service(account)  # hashed from the dir its launch is given

    def sign_in_args(self) -> tuple[str, ...]:
        # No non-interactive login: a first session in the slot runs Claude Code's own.
        return ()

    sign_in_steps = ""  # its TUI's own login says what to do

    def browser_sign_in_args(self) -> tuple[str, ...]:
        return ()  # one sign-in, its TUI's: `accounts add --browser` is refused for it

    browser_sign_in_hint = ""

    sign_ins: tuple[SignIn, ...] = ()

    def sign_in_for(self, name: str | None, account: ClaudeAccount | None = None) -> SignIn | None:
        return None

    opt_in = False  # every slot of it is an automatic pick's from the start
    limits_from_errors = False  # its readings are its limits
    regions: tuple[str, ...] = ()  # one sign-in, everywhere: `--region` is refused for it
    profile: SlotProfile | None = None  # its `.claude.json` names its person

    def prepare_slot(self, home: Path, region: str | None) -> None:
        return None

    def by_hand(
        self, home: Path, folder: Path, argv: Sequence[str], env: dict[str, str]
    ) -> AgentStart:
        from aisquare.core.agent_adapters.types import AgentStart

        return AgentStart(list(argv))

    def refresh_args(self) -> tuple[str, ...]:
        return TOKEN_REFRESH_ARGS

    def plain_home(self, home: Path, plain: Mapping[str, str]) -> Path:
        value = plain.get(CONFIG_DIR_VAR, "").strip()
        return paths.expand_user(Path(value)) if value else home / HOME_DIR

    def plain_in_use(self, home: Path, plain: Mapping[str, str]) -> bool:
        return False

    def config_dir(self, slot_dir: Path) -> Path:
        return slot_dir  # CLAUDE_CONFIG_DIR names the config dir itself

    def transcript_roots(self, config_dir: Path) -> tuple[Path, ...]:
        return (config_dir / "projects",)  # projects/<the folder's key>/<session id>.jsonl

    def launched_account(
        self, env: Mapping[str, str], accounts: Sequence[ClaudeAccount]
    ) -> ClaudeAccount | None:
        """By the ``.claude.json`` a ``claude`` started with ``env`` reads: inside the dir
        ``CLAUDE_CONFIG_DIR`` names, else beside ``~/.claude`` (:func:`claude_json_path`)."""
        config = env.get(CONFIG_DIR_VAR, "").strip()
        wanted = (
            paths.expand_user(Path(config)) / CLAUDE_JSON
            if config
            else home_config_dir().with_name(CLAUDE_JSON)
        )
        return next((one for one in accounts if _same_file(claude_json_path(one), wanted)), None)

    def identity(
        self, account: ClaudeAccount, *, env: Mapping[str, str] | None = None
    ) -> ClaudeIdentity | None:
        provider = _provider(account)
        if provider is not None:
            return _provider_identity(provider)
        return read_identity(claude_json_path(account, env=env))

    def signed_in(self, account: ClaudeAccount, *, fresh: bool = False) -> bool:
        provider = _provider(account)
        if provider is not None:
            return _provider_key_digest(provider) is not None
        return _claude_signed_in(account, fresh=fresh)

    def subscription(self, account: ClaudeAccount) -> str | None:
        if _provider(account) is not None:
            # No Anthropic plan: the Kimi membership's tier, as its last /usages read found it
            # (``claude_kimi.plan_label``: ``Kimi Ultra``, else ``Kimi Code``), or an Ergo
            # slot's ``pay per token``, with no request (``claude_provided.plan_label``).
            from aisquare.core.agent_adapters import claude_provided

            return claude_provided.plan_label(account)
        return subscription_label(credentials(account))

    def pays_per_use(self, account: ClaudeAccount) -> bool:
        from aisquare.core.agent_adapters import claude_provider

        provider = claude_provider.provider_of(account)
        return provider is not None and provider.spec.priced  # Amazon Ergo's, on Bedrock

    def token_state(self, account: ClaudeAccount) -> str:
        provider = _provider(account)
        if provider is not None:
            return "ok" if _provider_key_digest(provider) is not None else "missing"
        login = stored_login(account)
        return "unreadable" if login.unreadable is not None else token_state(login.credentials)

    def usage(
        self,
        account: ClaudeAccount,
        *,
        now: datetime | None,
        fetch: UsageFetch,
        fresh: bool = False,
    ) -> ClaudeUsage:
        # A provider-backed slot reads its provider's own figures (Kimi's windows, an Ergo
        # slot's spend priced from its transcripts), never Anthropic's endpoint, which it has
        # no login for (``agent_adapters.claude_provided``).
        from aisquare.core.agent_adapters import claude_provided

        provided = claude_provided.usage(account, now=now, fetch=fetch)
        if provided is not None:
            return provided
        return endpoint_usage(account, now=now, fetch=fetch, fresh=fresh)

    def limit_from_transcript(
        self, path: Path, *, now: datetime | None = None
    ) -> LimitNotice | None:
        # Claude Code reports a limit itself, through StopFailure (``parse_limit_notice``).
        return None

    def failed_turn(self, path: Path) -> FailedTurn | None:
        # And every other failed turn, through the same hook.
        return None

    def login_fingerprint(self, account: ClaudeAccount) -> str | None:
        provider = _provider(account)
        if provider is not None:
            return _provider_key_digest(provider)
        login = stored_login(account, fresh=True)
        if login.unreadable is not None:
            raise LoginUnreadable(login.unreadable, problem=login.problem)
        return login_digest(login.credentials) if login.credentials is not None else None

    trust = ClaudeFolderTrust()
    project_answers: ProjectAnswers | None = None  # it asks about a folder itself
