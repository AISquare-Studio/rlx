"""What a person says of a project's own code, for an agent that runs it and asks nobody.

An agent such as opencode starts the plugins and MCP servers a project's settings name, and has no
question of its own about it. rlx starts it without them (``AgentAdapter.held_back``) until a
person answers for the project: the app asks at their press, once a project (:func:`question`),
``rlx accounts trust`` says yes at a shell, and Settings takes an answer back
(:func:`take_back`). The answer is kept in every account of the agent, by the repository, so its
worktrees have it too (``types.ProjectAnswers``).

**The answer is a person's alone.** :func:`run_by_an_agent` asks who runs this process, and a yes
or a no from an agent's is refused (:class:`OnlyAPerson`). The command asks its question at a
terminal, and gives nothing without one, or in a window of rlx's own (:func:`in_a_window_of_rlx`).
What an agent starts goes by the answer there is, and without one it goes without the project's
code. And whoever gave a yes, the person is told of it once (:func:`yeses_not_shown`), with the
way to take it back: an agent works with their rights, so none of this holds against one that
sets out to get past it.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from aisquare.core import atomic, launch_seal, paths, procs, prompt_origin
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import tmux as tmux_core
from aisquare.core.agent_adapters import adapters
from aisquare.core.agent_adapters.types import ProjectAnswers, ProjectPart
from aisquare.core.spawn import run_agents
from aisquare.models import ClaudeAccount

FLEET_AGENT_ENV = "AISQUARE_FLEET_AGENT"
ONLY_A_PERSON = (
    "whether an agent may run a project's own code is a person's decision: rlx asks them in its "
    "app, or they run this in a terminal of their own"
)


class OnlyAPerson(ValueError):
    """An answer for a project came from an agent."""

    def __init__(self) -> None:
        super().__init__(ONLY_A_PERSON)


@dataclass(frozen=True)
class Question:
    """What a person is asked before an agent of ``agent`` starts in a project."""

    agent: str
    scope: sharing.TrustScope
    """The folder it starts in: a yes is for the settings above that one too."""
    parts: tuple[ProjectPart, ...]

    @property
    def key(self) -> str:
        """What the answer is kept under."""
        return self.scope.key


# --- who asks ------------------------------------------------------------------------------------


def run_by_an_agent(above: Callable[[], Iterator[Mapping[str, str]]] | None = None) -> bool:
    """Whether an agent runs this process: its own marks say so (``prompt_origin.origin_sender``,
    a sandboxed agent's broker), or those of a process above it do (``above``, each one's
    variables)."""
    from aisquare.services.store_broker import brokered_call

    if brokered_call() or prompt_origin.origin_sender() != prompt_origin.HUMAN:
        return True
    return any(map(_an_agents, (above or _above)()))


def _an_agents(env: Mapping[str, str]) -> bool:
    marks = (FLEET_AGENT_ENV, *(each.capabilities.process_env for each in adapters()))
    return bool(run_agents(env)) or any(env.get(mark, "").strip() for mark in marks if mark)


def _above() -> Iterator[Mapping[str, str]]:
    """The variables each process above this one was started with, where the system shows them."""
    pid, seen = os.getppid(), set[int]()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        found = procs.invocation(pid)
        if found is not None:
            yield found.env
        info = procs.inspect(pid)
        pid = info.ppid if info is not None else 0


def in_a_window_of_rlx() -> bool:
    """Whether this process's terminal is a window of rlx's, on its own tmux server or on one an
    agent was started on. ``True``, too, where such a server does not answer."""
    from aisquare.services import fleet  # it imports this module

    if sys.platform == "win32":  # it has no tmux
        return False
    try:
        here = os.ttyname(0)
    except OSError:
        return False
    asked: set[tuple[str, Path | None]] = {(fleet.settings().tmux_socket, None)}
    for _, at in launch_seal.recorded_windows():
        asked.add((at.tmux_socket, Path(at.socket_path) if at.socket_path else None))
    try:
        return any(
            here in tmux_core.asking_server(name).at(path).pane_terminals_or_raise()
            for name, path in asked
        )
    except tmux_core.TmuxUnavailable:
        return False
    except tmux_core.TmuxError:
        return True


# --- the question --------------------------------------------------------------------------------


def one_line(text: str) -> str:
    """``text`` of a project on one line: what does not print is a dot."""
    return "".join(each if each.isprintable() else "·" for each in text)


def brings(agent: str, folder: Path) -> tuple[ProjectPart, ...]:
    """What ``folder``'s project has that ``agent`` would read or run."""
    slot = _slot(agent)
    return slot.brings(sharing.trust_scope(folder)) if slot is not None else ()


def _slot(agent: str) -> ProjectAnswers | None:
    return core.kind(agent).project_answers if agent in core.account_agents() else None


def _accounts(agent: str) -> list[ClaudeAccount]:
    from aisquare.services.claude_accounts import list_accounts  # it imports this module

    return [account for account in list_accounts() if account.agent == agent]


def question(
    agent: str,
    folder: Path | sharing.TrustScope,
    account: ClaudeAccount | None,
    *,
    shared: bool = True,
) -> Question | None:
    """What to ask before ``agent`` starts in ``folder`` (a worktree still to be made: its
    ``claude_sharing.worktree_scope``): ``None`` for an agent that asks its own,
    a project that brings nothing, and one a person answered for, on any account of the agent
    (``shared``: ``[accounts] share_trust``, which a launch copies a yes by), else on
    ``account``. A record that cannot be read asks nothing: the agent goes without the code, and
    its receipt says so."""
    slot = _slot(agent)
    if slot is None:
        return None
    scope = folder if isinstance(folder, sharing.TrustScope) else sharing.trust_scope(folder)
    asked = _accounts(agent) if shared or account is None else [account]
    try:
        said = {slot.said(scope, each.config_dir) for each in asked} - {None}
        parts = slot.brings(scope) if asked and not said else ()
    except sharing.SharingError:
        return None
    return Question(agent, scope, parts) if parts else None


def answer(asked: Question, yes: bool) -> None:
    """Keep a person's answer on every account of the agent. Raises :class:`OnlyAPerson`, and
    ``SharingError`` where one of them did not take it."""
    if run_by_an_agent():
        raise OnlyAPerson
    slot = _slot(asked.agent)
    if slot is None:
        return
    for account in _accounts(asked.agent):
        if yes:
            slot.allow(account, asked.scope)
        else:
            slot.refuse(account, asked.key)
    if yes:
        yes_to_show(asked.agent, asked.key)


# --- the answers there are -----------------------------------------------------------------------


def answers(agent: str) -> dict[str, bool]:
    """Every project a person answered for, on any account of ``agent``: whether the agent runs
    its code on one of them. An account whose record cannot be read is left out."""
    trust = core.kind(agent).trust if _slot(agent) is not None else None
    found: dict[str, bool] = {}
    for account in _accounts(agent) if trust is not None else ():
        try:
            read = trust.read(account) if trust is not None else {}
        except sharing.SharingError:
            continue
        for key, yes in read.items():
            found[key] = yes or found.get(key, False)
    return dict(sorted(found.items()))


def take_back(agent: str, key: str) -> None:
    """Forget the answer for ``key`` on every account of ``agent``: its next start there goes
    without the project's code, and a person who starts one is asked again. Twice over: a launch
    may share a yes into an account that has just lost it, from one that still has it. Raises
    ``SharingError`` where one of them did not take it."""
    slot = _slot(agent)
    refused: sharing.SharingError | None = None
    for _ in range(2):
        refused = None
        for account in _accounts(agent) if slot is not None else ():
            try:
                if slot is not None:
                    slot.forget(account, key)
            except sharing.SharingError as exc:
                refused = exc  # the others lose it all the same
    if refused is not None:
        raise refused


# --- a yes, shown to the person once --------------------------------------------------------------


def _shown() -> dict[str, list[str]]:
    try:
        held = json.loads(paths.trust_shown_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    kept = held if isinstance(held, dict) else {}
    return {agent: keys for agent, keys in kept.items() if isinstance(keys, list)}


def _keep_shown(shown: dict[str, list[str]]) -> None:
    """One that cannot be kept is told again, never a failure of what was asked for."""
    with contextlib.suppress(Exception):
        paths.ensure_home()
        body = json.dumps(shown, indent=2, sort_keys=True) + "\n"
        atomic.write_replacing(paths.trust_shown_path(), body, durable=False)


def yeses_not_shown() -> list[tuple[str, str]]:
    """Every yes there is that the person has not been told of, by agent and project, wherever it
    came from: the accounts' own records are read. A yes that is gone is forgotten, so the next
    one for that project is told again."""
    shown, found = _shown(), list[tuple[str, str]]()
    still = dict(shown)
    for agent in core.account_agents():
        if _slot(agent) is None:
            continue
        yeses = [key for key, yes in answers(agent).items() if yes]
        before = shown.get(agent, [])
        if any(key not in yeses for key in before):
            still[agent] = [key for key in before if key in yeses]
        found += [(agent, key) for key in yeses if key not in before]
    if still != shown:
        _keep_shown(still)
    return found


def yes_shown(agent: str, key: str) -> None:
    """The person has been told of the yes for ``key``."""
    shown = _shown()
    if key not in shown.get(agent, []):
        _keep_shown({**shown, agent: [*shown.get(agent, []), key]})


def yes_to_show(agent: str, key: str) -> None:
    """A yes for ``key`` was just kept: the person is told, also where they knew of one before."""
    shown = _shown()
    if key in shown.get(agent, []):
        _keep_shown({**shown, agent: [each for each in shown[agent] if each != key]})
