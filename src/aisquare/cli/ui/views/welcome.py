"""The Welcome view: the guided first run, from an empty home to a running manager (ON1).

Roadmap 9.2 (docs/plans/fleet-tui.md §4.2 for where the page sits), reshaped by ON1 (0.10.4):
a one-line install ends in the running app, which asks for the first git repo to work on;
pick it, and its manager starts, in the interface the user is used to. Three step cards
under the content id ``welcome``, which stays the shell's first view and the one it goes
back to, and the first view of a home's first run even with a project listed
(``services.first_run_mark``):

1. **Pick a repo** — "Pick the first git repo to work on": the directory ``asq`` started in
   (the installer's repo) and the registered projects (``services.first_run.candidates``),
   plus a path input judged the way the Onboard view judges it. Only git repositories are
   rows: the first is the primary button, the one Tab reaches from the sidebar, which the
   card says. A folder that is no repository (the Windows folder WSL starts in, a download
   folder) is no row, even the one asq started in: the path box takes it, with its note.
   With no repository to offer, step 1 is the path box alone. Nothing is picked for the
   user: the pick starts a manager. A folder that is not listed yet is onboarded first
   (``services.onboarding.onboard``: ``init``, then ``doctor``), as ``+`` does.
2. **The coding agent** — what the manager needs, said before the pick so nothing comes
   after it as a surprise: the one the fleet launches (``first_run.probe_fleet``),
   Claude Code, or Codex where that is what is chosen or all that is installed.
   When it is missing the card names this platform's install commands (both
   agents', when neither is here), and the page looks again on every refresh tick
   while it is shown, and on *Check again*. With more than one agent installed and
   nothing more specific than the user default choosing, *Use …* saves the pick as
   the user default (``agents use``). *Sign in* opens the Accounts page with the agent's own
   sign-in already open on the account the manager will use (Claude Code's login in its
   pane, Codex's ``codex login --device-auth``: Q7), and the
   shell comes back here once a sign-in started there lands (#286): the page looks
   again and the keyboard goes to the next step (:meth:`WelcomeView.back_from_sign_in`).
   *Connect* is the doctor's own one-click fix, and "connected" is the one shared
   answer (``services.agents.claude_code_connected`` for Claude Code, aisquare's
   hooks in ``CODEX_HOME`` for Codex), asked where the manager starts and where the
   coders do. Codex runs its hooks only once they are trusted: Connect records that
   trust where Codex keeps a review's yes, and where it cannot, the user trusts them in
   ``/hooks``, which no button can do: the card says so, and step 3 says where.
3. **Manager** — the pick starts the manager, with no button of its own, as soon as
   step 2 has what it needs and tmux is usable (a pick made before then is kept, and
   starts it then), through ``services.first_run.start_on_agent`` (``start_fleet`` on step
   2's agent, no coders), which never types into an agent it starts. Its pane opens in
   place as soon as the shell lists it (M4/L3): Claude Code and Codex first ask whether to
   trust the folder, which the page says before the pick, and the user answers that there.
   The manager starts coders, testers and reviewers itself when there is work. A refused
   start says why, and *Try again* starts it again: a machine short of memory is said in
   plain words, with no setting to edit. Each agent reads as the shell's frame sees it: one
   whose window is gone, or that tmux cannot answer for (as after a reboot), is never
   called running.

**A finished step folds to one line** (Q16), which never wraps (cut short with an ellipsis
on a narrow screen): step 1's number, a ✓, the project and its folder, and *Change*; step
2's number and agent, a ✓, its version and whether it is signed in. Step 2 stays open while
it still offers a sign-in; step 3, once the manager is up, is the page's point, and keeps
its *Open the manager*.

**The sharing question waits for the manager** (Q6): the shell asks it only once a listed
project's manager is up (``first_run.fleet_is_up``), whichever page rlx opens on, and not
while this page starts a manager or waits on its trust answer, so it never covers the
manager's pane while that question is open (:meth:`WelcomeView.holds_the_sharing_ask`),
nor while the sign-in it started is open; it asks at the next page change after that.

**The page never takes the keyboard on its own.** The sidebar has it at mount,
and the app's keys depend on that; the one exception is the return from a sign-in
the user started here, which the user asked for. A finished card's buttons leave the Tab
order (they stay clickable), so Tab from the sidebar lands on the next thing to
do; and when the button the keyboard was on goes away, focus moves to the next
step's button rather than to nowhere.

Every string a project or a path puts on screen is ``Text`` or ``Content``,
never markup: a folder called ``[archive]`` reaches the screen as ``[archive]``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, Static
from textual.worker import Worker, WorkerState, get_current_worker

from aisquare.cli.ui import names
from aisquare.cli.ui.attach import NewAccountRequested, ReturnTo
from aisquare.cli.ui.sidebar import AccountsSelected, AgentSelected, short_path
from aisquare.cli.ui.theme import MARK_STYLE, MarkStatic
from aisquare.cli.ui.ticks import while_running
from aisquare.cli.ui.views.onboard import render_verdict
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import login_session
from aisquare.core.agent_adapters import adapters, get_adapter, stage_mark_of
from aisquare.core.agent_adapters.types import older_than_least, staged_label
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agents as agents_service
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import diagnostics, first_run, first_run_mark, onboarding
from aisquare.services import fleet as fleet_service
from aisquare.services.first_run import (
    Candidate,
    Candidates,
    ClaudeState,
    FleetStart,
    FleetStep,
    TmuxState,
)
from aisquare.services.onboarding import FixResult, OnboardOutcome, PathVerdict

WORKER_GROUP = "welcome"
"""Every worker the page starts; one of each name runs at a time."""
TRUST_GROUP = "welcome-trust"
"""The wait on the manager's trust answer (``trust``): a group of its own, as it may run for
as long as the human takes, and a wait for the page's work is never a wait for that."""
TRUST_WORKER = "welcome-trust"
"""Its worker's name (``worker_name("trust")``): the shell's hand-over cuts it off rather than
waiting for it (``app._cut_off_workers``), as it may wait for as long as the human takes and
writes nothing."""


def worker_name(step: str) -> str:
    """The name of the page's worker for ``step`` (``onboard``, ``connect``, ``manager``…)."""
    return f"welcome-{step}"


def agent_button(agent: str) -> str:
    """The id of step 2's *Use …* button for ``agent``."""
    return f"agent-use-{agent}"


FRAME_WAITS = 50
FRAME_WAIT_SECONDS = 0.1
"""How long step 1 waits for the shell's first frame (5 s) before reading the store itself."""

FLEET_WORK = frozenset({"manager"})
"""Step 3's workers: one start at a time."""

HOLDS_STEP_ONE = FLEET_WORK | {"onboard"}
"""The work that keeps step 1 on its folder until it lands: onboarding settles it, and a
start in flight is that folder's. A start that landed after *Choose another* was written
onto the next folder's card (review of #257)."""

MANAGER_UP = "Your manager is up."
"""The sentence step 3 ends on — stable, so a recording can wait for it."""


SHORT_OF_MEMORY = (
    "There isn't enough free memory to start your manager right now. Close an app or two, "
    "then press Try again."
)
"""Step 3's words for a start the memory floor refused (``capacity_memory``): plain, with no
setting to edit and no command, and the pick kept (SL-11)."""

MEMORY_REFUSAL = "capacity_memory"
"""``fleet.CapacityRefused.code`` for the memory floor, or memory pressure at critical."""

_NO_START = object()
"""``WelcomeView._frame_at_start`` before step 3 has started anything."""

_EMPTY_VERDICT = PathVerdict(
    text="", path=None, exists=False, is_dir=False, root=None, registered=None, is_git=False
)


# --------------------------------------------------------------------------- seams


def _probe_tmux() -> TmuxState:
    return first_run.probe_tmux()


def _probe_claude(sign_in: bool, root: Path | None) -> ClaudeState:
    return first_run.probe_fleet(sign_in=sign_in, cwd=root)


def _probe_gh() -> bool:
    return first_run.gh_found()


def _find_candidates(listed: list[ProjectInfo] | None) -> Candidates:
    """Step 1's folders, from the shell's frame when there is one — never from a racing store open.

    On a machine that has never run aisquare, the shell's first refresh is what
    creates the store. A worker opening it at that same moment found the file
    still empty and reported it truncated (measured: 5 runs in 6 on a fresh
    home), so the page asks the frame the shell already read. The frame is also
    the shell's idea of "listed", which #240 narrows (it leaves the captain's
    home out). With no frame (a page hosted alone), the store is read.
    """
    if listed is None:
        return first_run.candidates()
    known = {project.id: project for project in listed}
    return first_run.candidates(
        projects=lambda: list(listed),
        validate=lambda text: first_run.validate_path(text, lookup=known.get),
    )


def _validate(text: str) -> PathVerdict:
    return first_run.validate_path(text)


def _onboard(path: Path, on_line: Callable[[str], None]) -> OnboardOutcome:
    return onboarding.onboard(path, on_line=on_line)


def _stored_project(project_id: str) -> ProjectInfo | None:
    with store_session() as store:
        return store.get_project(project_id)


def _connect(state: ClaudeState | None) -> FixResult:
    return first_run.connect(state=state)


def _sign_in(state: ClaudeState) -> int:
    return first_run.sign_in_slot(state)


def _choose(agent: str) -> None:
    first_run.choose_agent(agent)


def _start(project: ProjectInfo, manager: bool, coders: int) -> FleetStart:
    started = first_run.start_on_agent(project, manager=manager, coders=coders)
    if started.manager is not None:
        # The home's first run is over once its first manager runs (ON1): the next start goes
        # home. Best effort: the app's own start ends it too, on the agent row this left.
        with contextlib.suppress(Exception), store_session() as store:
            first_run_mark.end_first_run(store)
    return started


def _trust(manager: FleetAgent, cancelled: Callable[[], bool]) -> bool:
    return first_run.wait_for_trust(manager, cancelled=cancelled)


def _over_ssh() -> bool:
    return bool(login_session.remote_session())


@dataclass(frozen=True)
class Seams:
    """What the page asks of the machine and does to it — the services, unless a test says not."""

    tmux: Callable[[], TmuxState] = _probe_tmux
    claude: Callable[[bool, Path | None], ClaudeState] = _probe_claude
    """Step 2's agent, whichever it is. Called with ``sign_in`` (whether to read the login
    too; the periodic look does not) and the folder step 3 starts in: the chosen
    project's root, ``None`` before one is chosen, which asks about the folder asq
    started in."""
    gh: Callable[[], bool] = _probe_gh
    candidates: Callable[[list[ProjectInfo] | None], Candidates] = _find_candidates
    """Called with the shell frame's projects, or ``None`` when the page has no shell."""
    validate: Callable[[str], PathVerdict] = _validate
    onboard: Callable[[Path, Callable[[str], None]], OnboardOutcome] = _onboard
    project: Callable[[str], ProjectInfo | None] = _stored_project
    connect: Callable[[ClaudeState | None], FixResult] = _connect
    """Connect for the agent step 2 shows (its last look's state)."""
    sign_in: Callable[[ClaudeState], int] = _sign_in
    """The slot whose sign-in the Accounts page opens, for an agent it opens one for."""
    choose: Callable[[str], None] = _choose
    """Save an agent as the user default (``agents use``)."""
    start: Callable[[ProjectInfo, bool, int], FleetStart] = _start
    trust: Callable[[FleetAgent, Callable[[], bool]], bool] = _trust
    """Whether the manager answered its folder-trust question before the wait ended
    (``first_run.wait_for_trust``). Called off the UI thread with the started manager and
    whether the page's worker was cancelled; it writes nothing and starts nothing: the wait
    only keeps the shell's sharing question off the manager's pane meanwhile."""
    over_ssh: Callable[[], bool] = _over_ssh
    """Whether this process runs in a macOS SSH login (``core.login_session``): an agent whose
    login is in the Keychain starts from there only once rlx has started one at the Mac."""
    platform: str = sys.platform


DEFAULT_SEAMS = Seams()
"""What a ``WelcomeView`` built without ``seams`` uses — the shell builds it that way."""


# --------------------------------------------------------------------------- the words


def candidate_detail(candidate: Candidate) -> Text:
    """The dim line beside a candidate's button: where it is and what it is."""
    text = Text(short_path(candidate.root), style="dim")
    if candidate.here:
        text.append(" · this folder", style="dim")
    text.append(" · git" if candidate.is_git else " · not a git repository", style="dim")
    if candidate.project is not None:
        text.append(" · listed", style="dim")
    return text


def none_installed(claude: ClaudeState | None) -> bool:
    """No agent is installed and nothing chose one: step 2 offers every agent's install."""
    return claude is not None and claude.choosable and not claude.installed and not claude.found


def step_two_name(claude: ClaudeState | None) -> str:
    """What step 2 is about: the agent's name, or "a coding agent" while none is installed."""
    if claude is None or none_installed(claude):
        return "a coding agent"
    return claude.label


TMUX_INSTALL_PAGE = diagnostics.TMUX_INSTALL_PAGE
"""tmux's own install page, which step 3 links where tmux is missing (R13, ruled Q1)."""


def _page(text: Text, agent: str, indent: str) -> None:
    """The agent's own install page (``AgentAdapter.install_page``): asq links it, and names
    no command to type (R13, ruled Q1). The shell's ``first_run.install_routes`` keep them."""
    text.append(f"\n{indent}")
    text.append(get_adapter(agent).install_page, style="bold")


def _install_text(text: Text, claude: ClaudeState, platform: str) -> None:
    """How to install the agent step 2 wants — every agent's way, when none is here."""
    text.append("✗ ", style="red")
    if not claude.native:
        # Where the binary came from, in the app's words (#701's): no "config", no binding (#83).
        chosen = fleet_service._CHOSEN_IN_APP.get(claude.source, f"set by: {claude.source}")
        text.append(f"The fleet starts {claude.wanted} ({chosen}), ")
        text.append("and it is not on your PATH.")
        return
    if none_installed(claude):
        every = list(adapters())
        *most, last = (staged_label(adapter) for adapter in every)
        names = f"{', '.join(most)} or {last}"
        if platform == "win32":
            text.append(
                f"No coding agent is installed. The fleet runs inside WSL2; install {names}"
            )
            text.append(" there, as its install page says:")
        else:
            text.append(f"No coding agent is installed. Install {names}, as its page says:")
        for adapter in every:
            text.append(f"\n  {staged_label(adapter)}:")
            _page(text, adapter.id, "    ")
        text.append(
            "\nThis page notices it within a few seconds; with more than one installed, it "
            "asks which the fleet uses.",
            style="dim",
        )
        return
    if platform == "win32":
        text.append(
            f"{claude.label} is not installed. The fleet runs inside WSL2; install it there, "
            "as its install page says:"
        )
    else:
        text.append(f"{claude.label} is not installed. Install it as its page says:")
    _page(text, claude.agent, "    ")
    text.append("\nThis page notices it within a few seconds.", style="dim")


def _sign_in_opens(claude: ClaudeState) -> str:
    """What step 2's *Sign in* opens for its agent: its own sign-in, open on the Accounts page
    (Codex's ``codex login --device-auth``; Claude Code's login, in its pane: Q7). On the
    plain login, a named home says it is the whole computer's (``shared_login_note``, #90)."""
    plain = claude.account_slot in (None, accounts_core.kind(claude.agent).plain_slot)
    account = accounts_core.default_account(agent=claude.agent) if plain else None
    shared = accounts_service.shared_login_note(account) if account is not None else ""
    return f"Sign in opens {get_adapter(claude.agent).label}'s sign-in on the Accounts page{shared}"


def _other_agent_text(text: Text, claude: ClaudeState) -> Text:
    """Step 2's body for an agent other than Claude Code (Codex): the same four facts —
    installed, signed in, connected, trusted — read the way that agent keeps them."""
    name = claude.label
    text.append("✓ ", style="green")
    shown = name if claude.native else claude.wanted
    text.append(f"{shown} {claude.version}" if claude.version else shown)
    text.append(f" · {claude.binary}", style="dim")
    elsewhere = agent_core.only_in_wsl(claude.agent)
    if elsewhere is not None:
        text.append("\n· ", style="yellow")
        text.append(elsewhere)
        return text
    adapter = get_adapter(claude.agent)
    if older_than_least(adapter.capabilities, claude.version):
        # The doctor's `<agent>-version` row, in asq's words: its page, no command (R13).
        text.append("\n· ", style="yellow")
        text.append(f"{claude.version} is older than {adapter.capabilities.least_version}, ")
        text.append(
            f"the oldest rlx drives — upgrade {name} as {adapter.install_page} says",
            style="dim",
        )
    who = f" ({claude.account})" if claude.account else ""
    if claude.needs_account:
        text.append("\n✗ ", style="red")
        text.append("no account yet — ")
        text.append(
            f"rlx starts no agent on {accounts_core.kind(claude.agent).plain_label}. Sign in "
            "makes an account of its own on the Accounts page",
            style="dim",
        )
    elif claude.signed_in is True:
        text.append("\n✓ ", style="green")
        text.append("signed in")
        text.append(who, style="dim")
    elif claude.signed_in is False:
        text.append("\n· ", style="yellow")
        text.append(f"not signed in{who} — ")
        text.append(f"{_sign_in_opens(claude)}; {name} also asks when it first starts", style="dim")
    # In full, as this platform spells it, like the binary above and a hooks-off file: a
    # short_path under the user's folder read ~/AppData/... on Windows, which neither cmd
    # nor Explorer takes.
    where = f" in {claude.home}" if claude.home is not None else ""
    if claude.connected and not adapter.capabilities.hooks:
        text.append("\n✓ ", style="green")
        text.append("nothing to connect — each agent rlx starts on it gets its instructions")
    elif claude.connected:
        text.append("\n✓ ", style="green")
        text.append("connected — the manager gets its instructions through rlx's hooks")
        text.append(where, style="dim")
        if claude.trust_pending:
            text.append("\n· ", style="yellow")
            text.append(f"{name} runs rlx's hooks once you trust them — ")
            text.append(
                "type /hooks in the manager's pane (step 3) and trust them; it asks once, and "
                "again after an upgrade rewrites them",
                style="dim",
            )
    elif claude.switch is not None:
        text.append("\n✗ ", style="red")
        text.append(f"hooks are switched off ({claude.switch}) — ")
        text.append(
            "Connect cannot change that. Remove it; this page notices within a few seconds."
        )
    elif claude.other_home:
        _other_home_text(text, claude)
    elif claude.refused is not None:
        text.append("\n✗ ", style="red")
        text.append(f"rlx's hooks cannot be written: {claude.refused} — ")
        text.append("Connect cannot change that.")
    else:
        text.append("\n✗ ", style="red")
        text.append(f"not connected — Connect installs rlx's hooks{where}, which bring ")
        text.append("the manager its instructions")
    if claude.problem:
        text.append(f"\n{claude.problem}", style="dim")
    return text


def _other_home_text(text: Text, claude: ClaudeState) -> None:
    """Step 2's line for a config dir another rlx home's hooks are in (RB2): whose, as the
    doctor says it, and this home's own way to an account; no Connect is offered."""
    text.append("\n✗ ", style="red")
    text.append(f"{claude.refused}.")
    said = "; or ".join(claude.refused_remedies)
    if said:
        text.append(f" {said[:1].upper()}{said[1:]}.")


def choice_text(claude: ClaudeState | None) -> Text:
    """The line above step 2's *Use …* buttons: which agents are here, and what a pick does."""
    text = Text()
    others = claude.others if claude is not None else ()
    if claude is None or not others:
        return text
    labels = [first_run.agent_label(agent) for agent in claude.installed]
    if claude.chosen_by == "default" and len(labels) > 1:
        text.append(f"{' and '.join(labels)} are both installed. ")
        text.append(
            f"The fleet uses {claude.label} until you pick one; the pick becomes your default.",
            style="dim",
        )
    else:
        names = " and ".join(first_run.agent_label(agent) for agent in others)
        text.append(f"{names} {'is' if len(others) == 1 else 'are'} installed too. ")
        text.append(
            f"Your default is {claude.label}; a pick here changes it.",
            style="dim",
        )
    return text


def claude_text(claude: ClaudeState | None, *, platform: str) -> Text:
    """Step 2's body: the agent, its sign-in and its hooks — or how to install it."""
    text = Text()
    if claude is None:
        text.append("Looking for your coding agent…", style="dim")
        return text
    if not claude.found:
        _install_text(text, claude, platform)
        if claude.problem:
            text.append(f"\n{claude.problem}", style="dim")
        return text
    if not get_adapter(claude.agent).capabilities.own_doctor_check:
        return _other_agent_text(text, claude)
    text.append("✓ ", style="green")
    name = claude.label if claude.native else claude.wanted
    text.append(f"{name} {claude.version}" if claude.version else name)
    text.append(f" · {claude.binary}", style="dim")
    if claude.signed_in is True:
        text.append("\n✓ ", style="green")
        text.append("signed in")
    elif claude.signed_in is False:
        text.append("\n· ", style="yellow")
        text.append("not signed in — ")
        text.append(
            f"{_sign_in_opens(claude)}; {name} also asks when it first starts",
            style="dim",
        )
    if claude.connected:
        text.append("\n✓ ", style="green")
        text.append("connected — the manager gets its instructions through rlx's hooks")
    elif claude.hooks_off is not None:
        text.append("\n✗ ", style="red")
        text.append(f'hooks are switched off ("disableAllHooks": true in {claude.hooks_off}) — ')
        text.append(
            "Connect cannot change that. Remove it; this page notices within a few seconds."
        )
    elif claude.other_home:
        _other_home_text(text, claude)
    elif claude.refused is not None:
        text.append("\n✗ ", style="red")
        text.append(f"rlx's hooks cannot be written: {claude.refused} — ")
        text.append("Connect cannot change that.")
        # The doctor's remedies, as it words them, with nothing after the last: it can end in
        # a command, and a period there named another directory (review of #257).
        said = "; or ".join(claude.refused_remedies)
        if said:
            text.append(f" {said[:1].upper()}{said[1:]}")
    elif claude.manager_only:
        text.append("\n✗ ", style="red")
        # True either way: a repository that commits .claude/settings.json gives every
        # worktree the plugin; one that does not gives them none.
        text.append("the coders may run without rlx — the aisquare plugin is enabled in ")
        text.append("the project folder's .claude settings, and a coder's git worktree loads it ")
        text.append("only where its own .claude/settings.json enables it. Connect installs ")
        text.append("rlx's hooks, which run in every folder")
    else:
        text.append("\n✗ ", style="red")
        text.append("not connected — Connect installs rlx's hooks, which bring the manager ")
        text.append("its instructions")
    if claude.problem:
        text.append(f"\n{claude.problem}", style="dim")
    return text


def step_two_summary(claude: ClaudeState) -> str:
    """Step 2 folded to its title line (Q16): what is settled about the agent, short enough
    for one line at 80 columns. Connected is what its ✓ says (``ClaudeState.ready``)."""
    parts = [claude.version or "installed"]
    if claude.signed_in is True:
        parts.append("signed in")
    return " · ".join(parts)


def step_line(step: FleetStep) -> Text:
    """One agent of step 3: ✓ started or running, ✗ refused with the reason."""
    text = Text()
    if step.outcome == "refused" and step.code == MEMORY_REFUSAL:
        # Plain words, no setting and no command (SL-11): the pick stays, Try again is here.
        text.append("✗ ", style="red")
        text.append(SHORT_OF_MEMORY)
        return text
    if step.outcome == "refused":
        text.append("✗ ", style="red")
        text.append(f"{step.label}: {step.detail}")
    else:
        text.append("✓ ", style="green")
        called = names.shown_as(step.agent) if step.agent is not None else step.label
        text.append(f"{called} — {'started' if step.outcome == 'started' else 'running'}")
    for note in step.notes:
        text.append(f"\n    note: {note}", style="dim")
    return text


def state_line(label: str, state: str, detail: str | None) -> Text:
    """One agent of step 3 that the shell's frame does not see running, as the frame says.

    ``unknown`` is no verdict (tmux could not be asked, as after a reboot), so it gets
    the sidebar's dim ``·``; a ``lost`` agent (its window is gone) or an ``exited`` one gets ``✗``.
    """
    text = Text()
    if state == "unknown":
        text.append("· ", style="dim")
        text.append(f"{label} — state unknown")
    else:
        text.append("✗ ", style="red")
        text.append(f"{label} — {state}")
    if detail:
        text.append(f" ({detail})", style="dim")
    return text


@dataclass(frozen=True)
class _Live:
    """An agent of the chosen project whose row has not ended, and what the frame says of it."""

    agent: FleetAgent
    state: str | None = None
    """The shell frame's state (``models.FleetAgentState``); ``None`` for an agent this page
    started that no frame has read yet, which its start stands in for."""
    detail: str | None = None

    @property
    def counts_as_running(self) -> bool:
        """Seen there by the listing (``first_run.RUNNING``), or just started by this page."""
        return self.state is None or self.state in first_run.RUNNING


class CandidateRow(Button):
    """Step 1's row button, the pick of one repository. Each listing replaces the rows, and a new
    row takes the keyboard only once it is mounted, so it says when it is in (:class:`Arrived`):
    a hand-off owed to it meanwhile is given then (:meth:`WelcomeView._hand_off`, WR1)."""

    class Arrived(Message):
        """The row is mounted and can take the keyboard."""

        def __init__(self, row: CandidateRow) -> None:
            self.row = row
            super().__init__()

    arrived = False
    """Whether the page has heard :class:`Arrived` from this row."""

    def on_mount(self) -> None:
        self.post_message(self.Arrived(self))


@dataclass(frozen=True)
class _Owed:
    """A hand-off waiting for step 1's row to mount: Tab's first stop would be the path box."""

    since: Widget | None
    """What had the keyboard when it was owed. A move since then is the person's, or a pick's,
    and the hand-off is dropped rather than take the keyboard back."""
    row: str | None
    """The row it goes to (its index), else the first."""


# --------------------------------------------------------------------------- the page


class WelcomeView(VerticalScroll):
    """Three step cards from an empty home to a running manager: the agent, the pick, the
    manager the pick starts."""

    can_focus = False
    """The page scrolls to whichever button has focus; it never holds the keyboard itself."""

    DEFAULT_CSS = """
    WelcomeView { padding: 1 2; height: 1fr; }
    WelcomeView .card { height: auto; border: round $primary; padding: 0 1; margin: 1 0 0 0; }
    WelcomeView .card.-done { border: round $success; }
    WelcomeView .card.-waiting { border: round $panel-lighten-2; }
    WelcomeView .card-title { text-style: bold; }
    WelcomeView .card-head { height: auto; }
    WelcomeView .card-head .card-title { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    WelcomeView .card-title.-folded { text-wrap: nowrap; text-overflow: ellipsis; }
    WelcomeView .card-head Button { margin: 0 0 0 1; width: auto; min-width: 0; }
    WelcomeView #project-candidates { height: auto; }
    WelcomeView .row { height: auto; }
    WelcomeView .candidate { height: auto; }
    WelcomeView .candidate Static { width: 1fr; padding: 1 0 0 1; }
    WelcomeView Button { margin: 0 1 0 0; }
    WelcomeView #welcome-path { width: 1fr; }
    WelcomeView #welcome-keys { margin: 1 0 0 0; }
    """

    class Progress(Message):
        """The page added a project or started an agent: the shell re-reads its frame now."""

        def __init__(self, project_id: str | None) -> None:
            self.project_id = project_id
            super().__init__()

    class Connected(Message):
        """Connect, the doctor's own fix, installed the hooks: the shell's report on them is old."""

    class Chosen(Message):
        """Step 1 is on this project (``None``: none yet), said on each change and each return
        to the page: while the page is shown, the shell's Doctor answers for it, as step 2 does."""

        def __init__(self, project_id: str | None) -> None:
            self.project_id = project_id
            super().__init__()

    BUTTONS: ClassVar[frozenset[str]] = frozenset(
        {
            "welcome-change",
            "welcome-path-use",
            "claude-check",
            "claude-sign-in",
            "claude-connect",
            "fleet-manager",
            "fleet-open",
        }
    )

    def __init__(
        self,
        *,
        escape_key: str = "f12",
        seams: Seams | None = None,
        recheck_seconds: float | None = None,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.escape_key = escape_key
        self.seams = seams if seams is not None else DEFAULT_SEAMS
        self.recheck_seconds = recheck_seconds
        """How often the page looks again while it is shown; ``None`` = the app's refresh."""
        self.tmux: TmuxState | None = None
        self.claude: ClaudeState | None = None
        self._claude_root: Path | None = None
        """The folder :attr:`claude` was asked about: a chosen project's root, or ``None``
        for the folder asq started in."""
        self.gh = True
        self.candidates: Candidates | None = None
        self.verdict: PathVerdict = _EMPTY_VERDICT
        self._typed = ""
        """What the path box holds now; :attr:`verdict` is for it once its judgement lands."""
        self._use_owed = False
        """Enter was pressed while the box's text was still being judged."""
        self.project: ProjectInfo | None = None
        """The project step 1 settled on; step 3's agents start in it."""
        self._picked = False
        """The user acted in step 1 (*Change*, or a folder)."""
        self._start_owed = False
        """The user picked a repo, and its manager starts as soon as step 2 has what it
        needs and tmux is usable (:meth:`_start_if_owed`). A refused start ends it: *Try
        again* is the user's."""
        self.over_ssh = False
        """This asq runs in a macOS SSH login (the last full look's answer)."""
        self.busy: set[str] = set()
        """The workers in flight, by step: ``onboard``, ``connect``, ``manager``, ``trust``.
        Steps 1 and 2 work side by side; a press waits only on its own step's work."""
        self.project_note: Text | None = None
        """Step 1's progress or refusal line."""
        self.connect_error: str | None = None
        self.agent_error: str | None = None
        """Why a *Use …* pick or a *Sign in* could not be done."""
        self.steps: dict[str, FleetStep] = {}
        """Per label, what the last start said about the chosen project's agents."""
        self._frame_at_start: object = _NO_START
        """The shell's frame when ``steps`` was last written. The shell reads its store and
        sets a new frame object on the UI thread, so any other frame was read after the
        start and is the whole answer. Identity, not wall-clock time: a clock that stepped
        back (DST, NTP) kept every frame "older" than the start for up to an hour, and a
        coder stopped elsewhere read as running (review of #257)."""
        self.fleet_error: str | None = None
        self.opened: str | None = None
        """The manager whose pane the page last opened."""
        self._open_owed: FleetAgent | None = None
        """The manager the pick just started, whose pane opens in place once the shell's
        frame lists it (M4/L3): asked before then, the shell says it is no longer listed."""
        self._trust_for: str | None = None
        """The project whose manager's trust answer the page waits on (``trust`` in
        :attr:`busy`): meanwhile the sharing question is held back."""
        self._trust_worker: Worker[Any] | None = None
        """That wait's worker: the one whose end counts. One it superseded is cancelled, and
        its end ignored (:meth:`_wait_for_trust`)."""
        self._shown = False
        self._full_owed = False
        """A full look was asked for while another look ran: it starts when that one lands."""
        self._found_ids: frozenset[str] | None = None
        """The shell frame's project ids when step 1 was last listed."""
        self._keyboard = False
        """Whether the keyboard was on this page at the last paint (see :meth:`paint`)."""
        self._back_owed = False
        """A sign-in started from step 2 landed: the next full look hands the keyboard on."""
        self._hand_to_next = False
        """That look landed: the next paint gives the keyboard to the next step."""
        self._rows: tuple[CandidateRow, ...] = ()
        """Step 1's current rows, the last listing's, in order (mounted or still mounting)."""
        self._owed: _Owed | None = None
        """A hand-off waiting for one of :attr:`_rows` to mount (:meth:`_hand_off`)."""

    # ------------------------------------------------------------------ layout

    def compose(self) -> ComposeResult:
        yield MarkStatic(self._intro, id="welcome-intro")
        with Vertical(id="step-project", classes="card"):
            with Horizontal(id="project-head", classes="card-head"):
                yield Static(id="project-title", classes="card-title")
                yield Button("Change", id="welcome-change", compact=True)
            yield Static(id="project-status")
            yield Vertical(id="project-candidates")
            with Horizontal(id="project-other", classes="row"):
                yield Input(placeholder="or type a folder: ~/Code/your-repo", id="welcome-path")
                yield Button("Use this folder", id="welcome-path-use", disabled=True)
            yield Static(id="welcome-path-verdict")
        with Vertical(id="step-claude", classes="card"):
            yield Static(id="claude-title", classes="card-title")
            yield Static(id="claude-status")
            yield Static(id="agent-choice-note")
            with Horizontal(id="agent-choice", classes="row"):
                for adapter in adapters():
                    yield Button(
                        f"Use {staged_label(adapter)}",
                        id=agent_button(adapter.id),
                        name=adapter.id,
                        classes="use-agent",
                    )
            with Horizontal(id="claude-actions", classes="row"):
                yield Button("Connect", id="claude-connect", variant="primary")
                yield Button("Sign in", id="claude-sign-in")
                yield Button("Check again", id="claude-check")
        with Vertical(id="step-fleet", classes="card"):
            yield Static(id="fleet-title", classes="card-title")
            yield Static(id="fleet-status")
            with Horizontal(id="fleet-actions", classes="row"):
                yield Button("Try again", id="fleet-manager", variant="primary")
                yield Button(f"Open {names.the('manager')}", id="fleet-open", variant="primary")
        yield Static(self._keys(), id="welcome-keys")

    def _intro(self, dim: str | None = None) -> Content:
        # The heading is the product mark, in the theme's mark colour on either side; the rest
        # fades with the page (``dim``, cli/ui/theme.py's MarkStatic).
        return Content.assemble(
            ("rlx\n", f"bold {MARK_STYLE}"),
            (
                "Every project, its manager and the agents it spawns — each a real session, "
                "surfaced here. Pick a git repo, and its manager starts:",
                dim or "",
            ),
        )

    def _keys(self) -> Text:
        return Text(
            f"{self.escape_key.upper()} hands focus back to the sidebar from an agent pane"
            " · + adds a project · w comes back here · t themes · r refresh · ? help · q quits",
            style="dim",
        )

    def on_mount(self) -> None:
        names.follow(self, self.paint)
        self.paint()
        self.look(full=True)
        self.find_candidates()
        seconds = self.recheck_seconds
        if seconds is None:
            seconds = float(getattr(self.app, "refresh_seconds", 2.0))
        if seconds > 0:
            self.set_interval(seconds, self._tick)

    def on_show(self) -> None:
        """Back on screen (``w``, or a stop that returns here): the machine may have changed.

        The first Show is the page's first display, whose look ``on_mount`` started.
        """
        if self._shown:
            self.look(full=True)
            self.find_candidates()
        self._shown = True
        self.tell_chosen()
        self.paint()

    def tell_chosen(self) -> None:
        """Tell the shell which project step 1 is on (:class:`Chosen`).

        The page says it as it is shown, from :meth:`on_show`; the shell asks for it too
        when it switches back here (``FleetApp.action_welcome``), since a page hidden and
        shown again before the screen's next layout pass is sent no ``Show``.
        """
        self.post_message(self.Chosen(self.project.id if self.project is not None else None))

    # ------------------------------------------------------------------ workers

    def _run(self, name: str, work: Callable[[], object]) -> Worker[Any]:
        group = TRUST_GROUP if name == "trust" else WORKER_GROUP
        return self.run_worker(
            work, name=worker_name(name), group=group, thread=True, exit_on_error=False
        )

    def _in_flight(self, name: str) -> bool:
        return any(
            worker.name == worker_name(name) and not worker.is_finished for worker in self.workers
        )

    def look(self, *, full: bool) -> None:
        """Probe the machine off the UI thread.

        ``full`` reads everything, the sign-in included. The periodic look reads
        only what is not ready yet: Claude Code, tmux, gh. A full look asked for
        while another look runs is owed, and starts when that one lands, so
        *Check again*, a finished Connect and a return to the page are never lost.
        """
        if self._in_flight("look"):
            self._full_owed = self._full_owed or full
            return
        seams = self.seams
        root = self.project.root if self.project is not None else None
        claude_due = (
            full or self.claude is None or not self.claude.ready or root != self._claude_root
        )
        tmux_due = full or self.tmux is None or not self.tmux.ok
        gh_due = full or not self.gh

        def probe() -> tuple[
            TmuxState | None, ClaudeState | None, bool | None, Path | None, bool | None
        ]:
            return (
                seams.tmux() if tmux_due else None,
                seams.claude(full, root) if claude_due else None,
                seams.gh() if gh_due else None,
                root,
                seams.over_ssh() if full else None,
            )

        self._run("look", probe)

    def _not_ready(self) -> bool:
        claude, tmux, project = self.claude, self.tmux, self.project
        return (
            claude is None
            or not claude.ready
            or (project is not None and project.root != self._claude_root)
            or (tmux is not None and not tmux.ok)
            or not self.gh
        )

    @while_running
    def _tick(self) -> None:
        """While shown: look again at what is not ready, list step 1 again when the shell's
        frame lists other projects, and repaint step 3 from the frame."""
        if not self.display:
            return
        if self._not_ready():
            self.look(full=False)
        stale = self.project is None and self._frame_ids() != self._found_ids
        if stale and not self._in_flight("candidates"):
            self.find_candidates()
        self._start_if_owed()
        self.paint()

    def _frame_ids(self) -> frozenset[str] | None:
        listed = _frame_projects(self.app)
        return frozenset(project.id for project in listed) if listed is not None else None

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        worker = event.worker
        if worker.group not in (WORKER_GROUP, TRUST_GROUP):
            return
        event.stop()
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        name = (worker.name or "").removeprefix(worker_name(""))
        if name == "trust" and worker is not self._trust_worker:
            return  # a wait superseded by a later one (``_wait_for_trust``): that one is busy
        self.busy.discard(name)
        if event.state is WorkerState.CANCELLED:
            return
        result: Any = worker.result if event.state is WorkerState.SUCCESS else None
        error = worker.error if event.state is WorkerState.ERROR else None
        if name == "look":
            self._looked(result)
        elif name == "candidates":
            self._found(result, error)
        elif name == "validate":
            self._judged(result, error)
        elif name == "onboard":
            self._onboarded(result, error)
        elif name == "connect":
            self._connected(result, error)
        elif name == "choose":
            self._chose(error)
        elif name == "sign-in":
            self._sign_in_ready(result, error)
        elif name == "manager":
            self._started(result, error)
        elif name == "trust":
            self._trusted(result, error)
        self._start_if_owed()
        self.paint()

    def _looked(self, result: Any) -> None:
        # Not a tuple: a probe crashed (they never raise), and the card keeps what it had.
        if isinstance(result, tuple):
            tmux, claude, gh, root, ssh = result
            if isinstance(ssh, bool):
                self.over_ssh = ssh
            if isinstance(tmux, TmuxState):
                self.tmux = tmux
            if isinstance(claude, ClaudeState):
                last = self.claude
                if (
                    claude.signed_in is None
                    and last is not None
                    and claude.found
                    and claude.agent == last.agent
                ):
                    # The periodic look leaves the login out: keep the last answer (for the
                    # same agent: a pick since then is another agent's login).
                    claude = dataclasses.replace(
                        claude,
                        signed_in=last.signed_in,
                        account=last.account,
                        account_slot=last.account_slot,
                    )
                self.claude = claude
                self._claude_root = root
                if claude.connected:
                    self.connect_error = None  # connected since, by this page or another way
            if isinstance(gh, bool):
                self.gh = gh
        if self._full_owed:
            self._full_owed = False
            self.look(full=True)
            return
        if self._back_owed:
            self._back_owed = False
            self._hand_to_next = True
        if isinstance(result, tuple):
            self._follow_project()

    def back_from_sign_in(self) -> None:
        """A sign-in step 2's *Sign in* started has landed (the shell's return-to, #286).

        The login is read again, with everything else, and once that look lands the
        keyboard goes to the next thing to do: step 3's button when the sign-in was what
        it waited on. Asked by the shell after it has shown this page again.
        """
        self._back_owed = True
        self.look(full=True)

    def _follow_project(self) -> None:
        """Ask step 2 again when its answer was for another folder than the chosen project's.

        The fleet starts in the chosen project's root, and a project- or local-scope
        plugin makes "connected?" a question about that folder, not the one asq started
        in (review of #257). A look in flight is caught up when it lands.
        """
        if self.project is not None and self.project.root != self._claude_root:
            self.look(full=False)

    def find_candidates(self) -> None:
        """List step 1's folders off the UI thread, once the shell has read its first frame.

        The page mounts before the shell's first refresh, so the worker waits for
        that frame (at most ``FRAME_WAITS`` times ``FRAME_WAIT_SECONDS``) rather
        than opening the store beside it. A shell that could not read its store
        has no frame to wait for (``FleetApp.store_error``), and then the store is
        asked directly, which says why. The wait is in the worker, where a
        settling test waits for it too.
        """
        app = self.app
        shell = hasattr(app, "snapshot")
        seams = self.seams

        def find() -> tuple[frozenset[str] | None, Candidates | Exception]:
            listed = _frame_projects(app)
            waits = 0
            while shell and listed is None and waits < FRAME_WAITS and _frame_coming(app):
                _nap(FRAME_WAIT_SECONDS)
                waits += 1
                listed = _frame_projects(app)
            # The frame this list is made from goes with it (see `_found`).
            read = frozenset(project.id for project in listed) if listed is not None else None
            try:
                return read, seams.candidates(listed)
            except Exception as exc:  # step 1 says why, as for any read that failed
                return read, exc

        self._run("candidates", find)

    def _found(self, result: Any, error: BaseException | None) -> None:
        # The ids of the frame the list was made from, not of the one current when it
        # lands: a frame that changed during the read was recorded as listed, so no tick
        # listed step 1 again, and a folder just onboarded stayed missing (review of #257).
        if isinstance(result, tuple):
            self._found_ids, result = result
        else:
            self._found_ids = self._frame_ids()
        if isinstance(result, Candidates):
            # Only git repositories are rows (ON1): a row is what Tab reaches and Enter
            # starts a manager in, so a folder that is no repository, the one asq started in
            # too, is left to the path box, which takes it with its note.
            repos = tuple(candidate for candidate in result.items if candidate.is_git)
            self.candidates = dataclasses.replace(result, items=repos)
        else:
            failure = result if isinstance(result, BaseException) else error
            self.candidates = Candidates(items=(), store_error=_reason(failure))
        # Nothing is picked for the user (ON1): the pick starts a manager, so the folder asq
        # started in, the installer's repo, is offered first when it is one, and a press
        # picks it.
        self._show_candidates()

    # ------------------------------------------------------------------ step 1

    def _show_candidates(self) -> None:
        holder = self.query_one("#project-candidates", Vertical)
        # The screen's focus, not the row's ``has_focus``: that is set only once the row has
        # handled its Focus event, and a listing that lands between the two read it False. Its
        # row then went with the old ones and Textual handed the keyboard to the sidebar.
        focused = self.screen.focused
        keyed = next((b.name for b in self._rows if b is focused), None)
        holder.remove_children()  # Textual's prune moves a keyboard on a row elsewhere, at once
        items = self.candidates.items if self.candidates is not None else ()
        # Every row is a git repository (`_found`), and the first is the one to press.
        buttons = tuple(
            CandidateRow(
                Content(f"Use {candidate.name}"),
                name=str(index),
                classes="use-candidate",
                variant="primary" if index == 0 else "default",
            )
            for index, candidate in enumerate(items)
        )
        self._rows = buttons
        if buttons:
            holder.mount_all(
                Horizontal(button, Static(candidate_detail(candidate)), classes="candidate")
                for button, candidate in zip(buttons, items, strict=True)
            )
        if keyed is not None:
            # The row the keyboard was on went with the old ones: since ON1 a row is the next
            # thing to do (back from a sign-in, the return's own listing replaced the row just
            # handed it). Its new row takes it back once mounted, from where the prune put it.
            self._owed = None
            self._hand_off(keyed)
        elif self._owed is not None and not buttons:
            # Owed to a row this listing no longer has: the next thing to do takes it now.
            self._settle_owed()

    def _row_for(self, name: str | None) -> CandidateRow | None:
        """Step 1's row ``name`` (its index), else its first; ``None`` once step 1 has chosen,
        when the rows are hidden, or when it lists none."""
        if self.project is not None or not self._rows:
            return None
        return next((b for b in self._rows if b.name == name), self._rows[0])

    def _hand_off(self, row: str | None = None) -> bool:
        """Give the keyboard to step 1's row ``row`` (its index) or, without one, to the next
        thing to do (:meth:`next_button`). Returns whether it was given now.

        While step 1's rows are being replaced the row is not mounted yet, and Tab's first stop
        on the page is the path box: a hand-off then would leave the keyboard there (the look
        back from a sign-in landing right after the return's own listing, WR1). It is owed to
        the row instead, and :meth:`on_candidate_row_arrived` gives it once the row is in.
        While step 1 is choosing, its first row is the next thing to do: *Change*, the one stop
        above the rows, shows only once it has chosen.
        """
        target = self._row_for(row)
        if target is not None and not target.arrived:
            if self._owed is None:
                self._owed = _Owed(since=self.screen.focused, row=row)
            return False
        named = target if row is not None and target in self.screen.focus_chain else None
        given = named or self.next_button()
        if given is None:
            return False
        self._give_keyboard(given)
        return True

    def on_candidate_row_arrived(self, event: CandidateRow.Arrived) -> None:
        event.stop()
        event.row.arrived = True
        owed = self._owed
        if owed is None:
            return
        target = self._row_for(owed.row)
        if target is not None and not target.arrived:
            return  # the row it is owed to is still mounting: its own arrival settles it
        self._settle_owed()

    def _settle_owed(self) -> None:
        """Give the owed hand-off, once, unless the keyboard has moved since it was owed: the
        person's move, or a pick's, is never taken back.

        "Moved" is by identity. A move that leaves the keyboard where the prune had already put
        it, a click on the sidebar or Escape to it while the row mounts, is not seen, and the
        row takes the keyboard. The window is one mount."""
        owed, self._owed = self._owed, None
        if owed is not None and self.screen.focused is owed.since:
            self._hand_off(owed.row)

    def _give_keyboard(self, target: Widget) -> None:
        """Focus ``target`` now. ``Widget.focus`` only queues the focus on the app, and step 1's
        listing can land before it is applied: the rows are replaced, and the queued focus then
        lands on a row that is gone, where no key reaches anything."""
        self.screen.set_focus(target)

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "welcome-path":
            return
        event.stop()
        self._typed = event.value
        self._use_owed = False  # Enter answers the text it was pressed on
        self._judge()
        self.paint()

    def _judge(self) -> None:
        """Judge the typed folder off the UI thread: ``validate`` runs git and opens the store.

        It ran on every keystroke, on the UI thread, so a slow disk or a network mount
        stalled the shell between keys (review of #257). One judgement runs at a time,
        and text typed meanwhile is judged when it lands (:meth:`_judged`), so the
        verdict always ends on what the box holds — the latest text wins.
        """
        if self._in_flight("validate"):
            return
        text, validate = self._typed, self.seams.validate

        def judge() -> PathVerdict:
            try:
                return validate(text)
            except Exception as exc:  # a verdict must never take the page down
                return _unjudged(text, _reason(exc))

        self._run("validate", judge)

    def _judged(self, result: Any, error: BaseException | None) -> None:
        verdict = (
            result if isinstance(result, PathVerdict) else _unjudged(self._typed, _reason(error))
        )
        if verdict.text != self._typed:
            self._judge()  # the box moved on while that one ran
            return
        self.verdict = verdict
        if self._use_owed:
            self._use_owed = False
            self._use_typed()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "welcome-path":
            return
        event.stop()
        self._use_typed()

    def _use_typed(self) -> None:
        verdict = self.verdict
        if verdict.text != self._typed:
            self._use_owed = True  # still judging what the box holds: used once it lands
            return
        if not verdict.ok or verdict.path is None:
            return
        registered = verdict.registered
        listed = registered if registered is not None and registered.onboarded_at else None
        self.choose(verdict.root or verdict.path, listed)

    def choose(self, root: Path, listed: ProjectInfo | None) -> None:
        """Settle step 1 on ``root``: at once when it is listed, else once it is onboarded."""
        if self.busy & HOLDS_STEP_ONE:
            return
        self._picked = True
        self._start_owed = True  # the pick is the start (ON1): no button of its own
        self.project_note = None
        if listed is not None:
            self._settle(listed)
            return
        self.busy.add("onboard")
        self.project_note = Text(f"Setting up {root.name or root}…", style="dim")
        seams = self.seams
        app = self.app

        def onboard() -> OnboardOutcome:
            def line(text: str) -> None:
                app.call_from_thread(self._onboard_line, text)

            return seams.onboard(root, line)

        self._run("onboard", onboard)
        self.paint()

    def _onboard_line(self, line: str) -> None:
        if "onboard" in self.busy:
            self.project_note = Text(line, style="dim")
            self.paint()

    def _onboarded(self, result: Any, error: BaseException | None) -> None:
        outcome = result if isinstance(result, OnboardOutcome) else None
        if outcome is None or outcome.project_id is None:
            reason = outcome.reason if outcome is not None else _reason(error)
            self.project_note = Text(f"✗ {reason or 'onboarding failed'}", style="red")
            return
        project: ProjectInfo | None
        try:
            project = self.seams.project(outcome.project_id)
        except Exception:  # the store is busy: the report carries the project too
            project = None
        if project is None and outcome.report is not None:
            project = outcome.report.project
        if project is None:
            self.project_note = Text(
                f"✗ {outcome.project_id} was set up but could not be read back", style="red"
            )
            return
        self.post_message(self.Progress(project.id))
        self._settle(project)
        self.find_candidates()

    def _settle(self, project: ProjectInfo) -> None:
        if self.project is None or self.project.id != project.id:
            self.steps = {}
            self.fleet_error = None
        self.project = project
        self.project_note = None
        self._follow_project()
        self.tell_chosen()
        self._start_if_owed()
        self.paint()

    def _start_if_owed(self) -> None:
        """Start the manager the user's pick asked for, once nothing it waits for is missing:
        step 2's agent ready for the picked folder, tmux usable, no folder being set up."""
        if (
            self._start_owed
            and self.project is not None
            and not self.busy & FLEET_WORK
            and self._ready()
        ):
            self._start_owed = False
            self._start_fleet()

    # ------------------------------------------------------------------ buttons

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button = event.button
        if button.has_class("use-agent"):
            event.stop()
            agent = button.name or ""
            if agent:
                choose = self.seams.choose
                self.agent_error = None
                self._start_work("choose", lambda: choose(agent))
            return
        if button.has_class("use-candidate"):
            event.stop()
            items = self.candidates.items if self.candidates is not None else ()
            index = int(button.name or "-1")
            if 0 <= index < len(items):
                chosen = items[index]
                self.choose(chosen.root, chosen.project)
            return
        if button.id not in self.BUTTONS:
            return
        event.stop()
        if button.id == "welcome-path-use":
            self._use_typed()
        elif button.id == "welcome-change":
            if not self.busy & HOLDS_STEP_ONE:  # not while a folder is set up or started in
                self._picked = True
                self._start_owed = False
                self.project = None
                self.steps = {}
                self.fleet_error = None
                self.tell_chosen()
                self.paint()
        elif button.id == "claude-check":
            self.look(full=True)
        elif button.id == "claude-sign-in":
            claude = self.claude
            if claude is None:
                # Nothing looked at yet: the page, and back here once a sign-in lands (#286).
                self.post_message(AccountsSelected(return_to=self._return_here()))
            elif claude.needs_account:
                self.post_message(NewAccountRequested(self._return_here(), agent=claude.agent))
            else:
                # The account the manager will use, with its sign-in open, for Claude Code as
                # for Codex (Q7): a plain home the agent never ran in has no row there until it
                # exists.
                sign_in = self.seams.sign_in
                self.agent_error = None
                self._start_work("sign-in", lambda: sign_in(claude))
        elif button.id == "claude-connect":
            state, connect = self.claude, self.seams.connect
            self._start_work("connect", lambda: connect(state))
        elif button.id == "fleet-manager":
            self._start_fleet()  # Try again, after a refusal
        elif button.id == "fleet-open":
            manager = self._live().get("manager")
            if manager is not None:
                self.opened = manager.agent.id
                self.post_message(AgentSelected(manager.agent.project_id, manager.agent.id))
                self.paint()

    def _start_work(self, name: str, work: Callable[[], object]) -> None:
        if name in self.busy:
            return
        self.busy.add(name)
        if name == "connect":
            self.connect_error = None
        self._run(name, work)
        self.paint()

    def _connected(self, result: Any, error: BaseException | None) -> None:
        if isinstance(result, FixResult) and result.ok:
            self.post_message(self.Connected())
            self.look(full=True)
            return
        reason = result.reason if isinstance(result, FixResult) else _reason(error)
        self.connect_error = reason or "connect failed"

    def _chose(self, error: BaseException | None) -> None:
        """A *Use …* pick landed: step 2 is about the agent it saved."""
        if error is not None:
            self.agent_error = f"could not save the default agent: {_reason(error)}"
            return
        self.look(full=True)

    def _sign_in_ready(self, result: Any, error: BaseException | None) -> None:
        if not isinstance(result, int):
            self.agent_error = f"could not open the sign-in: {_reason(error)}"
            return
        self.post_message(AccountsSelected(self._return_here(), sign_in=result))

    def _return_here(self) -> ReturnTo:
        """Where the shell comes back to once a sign-in started here lands (#286)."""
        return ReturnTo("welcome", self.project.id if self.project is not None else None)

    def _start_fleet(self) -> None:
        """Start the picked project's manager (no coders: it starts them when there is work)."""
        project = self.project
        if project is None or self.busy & FLEET_WORK or not self._ready():
            return
        self.fleet_error = None
        # A refusal answers the start that met it; a new start clears it.
        self.steps = {label: s for label, s in self.steps.items() if s.outcome != "refused"}
        start = self.seams.start
        self._start_work("manager", lambda: start(project, True, 0))

    def _started(self, result: Any, error: BaseException | None) -> None:
        if not isinstance(result, FleetStart):
            self.fleet_error = f"could not start the manager: {_reason(error)}"
            return
        for step in result.steps:
            self.steps[step.label] = step
        self._frame_at_start = getattr(self.app, "snapshot", None)
        if self.project is not None:
            self.post_message(self.Progress(self.project.id))
        manager = next(
            (
                step.agent
                for step in result.steps
                if step.role == first_run.FLEET_ROLE
                and step.agent is not None
                and step.outcome != "refused"
            ),
            None,
        )
        if manager is not None:
            # The manager's pane, where its trust question is answered (M4/L3); the wait on
            # the answer keeps the sharing question off it meanwhile.
            self._open_owed = manager
            if self._asks_to_trust():
                self._wait_for_trust(manager)
            self._open_if_listed()

    def _wait_for_trust(self, manager: FleetAgent) -> None:
        """Wait, off the UI thread, for ``manager``'s trust answer, holding the sharing
        question back meanwhile; nothing starts on the answer.

        One wait at a time, on the manager started last: a pick of another project after
        *Change* cancels the wait on the first one's manager, whose card is gone, and waits
        on its own (the reviewer of #570)."""
        project, trust = self.project, self.seams.trust
        if project is None:
            return
        waiting = self._trust_worker
        if waiting is not None and not waiting.is_finished:
            if self._trust_for == project.id:
                return  # this project's manager is waited on already
            waiting.cancel()
        self._trust_for = project.id

        def work() -> bool:
            worker = get_current_worker()
            return trust(manager, lambda: worker.is_cancelled)

        self.busy.add("trust")
        self._trust_worker = self._run("trust", work)
        self.paint()

    def _waiting_here(self) -> bool:
        """Whether the page waits on THIS card's manager's trust answer (``trust`` in
        :attr:`busy`, for the chosen project): a pick of alpha, *Change*, a pick of beta, then
        *Change* back: the wait is beta's (the round-3 tester of #570)."""
        project = self.project
        return "trust" in self.busy and project is not None and self._trust_for == project.id

    def _trusted(self, result: Any, error: BaseException | None) -> None:
        """The wait for the manager's trust answer ended: the sharing question may come at
        the next page change. Nothing starts on it: the manager starts the others itself."""
        # A wait that failed only stops holding the question: nothing waits on its answer.
        self._trust_for = None

    def _open_if_listed(self) -> None:
        """Open the manager the pick started, once the shell's frame lists it."""
        owed = self._open_owed
        snapshot = getattr(self.app, "snapshot", None)
        listed = getattr(snapshot, "agent", None)
        if owed is None or not callable(listed) or listed(owed.project_id, owed.id) is None:
            return
        self._open_owed = None
        self.opened = owed.id
        self.post_message(AgentSelected(owed.project_id, owed.id))

    # ------------------------------------------------------------------ the frame

    def _live(self) -> dict[str, _Live]:
        """The chosen project's agents by label, as the shell's frame sees them, and our starts.

        An agent this page just started is not in the frame until the shell reads
        again, so until then what its start said stands in for it, and for the lost
        row a restart replaced under the same label. A frame read
        after that start, for this project and not failed open, is the whole
        answer: an agent missing from it was stopped elsewhere (``fleet stop``
        kills its window and the row leaves the listing), and is not brought back
        from what this page last heard. An ENDED row is never here. A row the
        frame does not see running (its window gone, or tmux unable to say, as
        after a reboot) is here with that state, and never counts as running.
        """
        project = self.project
        if project is None:
            return {}
        live: dict[str, _Live] = {}
        ended: set[str] = set()
        snapshot = getattr(self.app, "snapshot", None)
        frame = getattr(snapshot, "agents", None)
        rows = frame.get(project.id, []) if isinstance(frame, dict) else []
        for status in rows:
            agent = getattr(status, "agent", None)
            if not isinstance(agent, FleetAgent):
                continue
            if agent.ended_at is None:
                state = getattr(status, "state", "unknown")
                live[agent.label] = _Live(agent, state, getattr(status, "detail", None))
            else:
                ended.add(agent.id)
        if self._read_after_start():
            return live
        for step in self.steps.values():
            agent = step.agent
            if agent is None or step.outcome == "refused" or agent.id in ended:
                continue
            seen = live.get(agent.label)
            # A coder restarted under its own label is a new row: the frame current when the
            # start landed still holds the lost row it replaced, which the start answers.
            if seen is None or (seen.agent.id != agent.id and snapshot is self._frame_at_start):
                live[agent.label] = _Live(agent)
        return live

    @property
    def fleet_up(self) -> bool:
        """Whether the chosen project's manager is up, as step 3 says "Your manager is up":
        running in the shell's frame, or just started by this page (``first_run.is_a_fleet``)."""
        live = self._live().values()
        return first_run.is_a_fleet(row.agent.role for row in live if row.counts_as_running)

    @property
    def setting_up(self) -> bool:
        """Whether this page is setting a first fleet up: a start of its own made or in flight
        (the manager, the wait on its trust answer), and the manager not up yet."""
        started = any(step.outcome != "refused" for step in self.steps.values())
        working = bool(self.busy & (FLEET_WORK | {"trust"}))
        return (started or working) and not self.fleet_up

    def holds_the_sharing_ask(self) -> bool:
        """Whether this page holds the shell's usage-sharing question back (Q6: never
        mid-setup): while it sets a fleet up (:attr:`setting_up`), and while its start or the
        wait on the manager's trust answer is in flight, the manager up or not: the question
        must never cover the manager's pane while its trust question is open (ON1). The
        shell asks nothing anyway until a listed project's manager is up
        (``first_run.fleet_is_up``)."""
        return self.setting_up or bool(self.busy & (FLEET_WORK | {"trust"}))

    def _read_after_start(self) -> bool:
        """Whether the shell's frame was read after the last start landed, for the chosen
        project and in full (not failed open, not kept from a busy store): then it is the
        whole answer about that project's agents."""
        project = self.project
        snapshot = getattr(self.app, "snapshot", None)
        frame = getattr(snapshot, "agents", None)
        notices = getattr(snapshot, "notices", None)
        return (
            project is not None
            and isinstance(frame, dict)
            and project.id in frame
            and not (isinstance(notices, dict) and notices.get(project.id))
            and getattr(snapshot, "stale_since", None) is None
            and self._frame_at_start is not _NO_START
            and snapshot is not self._frame_at_start
        )

    def _ready(self) -> bool:
        """Steps 1 and 2 done and tmux usable: what step 3's buttons wait for.

        Not while step 1 is still setting a folder up: step 3 starts in the folder that
        onboarding settles on, never the one it is leaving.
        """
        claude, tmux = self.claude, self.tmux
        return (
            self.project is not None
            and "onboard" not in self.busy
            and claude is not None
            and claude.ready
            # Answered for the folder the fleet starts in, not the one asq started in
            # (review of #257): until the look for it lands, step 3 waits.
            and self._claude_root == self.project.root
            and (tmux is None or tmux.ok)
        )

    # ------------------------------------------------------------------ painting

    def paint(self) -> None:
        """Render every card from the state above; the keyboard follows the next step.

        Buttons are disabled only for what they wait on (a project, the hooks),
        never while their own work runs: Textual takes the focus off a widget it
        disables, and the keyboard would land nowhere. ``busy`` refuses a second
        press instead.
        """
        if not self.is_mounted:
            return
        focused = self.screen.focused
        if focused is not None:
            # Nowhere keeps the last answer: the keyboard was on this page when the
            # button it was on went away, and it is still the page's to hand on.
            self._keyboard = self in focused.ancestors
        project_done = self._paint_project()
        claude_done = self._paint_claude(waiting=not project_done)
        self._paint_fleet(waiting=not (project_done and claude_done))
        if self._hand_to_next:
            self._hand_to_next = False
            if self._hand_off():  # or owed to step 1's row still mounting
                self._keyboard = True
        elif self._keyboard:
            self._hand_on()

    def _hand_on(self) -> None:
        """The keyboard was on this page and its widget went away: give it the next step.

        "Went away" is "left the Tab order": hidden, disabled, or in a card that
        is done. A hidden widget can still call itself ``focusable``.
        """
        focused = self.screen.focused
        chain = self.screen.focus_chain
        if focused is not None and focused in chain:
            return
        self._hand_off()

    def next_button(self) -> Widget | None:
        """The first widget Tab reaches on this page: the next thing to do.

        Step 2's *Sign in* on a done card is a stop Tab keeps, never the next thing to do:
        while step 3 waits (its look at the chosen folder in flight), it was the only
        widget left and took the keyboard, and Enter opened Accounts (#349's walk). With
        nothing else, there is no next button yet, and the next paint hands on.

        Nor is step 1's row that a listing replaced. Textual's focus chain still holds it while it
        is pruned, and a keyboard given to it is left on a widget that is gone (review of #910).
        """
        claude = self.claude
        aside = claude is not None and claude.ready
        for widget in self.screen.focus_chain:
            if self not in widget.ancestors or (aside and widget.id == "claude-sign-in"):
                continue
            if isinstance(widget, CandidateRow) and widget not in self._rows:
                continue  # being removed
            return widget
        return None

    def _card(self, card_id: str, *, done: bool, waiting: bool, keep_keys: bool = False) -> None:
        card = self.query_one(f"#{card_id}", Vertical)
        card.set_class(done, "-done")
        card.set_class(waiting and not done, "-waiting")
        # A finished card leaves the Tab order — its buttons still answer a click —
        # unless it is the last card, whose buttons are then the page's whole point.
        card.can_focus_children = keep_keys or not done

    def _paint_project(self) -> bool:
        project = self.project
        done = project is not None and "onboard" not in self.busy
        title = Text("1  Pick a repo", style="bold")
        status = Text()
        if project is not None:
            # Folded (Q16): the title line says what step 1 settled on, the project first, so
            # a narrow screen cuts its folder, not its name.
            title = Text("1  ", style="bold")
            title.append("✓ ", style="green")
            title.append(project.root.name or str(project.root), style="bold")
            title.append(f" — {short_path(project.root)}", style="dim")
        else:
            status.append("Pick the first git repo to work on.")
            if self.candidates is not None and self.candidates.items:
                status.append("\nTab reaches the first repository, Enter picks it.", style="dim")
            elif self.candidates is not None:
                status.append(
                    "\nNo git repository to suggest here — type a folder below.", style="dim"
                )
            store_error = self.candidates.store_error if self.candidates is not None else None
            if store_error:
                status.append(
                    f"\nThe registered projects could not be read: {store_error}", style="dim"
                )
        if self.project_note is not None:
            status.append("\n")
            status.append_text(self.project_note)
        self.query_one("#project-title", Static).update(title)
        project_status = self.query_one("#project-status", Static)
        project_status.update(status)
        # Folded once done: a note left from setting the folder up is over with it.
        project_status.display = bool(status.plain) and not done
        choosing = project is None
        self.query_one("#project-candidates", Vertical).display = choosing
        self.query_one("#project-other", Horizontal).display = choosing
        # Only a verdict on what the box holds now: an older one waits for its successor.
        current = self.verdict.text == self._typed
        verdict = self.query_one("#welcome-path-verdict", Static)
        verdict.display = choosing and current and self.verdict.path is not None
        verdict.update(render_verdict(self.verdict))
        self.query_one("#welcome-path-use", Button).disabled = not (current and self.verdict.ok)
        self.query_one("#welcome-change", Button).display = project is not None
        self._card("step-project", done=done, waiting=False)
        return done

    def _paint_claude(self, *, waiting: bool) -> bool:
        claude = self.claude
        done = claude is not None and claude.ready
        name = (
            "Coding agent"
            if claude is None or none_installed(claude)
            else claude.label + stage_mark_of(claude.agent)  # a beta agent's, with its mark
        )
        title = Text(f"2  {name[:1].upper()}{name[1:]}", style="bold")
        if done:
            title.append("  ✓", style="green")
        sign_in = (
            claude is not None
            and claude.found
            and claude.signed_in is False
            and agent_core.only_in_wsl(claude.agent) is None  # refused there
        )
        # Folded (Q16) once done, unless it still offers something: a sign-in, or the pick of
        # an agent between those installed. The title line then says how it stands.
        folded = done and not sign_in and claude is not None and not claude.others
        if folded and claude is not None:
            title.append(f" {step_two_summary(claude)}", style="dim not bold")
        self.query_one("#claude-title", Static).set_class(folded, "-folded")
        body = claude_text(claude, platform=self.seams.platform)
        if "connect" in self.busy:
            body.append("\nConnecting…", style="dim")
        elif self.connect_error and not (claude is not None and claude.connected):
            body.append(f"\n✗ {self.connect_error}", style="red")
        if "sign-in" in self.busy:
            body.append("\nOpening the sign-in…", style="dim")
        elif self.agent_error:
            body.append(f"\n✗ {self.agent_error}", style="red")
        self.query_one("#claude-title", Static).update(title)
        claude_status = self.query_one("#claude-status", Static)
        claude_status.update(body)
        claude_status.display = not folded
        others = claude.others if claude is not None and not folded else ()
        note = self.query_one("#agent-choice-note", Static)
        note.display = bool(others)
        note.update(choice_text(claude))
        self.query_one("#agent-choice", Horizontal).display = bool(others)
        for button in self.query(".use-agent").results(Button):
            button.display = button.name in others
            # Where the agent shown is not installed, the one that is comes first.
            button.variant = "primary" if claude is not None and not claude.found else "default"
        found = claude is not None and claude.found
        connect = self.query_one("#claude-connect", Button)
        connect.display = (
            found
            and claude is not None
            and not claude.connected
            and not claude.switched_off
            and claude.refused is None
        )
        self.query_one("#claude-sign-in", Button).display = sign_in
        self.query_one("#claude-actions", Horizontal).display = not folded
        self.query_one("#claude-check", Button).display = claude is not None and not claude.found
        # Step 3 does not wait on a sign-in, so a done card can still offer one: Tab keeps it.
        self._card("step-claude", done=done, waiting=waiting, keep_keys=sign_in)
        return done

    def _paint_fleet(self, *, waiting: bool) -> None:
        live = self._live()
        manager = live.get("manager")
        up = manager is not None and manager.counts_as_running
        called = names.the("manager")
        title = Text(f"3  {names.called('manager')}", style="bold")
        if up:
            title.append("  ✓", style="green")
        status = Text()
        refused = any(step.outcome == "refused" for step in self.steps.values())
        if "manager" in self.busy:
            status.append(f"Starting {self._repo_name()}'s manager…", style="dim")
        elif manager is None and not refused:
            status.append_text(self._before_the_start())
        for line in self._fleet_lines(live):
            if status.plain:
                status.append("\n")
            status.append_text(line)
        if manager is not None and not up:
            status.append(f"\nOpen {called} to restart it.", style="dim")
        elif up:
            status.append(f"\n{MANAGER_UP}", style="bold green")
            if self._waiting_here():
                status.append(
                    f" Open {called} and {self._folder_question()}{self._hooks_review()}, "
                    "then tell it what to build."
                )
            else:
                status.append(f" Open {called} and tell it what to build.")
        if self.fleet_error:
            status.append(f"\n✗ {self.fleet_error}", style="red")
        if not self.gh:
            status.append(
                "\ngh is not installed — the coders open pull requests with it: "
                f"{diagnostics.GH_INSTALL_PAGE}",
                style="dim",
            )
        self.query_one("#fleet-title", Static).update(title)
        self.query_one("#fleet-status", Static).update(status)
        # No start button before a pick: the pick is the start. After a refusal it is *Try
        # again*; a manager whose row went since (reaped) is started again from it too.
        start = self.query_one("#fleet-manager", Button)
        start.display = (
            manager is None
            and self.project is not None
            and not self._start_owed
            and "manager" not in self.busy  # its start is in flight: "Starting …" says so
        )
        start.disabled = not self._ready()
        names.reword("Try again" if refused or self.fleet_error else f"Start {called}", start)
        names.reword(f"Open {called}", self.query_one("#fleet-open", Button))
        # A manager that is not running is restarted from its pane, so Open is the next step.
        self.query_one("#fleet-open", Button).display = manager is not None
        self._card("step-fleet", done=up, waiting=waiting, keep_keys=True)

    def _before_the_start(self) -> Text:
        """What step 3 says before its manager starts, the pick made or not: what the start
        waits for, then what comes: the manager's pane opens here, and its first question."""
        text = Text()
        missing = self._waiting_for()
        if missing:
            text.append(missing, style="dim")
        if self._ssh_holds_the_start():
            text.append("\n" if text.plain else "")
            text.append(
                f"You're connected to this Mac over SSH, and {self._agent_name()} keeps its "
                "login in the Keychain, which an SSH login can't read: your manager starts "
                "from here once an agent has started in rlx at the Mac. Start one there, "
                "then press Try again here.",
                style="dim",
            )
        if self.project is None:
            lead = "Pick a repo and its manager starts, in a pane that opens here."
        elif self._start_owed:
            lead = f"{self._repo_name()}'s manager starts then, in a pane that opens here."
        else:
            lead = f"Starts {self._repo_name()}'s manager and opens its pane here."
        text.append("\n" if text.plain else "")
        text.append(lead)
        if self._asks_to_trust():
            text.append(f" {self._trust_question()}: answer it there.", style="dim")
        return text

    def _repo_name(self) -> str:
        project = self.project
        if project is None:
            return "your repo"
        return project.root.name or str(project.root)

    def _ssh_holds_the_start(self) -> bool:
        """Whether this is a macOS SSH login and step 2's agent keeps its login in the
        Keychain: the fleet then starts its manager from here only in a tmux server the Mac
        started (``fleet._refuse_a_server_from_ssh``), so the page says so before the pick."""
        claude = self.claude
        if not self.over_ssh or claude is None or not claude.found:
            return False
        try:
            accounts = get_adapter(claude.agent).accounts
        except ValueError:
            return True
        return accounts is None or accounts.keychain_login

    def _fleet_lines(self, live: dict[str, _Live]) -> list[Text]:
        """One line per agent of the chosen project's fleet, then any refusal or exit.

        An agent the frame does not see running says what the frame says instead,
        never "started" or "running" from what this page last heard: a manager whose window
        is gone is restarted from its own pane, which step 3 says. A refusal of the page's
        start goes beneath, and an agent a start of this page reported that the frame shows
        ended since (◌) says so.
        """
        lines: list[Text] = []
        shown: set[str] = set()
        coders = sorted(row.agent.label for row in live.values() if row.agent.role == "coder")
        for label in ("manager", *coders):
            row = live.get(label)
            if row is None:
                continue
            shown.add(label)
            if not row.counts_as_running:
                called = names.shown_as(row.agent)
                lines.append(state_line(called, row.state or "unknown", row.detail))
                continue
            agent = row.agent
            step = self.steps.get(label)
            if (
                step is None
                or step.outcome == "refused"
                or step.agent is None
                or step.agent.id != agent.id
            ):
                step = FleetStep(label, agent.role, "running", agent.id, agent)
            lines.append(step_line(step))
        ended = self._ended_rows()
        for label, step in self.steps.items():
            if label in shown:
                continue
            if step.outcome == "refused":
                lines.append(step_line(step))  # a start refused under a label no row holds
            elif step.agent is not None and step.agent.id in ended:
                # Exited since this page started it. Left out, the card read as if nothing
                # had been pressed, and each press started one more that exited unseen.
                line = state_line(names.shown_as(step.agent), *ended[step.agent.id])
                line.append("\n    its last screen is on its row in the sidebar", style="dim")
                lines.append(line)
        return lines

    def note_frame(self) -> None:
        """The shell read a new frame (``FleetApp.refresh_data``): open the manager the pick
        started once the frame lists it. On every frame, shown or not."""
        self._open_if_listed()

    def _ended_rows(self) -> dict[str, tuple[str, str | None]]:
        """The chosen project's ended rows the shell's frame still lists (◌: the window is
        kept for its last screen), as ``(state, detail)`` by agent id."""
        frame = getattr(getattr(self.app, "snapshot", None), "agents", None)
        if self.project is None or not isinstance(frame, dict):
            return {}
        ended: dict[str, tuple[str, str | None]] = {}
        for status in frame.get(self.project.id, []):
            agent = getattr(status, "agent", None)
            if isinstance(agent, FleetAgent) and agent.ended_at is not None:
                ended[agent.id] = (
                    getattr(status, "state", "exited"),
                    getattr(status, "detail", None),
                )
        return ended

    def _listed_project(self) -> ProjectInfo | None:
        """The chosen project as the frame lists it, so a command names it by the codename
        it has once it has one (``project_service.fleet_command``)."""
        project = self.project
        if project is None:
            return None
        listed = next((p for p in _frame_projects(self.app) or [] if p.id == project.id), project)
        return listed if listed.codename or not project.codename else project

    def _agent_name(self) -> str:
        """The agent step 3 starts, as its sentences name it."""
        return "your coding agent" if self.claude is None else self.claude.label

    def _asks_to_trust(self) -> bool:
        """Whether the agent asks about its folder in the manager's pane: not one that every
        launch of ours tells the folder is trusted (Kimi Code)."""
        if self.claude is None:
            return True
        return not get_adapter(self.claude.agent).capabilities.launches_trusted

    def _trust_question(self) -> str:
        """What the manager's pane asks first: the folder, and (Codex) its hooks."""
        name = self._agent_name()
        if self.claude is not None and self.claude.trust_pending:
            return (
                f"{name} asks once whether you trust this folder, then type /hooks there and "
                "trust rlx's hooks, which it runs only once trusted"
            )
        return f"{name} asks once whether you trust this folder"

    def _folder_question(self) -> str:
        """What step 3 asks the user to answer in the manager's pane, as the demo waits for it."""
        if self.claude is None:  # the default agent's, as docs/demo.tape waits for it
            return "answer Claude Code's question about trusting this folder"
        return f"answer {self.claude.label}'s question about trusting this folder"

    def _hooks_review(self) -> str:
        if self.claude is not None and self.claude.trust_pending:
            return " and trust rlx's hooks in /hooks"
        return ""

    def _waiting_for(self) -> str:
        missing: list[str] = []
        claude = self.claude
        name = step_two_name(claude)
        if claude is None or not claude.found:
            missing.append(f"install {name} (step 2)")
        elif agent_core.only_in_wsl(claude.agent) is not None:
            missing.append("start rlx inside WSL2 (step 2)")
        elif not claude.connected and claude.other_home:
            # Another rlx home's folder (RB2): step 2 offers this home's own account, no
            # Connect, and step 3 asks for what step 2 offers (N3 of #6402).
            missing.append(f"{agents_service.add_own_account(claude.agent, app=True)} (step 2)")
        elif not claude.connected:
            missing.append(f"connect {name} (step 2)")
        elif claude.needs_account:
            missing.append(f"sign in to {name} (step 2)")
        if missing and self.project is None:
            missing.insert(0, "pick a repo (step 1)")
        line = ("Your manager starts once you " + " and ".join(missing) + ".") if missing else ""
        tmux = self.tmux
        if tmux is not None and not tmux.ok:
            fix = f" — install it as {TMUX_INSTALL_PAGE} says, and your manager starts then"
            line = (line + "\n" if line else "") + f"✗ {tmux.problem}{fix}"
        return line


def _nap(seconds: float) -> None:
    """The frame wait's sleep: a seam, so a test counts the naps instead of timing a run."""
    time.sleep(seconds)


def _frame_coming(app: object) -> bool:
    """Whether the shell may still read a first frame: it runs, and its store has not failed."""
    return getattr(app, "store_error", None) is None and bool(getattr(app, "is_running", True))


def _frame_projects(app: object) -> list[ProjectInfo] | None:
    """The projects of the shell's last frame (``FleetApp.snapshot``); ``None`` before one."""
    projects = getattr(getattr(app, "snapshot", None), "projects", None)
    if not isinstance(projects, list):
        return None
    return [project for project in projects if isinstance(project, ProjectInfo)]


def _reason(error: BaseException | None) -> str:
    if error is None:
        return "no answer"
    return str(error) or type(error).__name__


def _unjudged(text: str, why: str) -> PathVerdict:
    """The verdict for ``text`` when judging it failed: not a folder to use, and why."""
    return PathVerdict(
        text=text,
        path=None,
        exists=False,
        is_dir=False,
        root=None,
        registered=None,
        is_git=False,
        store_error=why,
    )
