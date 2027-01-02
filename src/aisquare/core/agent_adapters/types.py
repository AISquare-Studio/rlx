"""Native coding-agent contracts. No service, UI, or subprocess dependencies.

:class:`AgentAdapter` is everything AISquare knows about one terminal agent, and the
shared services ask it rather than the agent's name: a new agent is a module that
implements it and one :func:`aisquare.core.agent_adapters.register` line
(the package docstring of ``core.agent_adapters``, "Adding a terminal agent";
tests/test_adapter_contract.py holds every registered adapter to it).
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Protocol, get_args

from aisquare.core import harness, paths
from aisquare.core.places import PRESETS_IN_SETTINGS as PRESETS_IN_SETTINGS
from aisquare.core.places import ROLES_IN_SETTINGS as ROLES_IN_SETTINGS

if TYPE_CHECKING:
    from aisquare.core.agent_adapters.transcripts import PendingTool, Prompted, TranscriptTail
    from aisquare.core.claude_accounts import FailedTurn, LimitNotice
    from aisquare.core.claude_sharing import TrustScope
    from aisquare.core.config import FleetSettings
    from aisquare.core.experimental import AgentSwitch
    from aisquare.core.ledger import SessionLedger
    from aisquare.core.pricing import Price, RequestTokens
    from aisquare.core.process_table import PaneProcesses
    from aisquare.core.usage import Usage
    from aisquare.models import ClaudeAccount, ClaudeIdentity, ClaudeUsage, PlanRefusal, SignIn


@dataclass(frozen=True)
class HookSpec:
    """One native hook event AISquare installs, and the ``aisquare hook`` subcommand it runs.

    ``command`` is the subcommand: Claude Code's are one per event (``session-start``…),
    Codex's is ``codex`` for every event, and a new agent's is :data:`GENERIC_HOOK`
    (``aisquare hook event --agent <id>``), so it needs no subcommand of its own.
    ``timeout`` is seconds, ``None`` for the agent's default, written in the agent's own
    unit by :meth:`AgentAdapter.hook_entry`; ``matcher`` narrows the event where the
    agent's hook format has one (Codex's ``PreToolUse``).
    """

    event: str
    command: str
    timeout: int | None = None
    matcher: str | None = None


@dataclass(frozen=True)
class LaunchPart:
    """What one launch slot adds to a launch (:meth:`AgentAdapter.mcp_args`, ``label_args``,
    ``telemetry_args``, ``fleet_settings``, ``disable_native_teams``): ``args`` for the
    agent's command line, ``env`` for its process, and ``settings`` for its per-launch
    settings layer (:meth:`AgentAdapter.settings_layer`), each where the agent takes it.
    Claude Code's and Codex's slots answer arguments (``--mcp-config``, ``-c``); an agent
    whose only seams are its environment and its settings files (Gemini CLI's
    ``mcpServers``, ``experimental.enableAgents``, ``CLI_TITLE``) answers those. ``notes``
    are what the launch prints of it, as a receipt: a setting it left to the operator's
    administrator (Codex's ``fleet_settings`` under a managed config that sets one)."""

    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    settings: Mapping[str, Any] = field(default_factory=dict)
    notes: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.args or self.env or self.settings)


@dataclass(frozen=True)
class AgentStart:
    """How an agent's program is started, by a launch (:meth:`AgentAdapter.launch_line`) or by
    hand (``AgentAccounts.by_hand``): ``argv``, its whole line, and ``folder``, where it starts;
    ``None`` for the folder rlx is in. ``works_in`` is where its session works, where that is
    another: the folder a person named, or that of the session they go on with. ``notes`` are
    said before it starts."""

    argv: list[str]
    folder: Path | None = None
    works_in: Path | None = None
    notes: tuple[str, ...] = ()


def merged_settings(*layers: Mapping[str, Any]) -> dict[str, Any]:
    """``layers`` as one settings document, table by table, a later value winning: what one
    launch's :class:`LaunchPart` settings make of its settings layer."""
    result: dict[str, Any] = {}
    for layer in layers:
        for key, value in layer.items():
            mine = result.get(key)
            if isinstance(mine, Mapping) and isinstance(value, Mapping):
                result[key] = merged_settings(mine, value)
            else:
                result[key] = dict(value) if isinstance(value, Mapping) else value
    return result


ScreenShape = Literal["trust", "chooser", "yn", "dialog"]


@dataclass(frozen=True)
class PaneText:
    """An agent's pane as text for one who cannot see its styles (``AgentScreen.shown_on_screen``,
    GS1)."""

    rows: list[str]
    """One row per row captured, its escapes stripped, and what the agent drew in its own input
    that nobody typed written out as what it is."""
    unread: str | None = None
    """Why the agent's own text in its input could not be told from typed text on this screen,
    said plainly (no input box to read, no hint to learn its hint colour from): such text then
    stands in :attr:`rows` as drawn. ``None``: it could."""


@dataclass(frozen=True)
class ScreenPrompt:
    """A prompt at the bottom of the agent's screen, and the keys that answer it
    (``AgentCapabilities.screen_prompt``): what the captain's press and paste ask of a pane
    before a key or a line goes into it."""

    shape: ScreenShape
    """``chooser`` (a numbered menu: its yes is the digit of its first option that says Yes,
    never a blind ``1``; Claude Code's, of its first plain one-time Yes, CC1), ``yn`` (a
    ``[y/N]`` line), ``trust`` (the agent's folder-trust question: trusting a folder is the
    owner's, so no keys) or ``dialog`` (any other of the agent's own, whose keys mean
    something new each time: the owner's too, no keys)."""
    question: str
    yes_key: str | None
    """The tmux key that answers yes; ``None`` where none may (``trust``, ``dialog``) or the
    options hold no Yes (Claude Code's and Codex's: none that answers only this one call,
    ``claude_screen.ONE_CALL_YES``, ``codex._ONE_CALL_YES``)."""
    no_key: str | None
    whole: str
    """Everything the prompt shows (what its question is about, the question, the options,
    the key hint) as one line, whitespace collapsed and the highlight dropped: the same
    prompt redrawn (the highlight moved, the pane resized) reads the same, and the next one,
    asking the same about another command, does not."""
    yes_option: str | None = None
    """Its first option that says Yes, in the words the screen draws it (Claude Code's
    trust dialog: ``Yes, I trust this folder``): what the owner is told to choose where the
    answer is theirs (``trust``), as 0.9.2's captain told it (R1 of #113's release). On Claude
    Code's ``chooser`` (CC1) and Codex's (CC2), its first Yes whether or not :attr:`yes_key`
    may press it: a question asked of the person all the same."""


@dataclass(frozen=True)
class AskedQuestion:
    """A question on the agent's screen that somebody else than the person may answer with a no
    (:attr:`AgentScreen.question_on_screen`, QM1)."""

    rows: tuple[str, ...]
    """All of it as drawn, a long command from its first row on, without the lines around it."""
    wants: str
    """What the agent wants to do, in one line, its command first."""
    known_by: str
    """All it shows but what only the drawing changes (where the highlight is, how wide the pane
    is, the seconds it counts down): the same question reads the same, another one does not."""
    no_key: str | None
    """The tmux key that answers no; ``None`` where the next message is the no."""


#: The ``aisquare hook`` subcommand any adapter can install: ``event --agent <id> --event
#: <native event>`` (:func:`hook_args`), decoded by that adapter.
GENERIC_HOOK = "event"


def command_entry(spec: HookSpec, command: str) -> dict[str, Any]:
    """One hook handler as Claude Code's ``settings.json`` and Codex's ``hooks.json`` both
    write it: ``{"type": "command", "command": …, "timeout": <seconds>}``, the timeout only
    where ``spec`` has one. What :meth:`AgentAdapter.hook_entry` answers for an agent whose
    hooks file has that shape."""
    entry: dict[str, Any] = {"type": "command", "command": command}
    if spec.timeout is not None:
        entry["timeout"] = spec.timeout
    return entry


@dataclass(frozen=True)
class InstallRoute:
    """One way to install an agent, best first in :attr:`AgentAdapter.install_routes`: how
    (``installer``, ``Homebrew``, ``npm``), the command a terminal runs, and the platforms
    (``sys.platform``) it is offered on, every one where empty. Welcome's step 2 offers them
    (``services.first_run.install_routes``); on Windows, where the fleet runs inside WSL2,
    it offers the first alone, to run there."""

    how: str
    command: str
    platforms: frozenset[str] = frozenset()


ReleaseStage = Literal["stable", "beta", "experimental"]
"""How far aisquare's support for an agent has come (:attr:`AgentAdapter.release_stage`), or
for a kind of account on another provider's key (``claude_provider.Provider.release_stage``:
Kimi Code, Amazon Ergo): ``stable``; ``beta`` while it works, is new, and may change; or
``experimental``, an agent behind a switch of its own that is off by default (opencode,
``[experimental] opencode``), which may change or go. Leaving either is that one line of the
agent's adapter, or of the provider's row."""


class Staged(Protocol):
    """What has a release stage: an agent's adapter, or a provider's row."""

    @property
    def release_stage(self) -> ReleaseStage: ...


def stage_mark(staged: Staged) -> str:
    """What every shared surface writes after an agent's name, or an account kind's, where a
    person chooses or sees it (Spawn's agent picker and account list, the Accounts page's add
    menu and ``aisquare accounts``, doctor's agent rows, Welcome, ``aisquare agents``, an
    ``--agent`` option's help, ``accounts add``'s ``--kimi`` and ``--ergo``, persona Export's
    destinations): ``" (beta)"`` for a ``beta`` one, ``" (experimental)"`` for an
    ``experimental`` one, and ``""`` for a ``stable`` one, whose
    name reads exactly as it did before the slot (``tests/test_release_stage.py`` holds Claude
    Code's to that)."""
    stage = staged.release_stage
    return "" if stage == "stable" else f" ({stage})"


def staged_label(adapter: AgentAdapter) -> str:
    """``adapter.label`` with its :func:`stage_mark`: ``Claude Code``, ``<Label> (beta)``."""
    return adapter.label + stage_mark(adapter)


@dataclass(frozen=True)
class AgentMark:
    """What tells an agent's rows apart where a table or list holds more than one agent's
    accounts (:attr:`AgentAdapter.mark`): the Accounts page's name column, the account
    picker's rows. The mark the agent's own TUI shows, in a colour of its own, so the rows
    read apart by shape with no colour (``NO_COLOR``) and by colour at a glance.

    ``glyph``: one to three characters, each one cell wide and none East-Asian-ambiguous
    (a terminal's font or locale must not widen it), and printable ASCII or a symbol a
    terminal font has. ``on_dark`` and ``on_light``: Rich colours, ``#rrggbb``, of one hue,
    for a dark theme and a light one (:meth:`colour`). Each reads at 3:1 or more on the
    surfaces asq draws a mark on, as drawn (the Accounts page, the account picker's list,
    the sidebar), on every built-in Textual theme of its darkness but the two ``ansi`` ones,
    which paint the terminal's own background (``tests/test_ui_agent_mark_contrast.py``).
    One colour cannot: on catppuccin-frappe's picker 3:1 needs a lighter ink than
    textual-light's page allows (the R16-C verify, seq 11914)."""

    glyph: str
    on_dark: str
    on_light: str

    def colour(self, dark: bool) -> str:
        """The mark's colour on a theme of that darkness (``Theme.dark``)."""
        return self.on_dark if dark else self.on_light


LastingKind = Literal["mcp", "plugin"]


@dataclass(frozen=True)
class LastingInstall:
    """Something of aisquare's that one of an agent's homes keeps in a file the agent owns,
    which ``aisquare uninstall`` lists and never edits (a running session of the agent
    rewrites that file too), naming the agent's own command that removes it
    (:meth:`AgentAdapter.lasting_installs`): an MCP server that runs aisquare (``mcp``), the
    aisquare plugin enabled (``plugin``)."""

    agent: str
    kind: LastingKind
    name: str
    """The server's name; the plugin's id as the agent's command takes it."""
    file: Path
    """The file that records it, itself (``core.agents.dir_identity``): one file reached
    through two homes is one entry, and a link a purge deletes never stands for a file it
    leaves."""
    home: Path
    """The agent's config dir it was found for, which :attr:`remove` acts on."""
    remove: str
    """The agent's own command that removes it, aimed at :attr:`home` and, for a project's
    entry, run inside the project: a line to paste, built when the adapter answered."""
    fetches: bool = False
    """It starts aisquare even once the package is gone (a server run through a runner that
    fetches the package, ``uvx``), and so makes the aisquare home again: a purge it would
    undo is refused until it is removed. A plugin always does; its launcher fetches."""
    project: str | None = None
    """The project it is for, as the agent's file spells it; ``None`` for the home's own."""
    scope: str = "user"
    """Where it is enabled: ``user`` (the home), or ``project``/``local`` (a repository)."""
    version: str | None = None
    """A plugin's version as its install records it; ``None`` when none is recorded."""
    shared: bool = False
    """:attr:`file` is the project's own, committed beside its code (Claude Code's
    ``.mcp.json``), which every session there reads: where it is, it names itself."""
    asked_in: tuple[Path, ...] = ()
    """For a :attr:`shared` entry, the files of the agent's homes (each itself) whose
    sessions start it or ask to: once a purge deletes every one, nothing starts it."""


@dataclass(frozen=True)
class SessionFlags:
    """How a launch names or picks the session it runs, in the agent's own flags, for an agent
    whose session AISquare names at launch (``AgentCapabilities.assigns_session_id``): Claude
    Code's ``--session-id <uuid>``, ``--resume``/``-r [<id>]``, ``--continue``/``-c`` and
    ``--fork-session``, each as ``--flag value`` or ``--flag=value``. The session planner
    reads a choice the caller made from them before it names one
    (``services.explainability.plan_session_identity``), names a fresh start's by
    :attr:`names` (``minted_identity``), and a fleet row records its arguments without them,
    which are per launch (``without_session_choice``)."""

    names: str
    """The flag that takes the new session's id: a fresh start's, and a fork's that names the
    new session itself (``ForkArgs.mints_id``)."""
    resumes: tuple[str, ...] = ()
    """Flags that take a session to resume (its id, or its transcript's path), or, with no
    value, pick one at run time."""
    continues: tuple[str, ...] = ()
    """Flags, taking no value, that resume a session chosen at run time."""
    forks: tuple[str, ...] = ()
    """Flags, taking no value, meaningful only beside a resume: its conversation under a new
    id."""

    def minted(self, session_id: str) -> tuple[str, ...]:
        """The arguments that start the new session ``session_id``: :attr:`names` and it."""
        return (self.names, session_id)


@dataclass(frozen=True)
class Vocabulary:
    """The agent's own words that none of its other declarations names, which a module outside
    ``core/agent_adapters`` must not spell any more than those: tests/test_no_agent_literals.py
    reads them with its ``id``, ``binary``, its variables (``home_env``, its accounts' and its
    capabilities', and those its launch slots set), its files (``home_name``,
    ``settings_name``, ``launch_inputs``, ``instruction_files``, its accounts' ``dir_name``), so a
    new agent's words in a shared module fail with their file and line and nothing of that
    guard is edited for it."""

    env_prefixes: tuple[str, ...] = ()
    """The prefixes of the variables it reads beyond its home's (whose first word counts
    already): its model provider's, Claude Code's ``ANTHROPIC``, Codex's ``OPENAI``."""
    files: tuple[str, ...] = ()
    """Its own files and folders beyond those: Claude Code's ``.claude.json`` and
    ``.credentials.json``, Codex's ``auth.json``."""
    flags: tuple[str, ...] = ()
    """The flags of its own that a shared module would spell to drive it (Claude Code's
    ``--permission-mode``, Codex's ``--ask-for-approval``)."""


@dataclass(frozen=True)
class CompactCommand:
    """How an agent's session is compacted from its prompt (``capabilities.compact``)."""

    line: str
    """What is typed: Claude Code's and Codex's ``/compact``."""
    instructions: bool
    """Whether text after it is read as what the summary keeps (Claude Code's). Codex runs
    ``/compact <text>`` as a prompt, a turn and no compaction, so it is typed bare (measured
    on 0.164.0): its summary is its own, and the start pack that comes back with its next
    turn restores what the instructions keep."""


@dataclass(frozen=True)
class AgentCapabilities:
    """What one agent does differently, as flags the shared services read instead of its id.

    Every flag defaults to the behaviour a new agent most likely has; each says which
    service reads it.
    """

    hooks: tuple[HookSpec, ...]
    assigns_session_id: bool = False
    """AISquare names the session at launch (Claude Code's ``--session-id``), so the
    native id IS the board's session id; otherwise the board's is derived from the config
    dir and the native id (``services.agent_events.session_key``) and every hook binds
    it to the launch (``core.agent_sessions.bind_launch_session``). Its flags are
    :attr:`session_flags`."""
    vocabulary: Vocabulary = Vocabulary()
    """Its own words no other declaration of its names (:class:`Vocabulary`), which no shared
    module spells: what the guard on agent-specific code reads beside them."""
    session_flags: SessionFlags | None = None
    """The agent's flags that name or pick a launch's session (:class:`SessionFlags`), which
    an agent with :attr:`assigns_session_id` declares: the session it is handed is named in
    them, never in another agent's."""
    requires_hook_trust: bool = False
    """The agent runs a hook only once the user trusts its definition (Codex's
    ``/hooks``): the installed commands carry ``--definition <fingerprint>`` and the
    integration reads ``unverified`` until AISquare sees that definition run."""
    hook_names_home: bool = False
    """The installed hook command names its config dir (``--config-dir``): the agent
    does not tell its hooks which home they run for. The dir is then the session's
    account; otherwise the account is read off the transcript path
    (``<config dir>/projects/<slug>/<id>.jsonl``), else the agent's :attr:`AgentAdapter.
    home_env` in the hook's environment (``services.team.session_account``)."""
    strict_hooks_file: bool = False
    """A hooks file whose ``hooks`` is not an object of arrays is refused, never
    rewritten (Codex's ``hooks.json``); Claude Code's ``settings.json`` reads it as none."""
    hooks_before_launch: bool = False
    """aisquare's hooks reach the agent from its home alone (Codex's ``hooks.json``), so they
    must be there before it starts: a fleet spawn, restart or switch installs them, and their
    trust, into a slot aisquare made where they are not, and refuses a home the user owns
    where they are not (not connected, never or since ``agents disconnect``), before anything
    is stopped or started (``services.fleet._hooks_installed_first``; SMOKE12 O1, review r37
    of #113, finding 2, and review r38, finding 6). Without it a launch writes nothing in the
    agent's home and refuses nothing for its hooks: Claude Code's come with aisquare's plugin
    and its launch."""
    stop_reason_as_prompt: bool = False
    """A Stop hook's ``block`` reason comes back as the next ``UserPromptSubmit`` (Codex),
    which is then recorded as a continuation, not as the human's prompt."""
    session_end_closes_turn: bool = False
    """Its ``SessionEnd`` closes the session's newest open turn (``metrics.close_turn``,
    ``services.agent_events``): Codex's, which fires no ``Stop`` for a turn that failed
    (``limits_in_transcript``). Without it a turn that saw no ``Stop`` stays open and out of
    the wall-clock figures, ``ContextStore.close_turn``'s rule, as 0.9.2's ``session-end``
    left Claude Code's: one the human interrupted (Esc fires no ``Stop`` there) was given its
    session's end as a made-up end time (review r40 of #113, finding 4)."""
    clamped_hook_events: frozenset[str] = frozenset()
    """The hook events whose ``timeout`` the agent itself clamps at the spec's own value
    (Codex's ``SessionEnd`` and ``Interrupt``, at 3 s: ``codex_config._SHORT_EVENTS``), so a
    longer installed one buys nothing: ``core.agents.install_hooks`` reconciles it to the
    spec's. Without it an operator's longer timeout on a budgeted hook is kept, as drift calls
    it sufficient: Claude Code's session end, which it honours up to 60 s (RLX R20)."""
    limits_in_transcript: bool = False
    """No turn-failed event: a usage limit is read off the end of the session's
    transcript (``accounts.limit_from_transcript``) when a turn stops, is interrupted
    or the session ends, and a turn that failed with no hook at all (Codex 0.162.1 fires
    no ``Stop`` for one) when the fleet reads a row its board says is working
    (``accounts.failed_turn``). Claude Code reports both in ``StopFailure``."""
    ambient_first_run: bool = False
    """``agents connect`` makes a config dir the agent has not made yet only when it is
    the one a session from this shell reads (Claude Code: a typo must not get hooks);
    otherwise the dir as named (Codex: a fleet account is connected before its first run)."""
    reads_pane_readiness: bool = False
    """The fleet can tell from the pane that the agent sits at its prompt, so ``fleet
    tell`` types into a pane the listing reads as waiting; without it, only into one
    whose own hooks freshly say waiting (anything else is a board note)."""
    starts_at_its_prompt: bool = False
    """The agent's ``SessionStart`` fires as it comes to rest at its prompt, ready, and
    nothing fires before it: Claude Code's, once its folder-trust dialog is answered
    (measured on 2.1.300, where an Enter at that dialog picks its default, ``No, exit``).
    A session that starts (not a compaction) is then ``waiting`` until a prompt says
    otherwise, and one that has not started is not typed into. Codex's fires with its
    first prompt."""
    resumes_at_its_prompt: bool = False
    """The agent's ``SessionStart`` for a session it RESUMES fires as it comes to rest at its
    prompt, though a new session's fires with its first prompt: Kimi Code's, whose ``-S <id>``
    starts the session at launch (source ``resume``) and whose new session is made by its first
    message (measured on 2.9.0). A resumed session is then ``waiting``, as under
    :attr:`starts_at_its_prompt`, and a resumed replacement's prompt (a restart's) is typed
    once that start has come: typed two seconds after its process ran, as a new one is,
    the keys reached it while it was still replaying the conversation, and were lost."""
    launches_trusted: bool = False
    """Every launch of ours tells the agent its folder is trusted, so it asks nothing of it
    (Kimi Code's ``KIMI_CODE_TRUST_WORKSPACE``): Welcome names no trust question and waits on
    none. Claude Code and Codex ask, once a folder."""
    orders_its_turns: bool = False
    """The agent's hooks number its turns in order (``turn_id`` an integer, 0 first: Kimi Code's,
    which its ``PermissionRequest``, ``PermissionResult``, ``Stop`` and ``Interrupt`` all carry)
    and run as processes it does not wait for, so they can land out of order. A turn's end (its
    ``stop`` or ``interrupt``, or a failure or interrupt that does not say whose turn it ended,
    by :meth:`AgentTranscript.ended_turn`) is recorded before it writes ``waiting``, and a
    ``tool_done`` or an ``attention`` of a turn already over changes no state
    (``services.agent_events``): a
    ``PermissionResult`` that landed after its own turn's end, an approval refused with Esc,
    left the row ``working`` while the agent waited at its prompt (#117). Only the session's
    own agent's turns are ordered, by hooks that say they are its (:attr:`AgentEvent.own_turn`):
    its subagents number their turns afresh, each its own clock under the same session."""
    command_prefixes: tuple[str, ...] = ()
    """The characters that make a line typed into the agent one of its own commands, not a
    message, where the fleet cannot see what the command opens: rlx types into it no line
    whose first character is one, past every blank, control and format character (what Kimi
    Code drops before it reads the line), and refuses it plainly: ``delivery.typed_command``,
    the one check, enforced in ``delivery.paste``, the one step every typed message takes.
    Kimi Code's ``/`` (its ``/auto``, ``/yolo``, ``/yes`` and ``/permission`` open a mode picker
    that the next line typed confirms: two tells, ``/auto`` and ``ok``, put an ``ask`` agent in
    Never Ask, tester's q4 on #833) and ``!`` (a ``!`` pasted into its empty prompt is its
    shell mode, which runs the rest as a command of the person's). Its screen read
    (``AgentAdapter.screen``, KB3) does not lift it: a typed ``/auto`` is unsafe whatever the
    screen shows (decision 110)."""
    takes_a_quick_enter: bool = False
    """The agent submits an Enter that comes ``delivery.ENTER_GAP`` (0.1 s) after its text is
    seen in its input box, as 0.9.2 typed every Claude Code ``fleet tell``. Without it, the
    Enter comes the fleet's longer ``_KEY_GAP`` (0.2 s) after it: Codex reads keys that
    arrive in one burst as a paste, its Enter included (6ee17ee3, 0.162.1), a reason that is
    not Claude Code's (#104's reopen, item 5)."""
    resumes_across_homes: bool = False
    """A session resumes from another config dir (Claude Code finds a transcript by its
    absolute path), so ``fleet switch`` to another account resumes it; otherwise the
    thread lives in its home and the replacement starts fresh with a hand-off prompt. One
    that AISquare does not name (:attr:`assigns_session_id`) is another session on the board
    there: it goes on as a fork of itself (:meth:`AgentAdapter.fork_args`: opencode's, a
    copy in the other account), which takes over what the first one held."""
    resume_keeps_system_prompt: bool = False
    """A resumed session keeps what :meth:`AgentAdapter.system_prompt_args` gave its first
    launch and ignores what a resume passes (Codex's thread holds its first turn's
    ``developer_instructions``, measured on 0.162.1): a ``fleet restart`` or ``switch`` of a
    row whose persona changed since leaves its system prompt as it was, and the new persona
    reaches it through the session-start briefing alone. Claude Code takes the file again
    at every launch, a resume included."""
    pid_env: str | None = None
    """The variable in which the agent hands each hook its own pid (Claude Code's
    ``CLAUDE_PID``): the process identity ``services.team`` binds a fleet row to. Any such
    variable a hook of another agent finds is some other process's, inherited."""
    tool_shell_env: str | None = None
    """The variable the agent sets in the shells its tools run in, and never in its own
    hooks (Codex's ``CODEX_THREAD_ID``, measured on 0.162.1): a hook that finds it set
    belongs to a process one of those tools started (a nested ``codex exec``), never to
    the agent ``aisquare launch`` started, which clears it (``core.agent_sessions.
    own_process``; rule 1 of ``services.team``'s fleet-row section)."""
    tool_shell_vars: tuple[str, ...] = ()
    """Every other variable the agent sets in its tools' shells for that one session, call,
    sandbox or install (Codex's ``CODEX_SESSION_ID``, ``CODEX_TOOL_CALL_ID``, ``CODEX_CI``,
    ``CODEX_SANDBOX_NETWORK_DISABLED``, …): a tmux server started from such a shell pinned
    them for every window opened on it, and each agent there inherited the spawner's
    (SMOKE8 of #113). Stripped from every tmux client with :attr:`tool_shell_env`
    (``core.spawn.agent_identity_env_vars``), and from the agent ``aisquare launch`` starts.
    A shell holding any of them is that agent's tool shell, whose
    :attr:`AgentAdapter.home_env` is the spawner's own (``core.spawn.tool_shell_homes``)."""
    tool_child_secrets: tuple[str, ...] = ()
    """Credentials the agent reads from its own environment and hands on, whole, to every
    command, MCP server and hook it starts (Kimi Code's ``KIMI_MODEL_*``, read on its source),
    a name or a prefix ending in ``*`` (:func:`held_secrets`): every session rlx starts on the
    agent leaves each out of its environment, inherited or bound, and ``aisquare launch`` and
    ``accounts run`` say so, as no other seam keeps one from the commands its agent runs."""
    process_env: str | None = None
    """The variable the agent sets in every process it starts, its hooks included (Claude
    Code's ``CLAUDECODE``): a command run where it is set runs under that agent, so a
    ``fleet tell`` or a spawn sent from it is the agent's, never a person's
    (``core.prompt_origin.origin_sender``, beside :attr:`tool_shell_env`). Stripped from
    every tmux client with the agent's other identity variables
    (``core.spawn.agent_identity_env_vars``), so a server started from inside the agent hands
    it to no window opened on it, another agent's or a person's. ``None`` for an
    agent that marks no such process: Codex sets nothing of its own in its hooks
    (measured on 0.164.0's native binary under ``codex exec``; its npm launcher's
    ``CODEX_MANAGED_BY_NPM`` is the package manager's, not Codex's), and its tools' shells
    are :attr:`tool_shell_env`'s."""
    exports_home_env: bool = True
    """A launch sets :attr:`AgentAdapter.home_env` to the config dir it resolved; Claude
    Code's ``CLAUDE_CONFIG_DIR`` stays as the shell or the binding wrote it."""
    native_telemetry: bool = False
    """The agent exports OpenTelemetry to a local receiver AISquare starts
    (:meth:`AgentAdapter.telemetry_args`). Remote's explainability card judges its sessions
    by that lane, not the proxy's (``services.explainability_ops._check_lane``)."""
    experimental: AgentSwitch | None = None
    """The switch the agent ships behind (``core.experimental.AgentSwitch``: opencode's
    ``[experimental] opencode``): off, no picker, listing or connect offers it and a request by its
    name is refused with how to turn it on; what already runs is still its own
    (``agent_adapters.switched_on``). Its key is a field of ``config.ExperimentalSettings``.
    ``None`` for an agent every install offers."""
    runs_others_models: bool = False
    """It runs the models of other agents' providers too, and claims them all
    (:meth:`AgentAdapter.claims_model`; opencode's ``provider/model``). Its claim gives way to
    theirs: a launch that names such a model and no agent stays with the agent whose own it is
    (``agent_adapters.model_owner``), and its claim takes no model from another's remembered
    pick (``services.model_memory``). A default agent the user set comes before it too
    (``services.agent_launch.resolve``). An account of it runs a Kimi model as any other
    (``kimi_routing.runs_on``)."""
    least_version: str | None = None
    """The oldest release of it AISquare drives (Kimi Code's ``2.9.0``, whose screens, hooks
    and modes it was built and measured on): an older one installed is the doctor's warning
    and Welcome's (:func:`older_than_least`), with the agent's install route to upgrade.
    ``None``: no floor is named (Claude Code's and Codex's, as before)."""
    refuses_older: bool = False
    """No launch, spawn or sign-in starts a release older than :attr:`least_version`
    (``core.agents.too_old``): opencode's, whose version 1 is another program under the same
    name. Off, an older one is only warned about (Kimi Code's)."""
    wsl_on_windows: bool = False
    """On Windows it runs inside WSL2 alone: outside it, no launch, spawn or sign-in starts one
    (``core.agents.too_old``). opencode's: what rlx holds it to is by POSIX paths and locks."""
    version_folders: tuple[str, ...] = ()
    """The variables naming the folders its binary makes when it is only asked its version
    (opencode's ``XDG_*``), where the user has none: it is asked with a passing folder in each,
    so a doctor or a Welcome leaves nothing behind (``core.agents.agent_version``)."""
    before_starting: str = ""
    """What a person should know before they start one, beside the Spawn dialog's account:
    opencode's has no sandbox. ``""`` says nothing."""
    own_doctor_check: bool = False
    """``services.diagnostics`` has a dedicated check for this agent (Claude Code's hook
    timeouts, plugin route and config-dir siblings), so the per-adapter row skips it; Welcome's
    step 2 probes it with the same check (``services.first_run.probe_claude``), and an
    upgrade's report says its hooks switch as that row does."""
    model_proxy: bool = False
    """Its model traffic goes through AISquare's explainability proxy (Claude Code's, by
    ``ANTHROPIC_BASE_URL``): the lane the doctor's proxy check and Remote's explainability
    card judge its sessions by (``services.explainability_ops._check_lane``)."""
    model_ladders: bool = False
    """AISquare's role model ladder and its probe choose the model (Claude Code); an
    agent without keeps its native default unless a model is pinned."""
    usage_shared: bool = False
    """Its sessions' usage is in the opt-in anonymous usage share (``services.usage_share``),
    whose consent names Claude Code's alone (``usage_share.COVERAGE``; the owner's decision of
    2026-10-27): Claude Code's. An agent without is counted on this machine all the same
    (``metrics stats``, Usage & stats) and left out of every shared batch, its tokens,
    repositories, sessions and accounts, until the consent names it
    (``usage_stats.daily_rollups(shared_only=True)``)."""
    remote_control: bool = False
    """It can be started so that another client continues the session, titled (Claude Code's
    ``--remote-control``, #289): ``cli.launch`` adds the flag where ``[fleet.roles.<role>]
    remote_control`` or the spawn asks for it. A launch that asks of an agent without says
    so and starts it as it was, and the Spawn dialog shows its switch for an agent with it
    alone."""
    compact: CompactCommand | None = None
    """The command that compacts the session when typed at its idle prompt
    (:class:`CompactCommand`): what P1 WS-4's quiet-point compaction of a manager types
    (``services.quiet_compact``), its acknowledgement the compaction's ``SessionStart``
    (source ``compact``) where it comes at rest (:attr:`starts_at_its_prompt`), else the
    transcript (``AgentTranscript.compacted_since``): Codex's ``SessionStart`` comes with the
    next turn. One with a message door is asked through it, nothing typed
    (``MessageDoor.compact``). An agent without is never compacted from here."""
    positional_prompt: bool = False
    """The first prompt is a positional argument, after ``--`` (Claude Code, Codex): a spawn's
    first message goes on its command line (``services.delivery.first_prompt_way``, through a
    file ``launch`` reads and deletes); otherwise the fleet types it."""
    prompt_flag: str | None = None
    """The option its first prompt is given with, as ``<flag>=<prompt>``, for an agent whose
    positional argument is something else (a folder): on its command line as a
    :attr:`positional_prompt` is. ``None`` for an agent without one."""
    skill_command: str | None = None
    """What its user types to run an exported skill, ``{name}`` the skill's (Claude Code's
    ``/{name}``): ``persona export --skill`` and asq's Export say it (0.9.2: "it is /skeptic in
    Claude Code now"); ``None``, they say the agent reads the skill."""
    binding_args_first: bool = False
    """A launch keeps the argument order Claude Code was launched with through 0.9.2
    (``cli.launch``): the role binding's arguments, the role's own flags (its defaults and tool
    policy), the persona's, Remote Control's, the line's, and the session id last. Each of
    AISquare's own flags is moved in front of a literal ``--`` that the binding or the line
    carries, so none becomes prompt text (``agent_launch.ordered_argv``). A binding's variadic
    flag (``--add-dir <directories...>``) is then followed by the role's flags, never by the
    line's prompt. Otherwise AISquare's flags all lead and the binding's follow them: of two
    ``-c KEY=VALUE`` the later wins, so the binding's wins over the role's."""
    first_context_file_only: bool = False
    """Of its config dir's instruction files (:meth:`AgentAdapter.instruction_files` with no
    ``cwd``, in its precedence) the agent reads the first that is not blank alone (Codex's
    ``AGENTS.override.md`` over its ``AGENTS.md``), which ``agents connect`` imports
    (``core.agents.read_context``); otherwise every one that is there."""
    approves_for_me: bool = False
    """The agent has a reviewer of its own that decides what it may do without asking
    (Claude Code's ``auto`` mode, Codex's ``--approve-for-me``), which ``auto`` approvals
    map to; without one, :meth:`AgentAdapter.permission_args` runs ``auto`` as ``ask`` and
    says so (:func:`stepped_down`)."""
    sandbox_permissions: bool = False
    """``fleet.roles.<role>.sandbox``/``approval_policy``/``approve_for_me`` apply."""
    launch_inputs: tuple[str, ...] = ()
    """The paths in a project's tree, relative to it, that THIS agent's launch reads and
    runs code from: its project settings, hooks, MCP servers, project config, agents
    (Claude Code's ``.claude``, ``.mcp.json``; Codex's ``.codex``, ``.agents``). A sandboxed
    agent's profile holds every registered agent's read-only at the tops of its trees
    (``services.store_broker.launch_inputs``), so a sandboxed Codex in a project cannot
    plant what another agent's next unsandboxed start there runs (review r10 of #113,
    finding 1; GATE #113). Every adapter declares its own; the conformance suite fails one
    that declares none."""
    sandboxes_tools: bool = False
    """The agent runs its tools' commands in an OS sandbox that confines their writes
    (Codex's). Its permission flags make the aisquare store read-only there
    (:meth:`AgentAdapter.store_access`), and every board call it makes there goes through
    its launch's broker, outside the sandbox (``services.store_broker``), whose inbox is
    the one path in the store its sandbox may write (:meth:`AgentAdapter.broker_access`)
    beside the launch's reports and a manager's own state directory.
    Claude Code runs its tools unsandboxed."""
    redraws_while_asking: bool = False
    """The agent's UI keeps redrawing while it waits on the human (Codex's approval view,
    every second, the screen unchanged: 0.162.1), so output in its pane answers nothing:
    an ``attention`` row holds until one of its hooks moves the row, or
    ``AgentScreen.working_on_screen`` says its screen shows a turn running
    (``services.fleet._derive``). Claude Code's prompt sits still until it is answered."""
    one_press_exits: frozenset[str] = frozenset()
    """The keys, as tmux names them once :attr:`AgentAdapter.key_spellings` has spelled them,
    that end the agent with ONE press while its screen shows its empty prompt
    (``AgentScreen.at_empty_prompt``): Codex's ``C-c`` and ``C-d``
    (measured on 0.162.1, after a turn and after one Esc as on a fresh start; ``C-d`` with a
    turn running too, where ``C-c`` opens its ``Cancel task`` / ``Exit`` choice instead;
    neither over a draft). Remote's ``send-keys`` refuses such a key, unless the sender
    confirms it, while the screen shows that prompt or cannot say
    (``services.remote_server.remote_one_press_exit``), as it refuses every agent a second
    ``C-c`` or ``C-d`` within 3 s. Empty for an agent that asks for a second press first:
    Claude Code says ``Press Ctrl-C again to exit``, and the same of Ctrl-D (2.1.304)."""
    hookless_through: str | None = None
    """The last aisquare release that writes none of this agent's hooks (Codex's 0.8.2): an
    upgrade or a move back to it, or to one before it, leaves the agent's hooks as they are
    and says so, since its ``agents refresh-hooks <agent>`` fails
    (``services.lifecycle.lacks_agent_hooks``). ``None``: every release ``upgrade`` installs
    writes them."""
    legacy_fleet_args: bool = False
    """``fleet.roles.<role>.extra_args`` and ``permission_mode`` are in this agent's
    vocabulary (they predate adapters and are Claude Code's); another agent takes only
    an explicitly passed mode and its ``agent_args``."""
    value_options: frozenset[str] = frozenset()
    switch_options: frozenset[str] = frozenset()

    @property
    def prompt_on_line(self) -> bool:
        """Its first prompt goes on its command line, by either spelling."""
        return self.positional_prompt or self.prompt_flag is not None


@dataclass(frozen=True)
class RunningSession:
    """A session that runs, for :attr:`AgentScreen.mode_now`: what its window was started with
    and where it writes."""

    launched: Sequence[str]
    """Its window's whole command."""
    home: Path
    session_id: str
    transcript: Path | None
    since: datetime
    """When its window was started: its transcript may hold older turns."""


_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
"""Every escape a captured row can carry: CSI, OSC and the two-byte ones."""


def without_escapes(text: str) -> str:
    """``text`` off a captured row, every escape in it taken out."""
    return _ESCAPES.sub("", text)


def plain_rows(rows: Sequence[str]) -> list[str]:
    """``rows`` as captured without their escapes, the blank ones at the end dropped."""
    plain = [without_escapes(row).rstrip() for row in rows]
    while plain and not plain[-1]:
        plain.pop()
    return plain


@dataclass(frozen=True)
class AgentScreen:
    """How the agent's screen is read (its visible rows, as ``capture-pane -p`` gives them):
    the one optional reader of :attr:`AgentAdapter.screen`, each of its parts optional too.
    What the fleet, Remote and the captain ask of a pane goes through it: the agent's empty
    prompt, a turn running, a dialog of its own and the words it asks, a prompt with the
    keys that answer it, a dialog before its start; and, derived from those where the agent
    declares nothing more of its own, whether a line typed there lands as a prompt
    (:meth:`ready`), whether its prompt is drawn at all (:meth:`drawn`) and what a line must
    not go into (:meth:`modal`). An adapter with no screen (``None``) reads as
    :data:`NO_SCREEN`: never at its prompt, never ready, nothing drawn over it.
    """

    idle_prompt_mark: str | None = None
    """What starts the last line of the agent's screen while it sits at an EMPTY prompt
    (Codex's footer ``? for shortcuts``, measured on 0.162.1; text in the prompt replaces
    it, and a turn redraws the pane every second, the footer kept below an empty
    composer). For an agent without :attr:`reads_pane_readiness` whose hooks say nothing
    fresh — none fire before its first prompt — a pane quiet for ``ACTIVITY_WINDOW`` that
    shows it is at its prompt, so ``fleet tell`` and the manager's nudge type there; the
    agent's folder-trust and hook-review dialogs are as quiet and show no such line. And
    the line is asked for even when its hooks freshly say waiting, by them and by ``fleet
    stop``'s ``/exit``: Codex opens dialogs of its own after a turn's ``Stop`` (``Switch
    to gpt-6-luna for lower credit usage?``, past a turn near its limit), where an Enter
    picks for the human."""
    idle_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) shows it at its EMPTY prompt with
    nothing drawn over it, where a typed line and its Enter land as a prompt: read in
    place of :attr:`idle_prompt_mark` alone, which an agent may draw only in one of its
    layouts (Codex's ``? for shortcuts``, absent under ``--no-alt-screen``, measured on
    0.162.1). Remote's agent actions read the agent's screen by it too: a quiet pane at
    that prompt is at rest, and anything else drawn over the prompt (a dialog, a draft) is
    one they refuse to type into or ``/exit`` through (``services.remote_needs.
    _needs_screen_drawn``)."""
    working_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) shows a turn running unblocked:
    Codex's status line ``• Working (12s • esc to interrupt)`` where Codex draws it,
    measured on 0.162.1, which its approval view replaces until the human answers and
    which is back the moment they do. The answer's first hook is the approved command's
    PostToolUse, which fires only when the command finishes, so without it an approved
    12-minute command read ``attention`` throughout."""
    dialog_on_screen: Callable[[Sequence[str]], str | None] | None = None
    """What a dialog of the agent's own on its screen (its visible rows, as plain text) asks:
    the words right above its options, ``""`` when none are on screen, and ``None`` for a
    screen with no such dialog on it: its empty prompt, a turn running, a draft in its
    composer, its transcript browser. Codex's folder-trust and hook-review dialogs before its
    first prompt, its ``Switch to gpt-6-luna for lower credit usage?`` after a turn's
    ``Stop`` and ``Implement this plan?`` after a Plan-mode turn's, fire no hook (measured
    on 0.162.1), so the board never hears of them: Remote's needs-you scan reads the screen
    of such an agent with no call pending and no bell, and makes a card of the dialog it
    shows (``services.remote_needs._needs_screen_dialog_item``). ``None`` here for an agent
    whose dialogs each reach the board through a hook (Claude Code's ``Notification``): its
    screen is not read for one."""
    start_dialog_mark: str | None = None
    """What starts the last line of the agent's screen while a dialog it puts up before its
    start holds it for the human, where an Enter answers it, in any case: Claude Code's
    ``enter to confirm``, the row under its folder-trust and MCP-server dialogs alike, the
    folder's defaulting to ``No, exit`` (measured on 2.1.300, where it read ``Enter to
    confirm``; 2.1.341 wrote it lower case); the phrase elsewhere on the screen is
    the agent's output. A spawn's prompt for an agent whose start the board sees
    (:attr:`starts_at_its_prompt`) waits past ``PROMPT_TIMEOUT`` while none is on screen;
    one the board cannot see start (``--continue``, the board off) is not typed while one
    is, nor is ``fleet tell``."""
    screen_prompt: Callable[[Sequence[str]], ScreenPrompt | None] | None = None
    """The prompt at the bottom of the agent's screen (its visible rows, as ``capture-pane``
    gives them), read by its structure, or ``None`` for a screen with none
    (:class:`ScreenPrompt`): what the captain asks of the pane's own agent before it presses
    a key there (``press yes`` sends ``yes_key``) or pastes a line (refused at a ``trust``
    prompt, whose answer is the owner's). Claude Code's input box, chooser and trust dialog
    (``claude_screen.prompt_showing``); Codex's dialogs as ``dialog_on_screen`` reads them,
    its approval a chooser. ``None`` here for an agent whose screen is not read for one."""
    ready_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) shows its prompt drawn, with no turn
    running at it and nothing drawn over it, so a line typed there and its Enter land as a
    prompt (a draft may sit in it): the captain's evidence that a pane the fleet still reads
    ``working`` is ready (a fresh Claude Code reads working until its first ``Stop``), for
    its ``say`` and its ``press`` and ``paste`` (:meth:`ready`). Claude Code's input
    box drawn and idle (``claude_screen.box_idle``). ``None`` takes the agent's empty prompt
    (:attr:`idle_on_screen`, else :attr:`idle_prompt_mark` on its last line) with no turn
    running on it (:attr:`working_on_screen`): Codex's. Remote never reads it, its own
    reads being :attr:`idle_on_screen`'s."""
    prompt_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) shows its prompt drawn, a turn running
    at it or not: the captain's evidence for a line to a captain the fleet reads
    ``waiting`` (:meth:`drawn`), whose own last reply is what sits above its prompt.
    Read there as :attr:`ready_on_screen`, a reply that quoted a busy footer (``esc to
    interrupt``) kept every ``say`` out for its whole wait (review r17 of #113, finding 1).
    Claude Code's input box drawn (``claude_screen.box_drawn``). ``None`` takes the agent's
    empty prompt (:attr:`idle_on_screen`, else :attr:`idle_prompt_mark` on its last line),
    which a turn running keeps: Codex's."""
    modal_on_screen: Callable[[Sequence[str]], str | None] | None = None
    """What the agent's screen (its visible rows) shows that a typed line must not go into,
    in the owner's words, or ``None`` for a screen a line may go into: what the captain's
    ``say`` refuses before it types, naming it (:meth:`modal`). Claude Code's
    ``claude_screen.modal_showing``: its chooser and trust dialog, the session-rating survey
    just above its box, a question of its own right above it (``claude_screen.question_above``),
    and any other dialog with an Enter or Esc footer and no box. ``None``
    takes :attr:`dialog_on_screen`'s words (Codex's), else :attr:`screen_prompt`'s
    question."""
    unhooked_dialog: Callable[[Sequence[str]], str | None] | None = None
    """What a dialog the agent put up by itself, which no hook tells of, asks, read off its
    screen (its visible rows) while its hooks say it waits or works, in the owner's words; or
    ``None`` for a screen with none (RA9). The fleet reads an agent held there as a need
    (``services.fleet._held_at_dialog``). Claude Code's ``claude_screen.raised_dialog``: its
    auto-mode setup and a chooser known only by its box or by its place right above the input
    box, never its own pickers (``/model``,
    ``/config``…), which the person opened and is at, though :attr:`modal_on_screen` names
    them. ``None`` for an agent whose screen the fleet does not read for one after its
    start: Codex's dialogs after a turn reach Remote by :attr:`dialog_on_screen`."""
    background_on_screen: Callable[[Sequence[str]], list[str] | None] | None = None
    """What the agent's screen (its visible rows) counts running in the background of its own,
    each as it says it (Claude Code's footer under its input box: ``1 shell``, ``2 monitors``,
    ``1 background agent``…, ``claude_screen.background_tasks``, measured on 2.1.340): ``[]``
    for none, ``None`` for a screen where the count cannot be read (no box drawn). What
    auto-stop and the power saver ask before they stop or pause an agent
    (``services.fleet_top.own_work_running``, AS1). ``None`` here for an agent whose screen
    shows no such count: its process tree alone is read."""
    picker_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) shows a picker the person opened and is at
    (Claude Code's ``/model``, ``/config``…: ``claude_screen.picker_opened``), which asks
    nothing of them. Before the agent's first hook, the fleet reads every other dialog
    :attr:`modal_on_screen` names as a need, one it does not know included
    (``services.fleet._start_dialog``, RA9b). ``None``: no screen is read as one, so each such
    dialog is a need."""
    input_on_screen: Callable[[Sequence[str]], str | None] | None = None
    """What the agent's own input holds, as typed, however tall it has grown (``""`` empty), or
    ``None`` where none is read, off the rows as captured (escapes kept: an agent may draw its
    own placeholder dim). Claude Code's box at any height (``claude_screen.input_text``), Codex's
    composer holding text (``codex.input_text``). What the dialog guard asks right before the
    Enter of a line it pasted (``services.captain.screen.typing_refused``, TL1): the input
    holding THAT text (``services.delivery.holds``) is no dialog, where :meth:`drawn` reads a box
    no taller than a few rows or an EMPTY composer, and the input's rows had the shape of a
    highlighted menu (review of #940, round 2). Its shape alone counts for nothing: a dialog's
    chosen option can have it (round 3). Never asked before a paste, and never :meth:`drawn`
    itself: the captain's ``say`` and the hand-over's look read that, and a draft there is a
    person's. ``None``: no input is read so."""
    view_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) has the shape of a view of its own drawn in
    place of its input, read by a mark that the pane's size does not change (Codex's
    ``codex.view_on_screen``: its last chevron is a chosen option's, or a view's own input's).
    What the dialog guard (``services.captain.screen.typing_refused``, TL1) asks besides a menu's
    shape, whose options and key hint a narrow or short pane wraps and cuts. The agent's input
    holding a numbered list can have that shape too, so it is no dialog where the input holds
    exactly the text just pasted, or fills the pane with a part of it. ``None``: no screen is
    read as one, a menu's shape alone is."""
    question_on_screen: Callable[[Sequence[str]], AskedQuestion | None] | None = None
    """The question that stands on the agent's screen (all its visible rows, as plain text) and that
    its manager may answer with a no (``services.questions``, QM1): Claude Code's permission
    chooser and its panel "Run anyway?" (``claude_screen.question_asked``), Codex's approval view
    (``codex.question_asked``). Never what only the person answers: a folder's trust, a picker they
    opened. ``None``: its questions are the person's, as before."""
    suspended_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether the agent's screen (its visible rows) says it suspended itself and waits to be
    continued (Claude Code's ``claude_screen.suspended_showing``, CZ1). A pane's first process
    that signals itself ``SIGTSTP`` is not stopped (the kernel discards the signal: its group
    has no parent in its session), so ``ps`` cannot tell it; it reads nothing until a
    ``SIGCONT``. asq's pane offers Resume while it shows (``services.suspended``). ``None``:
    the screen is not read for it, and only a process ``ps`` shows stopped is."""
    composer_on_screen: Callable[[Sequence[str]], str | None] | None = None
    """What sits in the agent's input box (its visible rows, escapes stripped), as typed and
    joined with a space, ``""`` for an empty box, ``None`` with no box drawn: what a spawn's
    first prompt is read back off (``services.delivery.deliver_typed``), in the box after its
    paste and gone after its Enter. An agent that declares it has that prompt typed once its
    empty prompt is drawn (:meth:`ready`, no :meth:`modal` over it), not once its process runs,
    and its Enter pressed again ONCE while the box provably still holds it, then said plainly
    (``services.fleet._type_prompt``; #117). Kimi Code's (``kimi_screen.composer_text``): a
    kickoff typed as it started was lost under load. ``None``: Claude Code's box is read by its
    own module (``claude_screen.composer_text``), Codex's by none, each as before."""
    paste_chip: re.Pattern[str] | None = None
    """What the agent draws in its input box for a long paste, in place of its text (Kimi Code's
    ``[paste #1 +60 lines]``), read as the paste itself by :attr:`composer_on_screen`'s reader
    (``services.delivery.holds``) where its count is the paste's: the group ``lines`` its lines,
    or ``chars`` its characters. ``None`` with :attr:`composer_on_screen`: none is drawn."""

    shown_on_screen: Callable[[Sequence[str]], PaneText] | None = None
    """The rows as captured (escapes kept) as one who cannot see their styles must read them
    (:class:`PaneText`): escapes stripped, one row per row, and what the agent draws in its own
    input that nobody typed written out as what it is, or why it could not be told. Claude
    Code's ``claude_screen.shown_rows``: its suggested next prompt, drawn dim or in its hint
    colour in its input box, as ``(Claude Code suggests: "…", not typed)``, and a hint there as
    ``(Claude Code's hint: "…", not typed)`` (GS1). Stripped of its escapes it read as text
    someone typed and did not send, and agents reading another's pane took it for the owner's
    words. What ``fleet peek`` prints and the captain's ``read_pane`` hands its model
    (``services.captain.screen.pane_as_text``). ``None``: the rows with their escapes
    stripped, as they are."""
    unsafe_on_screen: Callable[[Sequence[str]], str | None] | None = None
    """Why no text may be typed into the agent's own input on this screen (the rows as
    captured, escapes kept), in plain words, or ``None`` where it may (GS1). Claude Code's
    ``claude_screen.box_unsafe``: its input box in its shell mode (``!`` where its prompt
    mark stands), where typed words run as a shell command, a mark no reader here knows, no
    box found at all, or a question of its own right above the box, which takes the keys.
    fleet tell typed into an owner's ``!`` draft, and Claude Code ran
    the two joined as one command. Asked where rlx types into an input it does not see ready
    (``services.captain.screen.input_unsafe``): the fleet's ``/compact`` and its auto-stop,
    Adopt, the captain's paste; ``services.delivery`` asks Claude Code's own before every
    paste and every Enter. ``None``: the screen is not read for it."""

    doubted_on_screen: Callable[[Sequence[str]], bool] | None = None
    """Whether what :attr:`modal_on_screen` names on this screen (the rows as captured) may be
    no dialog at all, but the owner's draft or a view of the agent's own (GS1's review, round 7):
    a stop kills no window there, and the captain presses no Enter
    (``services.captain.screen.dialog_named``). Claude Code's ``claude_screen.dialog_doubted``:
    its transcript's search row, whose keys read as a dialog's, and its input box cut short by a
    pane of 11 rows or fewer, a draft's own words read as one. ``None``: nothing named is
    doubted."""

    plain_on_screen: Callable[[Sequence[str]], list[str]] | None = None
    """The rows as captured (escapes kept) as the plain rows its readers above take
    (:meth:`plain`), what the agent suggests in its own empty input left out: text that only its
    colour tells from a draft, so that a reader of plain rows alone took it for one. Kimi Code's
    ``kimi_screen.plain_rows``: since 2.12.0 it suggests the next prompt there after a turn, and
    the agent read as holding a person's half-typed line, which kept every message out.
    ``None``: the rows with their escapes stripped, nothing left out (Claude Code's readers of its
    box take the rows as captured)."""
    mode_now: Callable[[Sequence[str], RunningSession], str | None] | None = None
    """Why a restart would not bring the session back in the permission mode it is in now, in
    plain words: it is in a plan mode, or a person changed its mode in its window; ``None`` where
    it would, or nothing says. Read off this screen and the session's own records (UM1:
    ``services.one_model``). ``None`` for an agent that has no modes to lose."""

    def plain(self, rows: Sequence[str]) -> list[str]:
        """``rows`` as captured as the plain rows each reader of plain rows here takes:
        :attr:`plain_on_screen`, else their escapes stripped (:func:`plain_rows`)."""
        read = self.plain_on_screen
        return plain_rows(rows) if read is None else read(rows)

    def rows_now(
        self, text: Callable[[], Sequence[str]], captured: Callable[[], Sequence[str]]
    ) -> list[str]:
        """The rows on its screen now as :meth:`plain` gives them: off ``text``, which reads them
        as plain text, or, where it tells its own suggestion by its colour
        (:attr:`plain_on_screen`), off ``captured``, which keeps their escapes."""
        return list(text()) if self.plain_on_screen is None else self.plain(captured())

    def at_empty_prompt(self, rows: Sequence[str]) -> bool:
        """Whether ``rows`` show the agent at its EMPTY prompt: :attr:`idle_on_screen`, else
        :attr:`idle_prompt_mark` starting its last line; ``False`` with neither."""
        if self.idle_on_screen is not None:
            return self.idle_on_screen(rows)
        mark = self.idle_prompt_mark
        last = next((row.strip() for row in reversed(rows) if row.strip()), "")
        return bool(mark) and last.startswith(mark or "")

    @property
    def reads_empty_prompt(self) -> bool:
        """Whether its empty prompt is read off its screen at all (:attr:`idle_on_screen` or
        :attr:`idle_prompt_mark`): Remote's agent actions read a pane by it, and only by it."""
        return self.idle_on_screen is not None or bool(self.idle_prompt_mark)

    def ready(self, rows: Sequence[str]) -> bool:
        """Whether ``rows`` show it ready for a typed line: its :attr:`ready_on_screen`, else
        its empty prompt (:meth:`at_empty_prompt`) with no turn running on it
        (:attr:`working_on_screen`); ``False`` for an agent that reads none of them."""
        if self.ready_on_screen is not None:
            return self.ready_on_screen(rows)
        working = self.working_on_screen
        return self.at_empty_prompt(rows) and not (working is not None and working(rows))

    def drawn(self, rows: Sequence[str]) -> bool:
        """Whether ``rows`` show its prompt drawn, a turn running at it or not: its
        :attr:`prompt_on_screen`, else its empty prompt (:meth:`at_empty_prompt`); ``False``
        for an agent that reads none of them."""
        if self.prompt_on_screen is not None:
            return self.prompt_on_screen(rows)
        return self.at_empty_prompt(rows)

    def modal(self, rows: Sequence[str]) -> str | None:
        """What ``rows`` show that a typed line must not go into, in the owner's words: its
        :attr:`modal_on_screen`, else the words of a dialog of its own
        (:attr:`dialog_on_screen`; ``a dialog of its own`` when none are on screen), else the
        question of its prompt (:attr:`screen_prompt`); ``None`` for a screen a line may go
        into, or for an agent that reads none of them."""
        if self.modal_on_screen is not None:
            return self.modal_on_screen(rows)
        if self.dialog_on_screen is not None:
            words = self.dialog_on_screen(rows)
            return None if words is None else words or "a dialog of its own"
        if self.screen_prompt is not None:
            prompt = self.screen_prompt(rows)
            return None if prompt is None else prompt.question
        return None


NO_SCREEN = AgentScreen()
"""The screen of an agent whose adapter reads none (:attr:`AgentAdapter.screen` ``None``)."""


def screen_of(adapter: AgentAdapter | None) -> AgentScreen:
    """``adapter``'s :attr:`~AgentAdapter.screen`, :data:`NO_SCREEN` where it has none (or
    for no adapter at all)."""
    screen = adapter.screen if adapter is not None else None
    return NO_SCREEN if screen is None else screen


# --- events: one vocabulary for every agent's lifecycle hooks -----------------------------

EventKind = Literal[
    "session_start",
    "prompt",
    "stop",
    "session_end",
    "interrupt",
    "attention",
    "tool_done",
    "turn_failed",
    "notification",
]
EVENT_KINDS: tuple[EventKind, ...] = get_args(EventKind)


@dataclass(frozen=True)
class AgentEvent:
    """One native hook call, decoded (:meth:`AgentAdapter.decode_event`).

    ``session_id`` is the agent's own id for the session, ``None`` when the payload
    carries none (the shared services then record what needs no session). The rest is
    what the kind uses: ``prompt`` for ``prompt``; ``source``
    (``startup|resume|clear|compact``) for ``session_start``; ``reason`` for
    ``session_end``; ``stop_hook_active``, the loop guard, for ``stop``; ``error``,
    ``message`` and ``details`` for ``turn_failed``; ``message`` and
    ``notification_type`` for ``attention`` and ``notification``. ``turn_id``, where the
    agent has one, makes a redelivered prompt or stop answer as it did the first time.
    """

    kind: EventKind
    session_id: str | None
    cwd: Path | None = None
    prompt: str | None = None
    transcript_path: str | None = None
    model: str | None = None
    effort: str | None = None
    source: str | None = None
    at_rest: bool = False
    """The ``session_start`` of a session that waits at its prompt after it, as the hook itself
    says: a new one with no first message, or a summary made while no turn ran (source
    ``compact``). One whose hook does not say so works, but for those the capabilities name
    (:attr:`AgentCapabilities.starts_at_its_prompt`)."""
    reason: str | None = None
    stop_hook_active: bool = False
    turn_id: str | None = None
    handed: Literal["tell", "spawn"] | None = None
    """The prompt came in by the agent's message door (:attr:`AgentAdapter.message_door`), not
    by its keyboard, and as what: a message to a running agent, or a spawn's first. One no sender
    is known for is not a person's."""
    own_turn: bool = False
    """``turn_id`` is a turn of the session's own agent, not of a subagent it runs, as the hook
    itself says: the turns an agent that ``orders_its_turns`` orders (Kimi Code numbers each
    agent's turns apart, and a subagent's hooks come under the session's id, #117)."""
    error: str | None = None
    """What failed the turn, in the agent's own word but for two every agent shares:
    ``rate_limit``, its account's limit, and ``model_unavailable``, a model its account does not
    have (``services.needs`` says what mends each)."""
    message: str | None = None
    details: str | None = None
    lifts_at: datetime | None = None
    """When the limit that failed the turn ends, where the provider says so in the error itself
    and not in its words."""
    permission_mode: str | None = None
    """The permission mode a ``stop`` ran under, where the agent's hook says (Claude Code's
    ``permission_mode``): plan mode is no quiet point to compact at (P1 WS-4)."""
    notification_type: str | None = None


def payload_text(payload: Mapping[str, Any], key: str) -> str | None:
    """A non-empty string field of a hook payload, else ``None``."""
    value = payload.get(key)
    return value if isinstance(value, str) and value else None


def payload_cwd(payload: Mapping[str, Any]) -> Path | None:
    cwd = payload_text(payload, "cwd")
    return Path(cwd) if cwd else None


def block_reply(reason: str) -> str:
    """A Stop hook's "keep going" as Claude Code and Codex both read it: the top-level
    ``{"decision": "block", "reason": …}`` object (``services.team.StopDecision``)."""
    import json

    return json.dumps({"decision": "block", "reason": reason})


# --- permissions: one intent, each agent's flags ------------------------------------------

WriteScope = Literal["read_only", "workspace", "full"]
Approvals = Literal["ask", "auto", "never"]


@dataclass(frozen=True)
class PermissionIntent:
    """What an agent may do without asking, in no agent's vocabulary.

    ``write``: ``read_only`` (no edits), ``workspace`` (the project and its worktree)
    or ``full`` (anything). ``approvals``: ``ask`` the human, ``auto`` (the agent's own
    reviewer decides: Claude Code's ``auto`` mode, Codex's ``--approve-for-me``) or
    ``never`` ask (what is not allowed fails). :meth:`AgentAdapter.permission_args` maps
    it; an explicit native flag (``--permission-mode``, ``--sandbox``…) still wins.
    Written ``write:approvals`` (``workspace:auto``).
    """

    write: WriteScope = "workspace"
    approvals: Approvals = "auto"

    @classmethod
    def for_role(cls, role: str) -> PermissionIntent:
        """The built-in intent: a reviewer's seats and Bossman are read-only, every role else
        ``workspace:auto`` (the fleet's ``auto`` mode and Codex's ``--approve-for-me``), which
        an agent with no reviewer of its own runs as ``workspace:ask`` (:func:`stepped_down`)."""
        if harness.only_reads(role):
            return cls("read_only", "auto")
        return cls()

    @staticmethod
    def written(value: str) -> bool:
        """Whether ``value`` is written as an intent (``write:approvals``) rather than in an
        agent's own words (Claude Code's ``auto``, Codex's ``read-only``): no native
        permission value has a colon."""
        return ":" in value

    @classmethod
    def parse(cls, value: str) -> PermissionIntent:
        write, _, approvals = value.strip().partition(":")
        writes, asks = get_args(WriteScope), get_args(Approvals)
        if write not in writes or approvals not in asks:
            raise ValueError(
                f"permission intent must be WRITE:APPROVALS with WRITE one of "
                f"{', '.join(writes)} and APPROVALS one of {', '.join(asks)}, not {value!r}"
            )
        return cls(write, approvals)  # type: ignore[arg-type]

    def __str__(self) -> str:
        return f"{self.write}:{self.approvals}"


@dataclass(frozen=True)
class PermissionArgs:
    """What :meth:`AgentAdapter.permission_args` answers for an intent: the native ``args``,
    and ``notes`` a spawn's receipt says of how the intent was met (``auto`` run as ``ask``
    by an agent with no reviewer of its own, :func:`stepped_down`)."""

    args: tuple[str, ...]
    notes: tuple[str, ...] = ()
    named: str | None = None
    """The agent's own name for the mode ``args`` run it in, where its permission is a mode
    of its own rather than Claude Code's or a sandbox (Kimi Code's ``Ask When Needed
    (--yolo)``): what the Spawn dialog's Permission field calls the intent, offering that
    agent the intents it takes, by these names, in place of Claude Code's modes (KB3). ``None``
    for an agent that names none (the field reads as it did)."""
    env: Mapping[str, str] = field(default_factory=dict)
    """What the intent sets in the agent's environment, for an agent with no flag for a part
    of it (Kimi Code's ``read_only``: no flag keeps it from writing files without its Plan
    mode, which waits for a person; its ``PreToolUse`` hook reads this and refuses its
    file-writing tools). A fleet spawn carries it into the window (``fleet.permission_flags``)."""


def stepped_down(
    capabilities: AgentCapabilities, label: str, intent: PermissionIntent
) -> tuple[PermissionIntent, tuple[str, ...]]:
    """``intent`` as an agent without a reviewer of its own (``capabilities.approves_for_me``)
    can run it: ``auto`` approvals become ``ask``, the human deciding what the reviewer would
    have, with the note that says so; every other intent as it is. The built-in intent is
    ``workspace:auto`` for every role but the reviewer's (:meth:`PermissionIntent.for_role`),
    so such an agent is not refused for every role."""
    if intent.approvals != "auto" or capabilities.approves_for_me:
        return intent, ()
    asked = PermissionIntent(intent.write, "ask")
    return asked, (f"{label} has no reviewer of its own: {intent} runs as {asked}",)


@dataclass(frozen=True)
class SandboxWrites:
    """What a sandboxed session may write: ``writable`` roots, with ``read_only`` paths
    within them held read-only (the more specific path wins, as Codex's profile rules it).
    Of the roots, ``workspace`` is the session's directory and ``temporary`` the
    temporary directories every such sandbox writes; the rest were added (a directory
    given it, a writable root, a profile's ``write`` path)."""

    writable: tuple[Path, ...]
    read_only: tuple[Path, ...] = ()
    workspace: Path | None = None
    temporary: tuple[Path, ...] = ()

    def root_of(self, path: Path) -> Path | None:
        """The most specific of :attr:`writable` that holds ``path``, or ``None``."""
        holding = [root for root in self.writable if path == root or path.is_relative_to(root)]
        return max(holding, key=lambda root: len(root.parts), default=None)

    def may_write(self, path: Path) -> bool:
        """Whether a write at ``path`` is allowed: under a writable root, and under no
        read-only path more specific than that root."""

        def depth(root: Path) -> int | None:
            return len(root.parts) if path == root or path.is_relative_to(root) else None

        best = max((d for root in self.writable if (d := depth(root)) is not None), default=None)
        if best is None:
            return False
        return not any((d := depth(root)) is not None and d > best for root in self.read_only)


def store_dir() -> Path:
    """The aisquare home a launch from this process gives its agent, and so the store the
    agent's ``aisquare`` calls open: what :meth:`AgentAdapter.store_access` makes reachable."""
    home = paths.expand_user(paths.aisquare_home())
    try:
        return home.resolve()
    except (OSError, RuntimeError):
        return home.absolute()


def store_read_only(store: Path) -> tuple[Path, ...]:
    """What under the aisquare home ``store`` a sandboxed agent may read and not write: all
    of it, the store's database first. So nothing a process in its sandbox writes reaches
    the board, the launch records, the census, the config, the account homes, the model
    probe's cache or anything else there, and nothing there that chooses what runs outside
    the sandbox (a replay, a kill, a typed line, a launch, a model or an account, a
    worktree removal, a paste) can have been written from inside one. The one path there
    the sandbox may write is its own launch's broker inbox
    (:meth:`AgentAdapter.broker_access`), whose requests the broker runs only from its
    whitelist, as the launch's own sessions (``services.store_broker``), beside the
    launch's reports and, for a manager, the directory of the state file its cycle hands
    it (``services.store_broker.own_state_dir``), whose state file aisquare reads back to
    that manager alone (its start pack) and runs nothing from."""
    return (store,)


def prepare_store(store: Path) -> None:
    """Make the store its profile names before the agent starts, and the launch records'
    directory (``launch_seal.ensure_dir``): a fleet agent's own record was written before
    its window started, and an agent that sandboxes its tools is not started without one.
    The broker's inbox, the profile's one writable path there, is made by
    ``services.store_broker.start_for_launch``, as a manager's own state directory is. A
    path the profile names that does not exist is no harm: measured on 0.162.1 in a real
    turn (the worktree layout, a path inside the workspace and outside every writable root,
    an absent parent too), the sandbox shows it as an empty read-only mount point and leaves
    nothing on the host (review r11 of #113, finding 3). Never raises."""
    from aisquare.core import launch_seal

    with suppress(OSError):
        store.mkdir(parents=True, exist_ok=True)
    launch_seal.ensure_dir()


# --- version probe, hooks switch, plugin route ---------------------------------------------


_VERSION_TOKEN = re.compile(r"\d+(?:\.\d+)+[0-9A-Za-z.+!-]*")


def version_in(output: str) -> str | None:
    """The first dotted version in what a ``--version`` printed (``codex-cli 0.162.1``,
    ``2.1.250 (Claude Code)``, aisquare's own), or ``None`` when it printed none."""
    match = _VERSION_TOKEN.search(output)
    return match.group(0) if match else None


def _release(version: str) -> tuple[tuple[int, ...], bool] | None:
    """``version``'s dotted numbers, and whether it is their release rather than a
    pre-release of them (``2.10.0-beta.1`` is ``((2, 10, 0), False)``, which semver orders
    below ``2.10.0``; ``+build`` metadata is no pre-release); ``None`` with no numbers."""
    text = version.strip().removeprefix("v")
    match = re.match(r"\d+(?:\.\d+)*", text)
    if match is None:
        return None
    numbers = tuple(int(part) for part in match.group(0).split("."))
    return numbers, not text[match.end() :].startswith("-")


def older_than_least(capabilities: AgentCapabilities, version: str | None) -> bool:
    """Whether ``version``, an installed release, is older than the oldest the agent's
    capabilities name (:attr:`AgentCapabilities.least_version`), as semver orders them: its
    numbers compared (``2.10.0`` is newer than ``2.9.0``, ``2.9`` is ``2.9.0``), and a
    pre-release below its release (``2.9.0-beta.1`` is older than ``2.9.0``). ``False`` with
    no floor, or no version read: an unknown is not called old."""
    least = capabilities.least_version
    found = _release(version) if version is not None else None
    floor = _release(least) if least is not None else None
    if found is None or floor is None:
        return False
    width = max(len(found[0]), len(floor[0]))

    def ordered(release: tuple[tuple[int, ...], bool]) -> tuple[int, ...]:
        numbers, final = release
        return (*numbers, *(0,) * (width - len(numbers)), int(final))

    return ordered(found) < ordered(floor)


def too_old_words(label: str, version: str, least: str) -> str:
    """What the doctor's row and a refused launch say of an older release, in one wording."""
    return f"{label} {version} is too old — rlx drives {least} or newer"


def package_version(binary: str, *, depth: int = 4) -> str | None:
    """The ``version`` of the first ``package.json`` beside or above ``binary``'s real path,
    up to ``depth`` folders up: an npm install's (``…/node_modules/<package>/bin/<binary>``,
    linked from npm's ``bin``). ``None`` with none there. Never raises."""
    return _package_word(binary, "version", depth)


def package_name(binary: str, *, depth: int = 4) -> str | None:
    """The ``name`` in that ``package.json`` (:func:`package_version`): which package an npm
    install of the agent came from."""
    return _package_word(binary, "name", depth)


def _package_word(binary: str, word: str, depth: int) -> str | None:
    import json

    try:
        resolved = Path(binary).resolve()
    except (OSError, RuntimeError):
        return None
    for parent in list(resolved.parents)[:depth]:
        try:
            data: Any = json.loads((parent / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        said = data.get(word) if isinstance(data, dict) else None
        if isinstance(said, str) and said:
            return said
    return None


@dataclass(frozen=True)
class HooksSwitch:
    """What switches every one of an agent's hooks off: the setting, as the operator writes
    it, and the file that sets it (``None``: a launch argument)."""

    setting: str
    path: Path | None = None

    def __str__(self) -> str:
        return f"{self.setting} in {self.path or 'the launch arguments'}"


class HookTrustError(ValueError):
    """Why an agent's record of which hooks it trusts was left as it was
    (:meth:`AgentHookTrust.record_trust`): those hooks stay untrusted, and the agent asks."""


class HookPlace(NamedTuple):
    """Where in a hooks file ``core.agents.install_hooks`` wrote one handler: the event, the
    index of its group in that event's list, and its index in that group's ``hooks``."""

    event: str
    group: int
    handler: int


@dataclass(frozen=True)
class HookTrustLeft:
    """The records of aisquare's trust its agent still holds in a home once aisquare tried to
    take them back (:meth:`AgentHookTrust.trust_left`): the agent's file, the record of each
    hook in it, and the agent's own name for one such record, which what disconnects or
    uninstalls says in the agent's terms (``core.agents.hook_trust_left_note``; review r38 of
    #113, finding 3)."""

    file: Path
    records: tuple[str, ...]
    """Each record, as the agent's file names it (``--json``'s ``trust_left.records``; never
    Codex's word ``tables``, which this agent-neutral field held before review r39 of #113,
    finding 3)."""
    record: str
    """The agent's own name for one record, singular (Codex's: ``[hooks.state] table``)."""


@dataclass(frozen=True)
class DoorPlace:
    """The running session a :class:`MessageDoor` is asked to reach, as its launch record says
    (``core.launch_seal``: never the store's columns, which a sandbox could write)."""

    row_id: str
    """The fleet row's id: one launch of one agent."""
    native_id: str
    """The session, by the agent's own id."""
    home: str | None
    """The config dir it runs under."""


@dataclass(frozen=True)
class DoorAnswer:
    """What came of a message handed to a :class:`MessageDoor`."""

    took: Literal["yes", "no", "maybe"]
    """``yes``: the session has it. ``no``: it has not, and never will, so the caller may send
    it another way. ``maybe``: it was taken and no word of it came back, so a second copy
    must not follow."""
    why: str = ""
    """Why not ``yes``, in the owner's words, to stand after "not handed over:"."""


@dataclass(frozen=True)
class Waiting:
    """What a session took and has not given its agent yet (:meth:`MessageDoor.waiting`): messages
    and rlx's own words for them, oldest first."""

    kept: tuple[str, ...] = ()
    """It has these, and gives them itself in a new launch of its own; a copy has none."""
    lost: tuple[str, ...] = ()
    """No session has these: they end with the launch that took them."""


@dataclass(frozen=True)
class SessionCopy:
    """A copy of a session, made in another account's config dir for the agent to go on in
    (:meth:`AgentAdapter.copy_session`)."""

    native_id: str
    transcript: Path


class MessageDoor(Protocol):
    """How a message reaches a running session past its screen (``AgentAdapter.message_door``):
    the agent's own process takes it, so no dialog on the screen can answer to it and a
    person's half-written draft stays as it is."""

    def root(self) -> Path:
        """Where it keeps one folder a session, named by the agent's own id
        (:attr:`DoorPlace.native_id`): ``services.tidy`` removes those of ended sessions."""
        ...

    def send(self, place: DoorPlace, text: str, *, wait: float) -> DoorAnswer:
        """Hand ``text`` to ``place``'s session, which runs it as a prompt: at once at rest, as
        its next turn while it works. Answers within about ``wait`` seconds, and never raises;
        a message the agent did not take by then is taken back (``no``)."""
        ...

    def interrupt(self, place: DoorPlace, *, wait: float) -> DoorAnswer:
        """End the turn ``place``'s session runs, if one does, as its own key would: what a stop
        asks before the window goes, with nothing typed. Answers as :meth:`send` does."""
        ...

    def compact(self, place: DoorPlace, keep: str, *, wait: float) -> DoorAnswer:
        """Have ``place``'s session compacted, its summary asked to hold ``keep`` too, with
        nothing typed (``services.quiet_compact``; ``capabilities.compact``): ``yes`` once the
        agent has been asked, before the summary is made. Answers as :meth:`send` does."""
        ...

    def waiting(self, place: DoorPlace) -> Waiting:
        """What ``place``'s session took and has not given its agent yet, for the one that goes on
        in its place. ``ValueError`` where it cannot be read, and why."""
        ...

    def shut(self, place: DoorPlace) -> AbstractContextManager[None]:
        """Held while ``place``'s session is given up for one in its place: whoever sends to it
        meanwhile, from any process, is answered ``no``. One on its way is waited for first
        (``TimeoutError`` where that takes too long). Its turn can be ended all the same."""
        ...


class AgentHookTrust(Protocol):
    """How an agent that runs a hook only once it is trusted (``capabilities.
    requires_hook_trust``) records that aisquare's own are: ``AgentAdapter.hook_trust``.

    Only the handlers ``core.agents.install_hooks`` generated in that call are ever named to
    it, by where it wrote them (:class:`HookPlace`), never a handler picked by what its
    command looks like: a command anyone can write that looks like aisquare's, in an event
    aisquare does not install, was trusted and ran unreviewed (SMOKE12 O3 reopen, seq
    10437). It keeps a record of what it wrote, so it takes back exactly that and never
    touches a record of the human's."""

    def record_trust(
        self,
        home: Path,
        settings_path: Path,
        settings: Mapping[str, Any],
        written: Sequence[HookPlace],
    ) -> list[str]:
        """Make the agent's record of aisquare's trust in config dir ``home`` exactly the
        handlers at ``written`` in ``settings`` (its hooks file, at ``settings_path``): each
        recorded where and as the agent records a human's yes, and each record aisquare made
        for a handler not among them taken back; ``()`` takes back every one (``agents
        disconnect``, uninstall). A record the human made is never overwritten nor taken
        back: its hook stays theirs to review. The records written or taken back; raises
        :class:`HookTrustError` saying why the agent's file was left as it was."""
        ...

    def trust_in_force(self, home: Path, settings_path: Path, settings: Mapping[str, Any]) -> bool:
        """Whether the last :meth:`record_trust` named handlers that are still at their places
        in ``settings`` as they were, each alone in its group (no handler beside it that the
        record does not trust), and the agent's record trusts every one of them: what
        ``core.agents.integration_readiness`` reads as ``trusted``. Read-only; never raises."""
        ...

    def trust_left(self, home: Path) -> HookTrustLeft | None:
        """The records aisquare made in config dir ``home`` that the agent's file still holds
        as aisquare wrote them, ``None`` with none: what ``agents disconnect`` and uninstall
        name where :meth:`record_trust` could not take them back (a read-only file), where
        they had left them in silence (r37, finding 8). Read-only; never raises."""
        ...


@dataclass(frozen=True)
class PluginInstall:
    """The aisquare plugin, installed in one config directory and enabled there (user
    scope) or in one repository (project and local scope)."""

    config_dir: Path
    version: str | None
    """What the agent's install record says; ``None`` when it records none."""
    scope: str = "user"
    """``user``, or ``project``/``local``: the scope the plugin was installed at."""
    project: Path | None = None
    """The repository a project- or local-scope install is enabled in; ``None`` at user scope."""
    trusted: bool = True
    """Whether the agent runs the plugin's hooks: Codex runs none until ``/hooks`` trusts
    them; an agent that never asks always does."""


class AgentPlugin(Protocol):
    """The no-installer route: an aisquare plugin whose hooks run ``aisquare hook`` and
    stand down where the agent's hooks file already runs aisquare's. Read-only; never
    raises. ``config_dir`` ``None`` is the dir a session from this shell reads."""

    stands_down_per_event: bool
    """The plugin's launcher stands down only for the events the hooks file already runs
    (Claude Code's), so it covers a partial install; otherwise it stands down beside any
    of our hooks there whose program can start (``core.agents.plugin_stands_down``), and
    a partial install is not covered."""

    def supported(self) -> bool:
        """Whether the plugin's hooks can run on this platform."""
        ...

    def installed(self, config_dir: Path | None) -> PluginInstall | None:
        """The user-scope install that ``config_dir`` enables, else ``None``."""
        ...

    def repo_installs(self, config_dir: Path | None) -> list[PluginInstall]:
        """Project- and local-scope installs recorded in ``config_dir`` whose repository
        still enables them."""
        ...

    def repo_install_here(self, config_dir: Path | None, cwd: Path | None) -> PluginInstall | None:
        """The repository install a session of ``config_dir`` started in ``cwd`` loads."""
        ...

    def command(
        self, verb: str, config_dir: Path, *, scope: str = "user", project: Path | None = None
    ) -> str:
        """The agent's own ``plugin <verb>`` command line for that install, to paste."""
        ...


class AgentMcpRegistration(Protocol):
    """An MCP server the agent keeps in its own config and its own CLI puts there at user
    scope: what ``install.sh --with chrome-devtools`` registers with every agent the run sets
    up (``core.agent_adapters.mcp_servers``). The CLI writes the file, never aisquare, so its
    layout stays the agent's; :meth:`registered` only reads it. Never raises."""

    def add_args(self, name: str, command: Sequence[str]) -> tuple[str, ...]:
        """The arguments after the agent's binary that register ``command`` as ``name``."""
        ...

    def remove_args(self, name: str) -> tuple[str, ...]:
        """The arguments after its binary that take ``name`` out again."""
        ...

    def registered(self, home: Path, name: str, package: str) -> bool:
        """Whether config dir ``home`` has a server called ``name``, or one that starts
        ``package`` under another name: an install then leaves it as it is."""
        ...


class AgentHooksFile(Protocol):
    """An agent's hooks file in a format of its own, read and written as the one document
    ``core.agents`` edits: its other settings as they are, and ``hooks`` an object of each
    event's groups, ``{"matcher"?, "hooks": [handler, …]}`` (Claude Code's ``settings.json``
    shape, which Codex's ``hooks.json`` shares). Kimi Code's ``config.toml`` holds its hooks
    as ``[[hooks]]`` tables, one handler each, beside every other setting it has. Each method
    raises ``ValueError`` for text it cannot read or keep."""

    def read(self, text: str) -> dict[str, Any]:
        """``text`` as the shared document; ``{}`` for none."""
        ...

    def write(self, text: str, settings: Mapping[str, Any]) -> str:
        """The file's text once it holds ``settings``, from its current ``text``: what it
        held beside the hooks, comments and order included, as it was."""
        ...

    def take_back(self, path: Path) -> None:
        """What the agent's home keeps of rlx's beside its hooks, taken back out as they go
        (``agents disconnect``, uninstall), its hooks file at ``path``: Kimi Code's launch
        settings, where a launch wrote them and they read as it did. A file it cannot read or
        write is left as it is."""
        ...


@dataclass(frozen=True)
class LooserMode:
    """A setting outside a launch's arguments that runs it looser than they ask
    (:meth:`AgentHomeMode.looser`): the ``setting`` as its file spells it, the ``path`` of
    that file, whether it is the home's own (``pinnable``: a slot rlx made is rlx's to set
    right) or a machine's policy, which no launch overrides, and the setting that asks
    (``asking``), as the file would spell it."""

    setting: str
    path: Path
    pinnable: bool
    asking: str


class AgentHomeMode(Protocol):
    """For an agent that no flag puts in a mode that asks: the home's setting a launch with
    no mode flag of the agent's runs in, the mode an ``ask`` intent gives it (Kimi Code's
    ``default_permission_mode`` in ``config.toml``, which its own ``/yolo`` writes). A spawn
    asks it of the home its window starts in, and never runs an ``ask`` intent looser."""

    def looser(self, home: Path, args: Sequence[str]) -> LooserMode | None:
        """What would run a launch with ``args`` in ``home`` looser than asking: ``None`` where
        ``args`` name a mode of the agent's own, or nothing does (it asks)."""
        ...

    def pin(self, home: Path) -> str:
        """``home``'s own setting put at asking, the rest of its file as it was; the note that
        says so. ``OSError`` or ``ValueError`` where it cannot be."""
        ...

    def resume_note(self, home: Path, args: Sequence[str], session_id: str) -> str | None:
        """The line a restart's receipt says of a session ``session_id`` of ``home`` resumed
        with ``args``, where the agent brings back the mode the session last ran in rather
        than the one ``args`` ask for: that mode, named where it can be read. ``None`` where
        ``args`` set the resumed session's mode themselves."""
        ...


CallAsk = Literal["tool", "question", "plan", "subagent"]
"""What a pending call waits on the human for (:meth:`AgentTranscript.call_asks`)."""

AnswerKind = Literal["permission", "question", "plan"]
"""The cards a phone answers with keys (:meth:`AgentTranscript.answer_keys`)."""

HoldsOpen = Literal["session", "alone", "clients"]
"""How a process of the agent's holds the transcripts it writes (:meth:`AgentTranscript.
held_open`): for as long as its own session lives, itself or through a ``clients`` process it
may be a client of (``session``: a TUI), the same but never any such process's client
(``alone``: one that runs embedded, an ``exec``, or a command that runs no thread of such a
process's, Codex's own ``app-server``, ``exec-server`` or ``login``), or for the clients it
serves, and on after they quit (``clients``: each process of Codex's managed app-server
daemon). Each holds what it has open: a client of a ``clients`` one that runs (one connected
to its socket, or where that cannot be told a ``session`` one) is named before it, never an
``alone`` one that holds nothing of it, and a ``clients`` one is named only when it holds the
conversation itself, its refusal saying how it lets go (:meth:`AgentTranscript.server_note`)."""


@dataclass(frozen=True)
class AnswerKey:
    """One quick answer a card offers: its label, and the tmux key names it sends."""

    label: str
    keys: tuple[str, ...]


@dataclass(frozen=True)
class FirstEdit:
    """A session's "before the first edit" figures, as its usage row reports them
    (:attr:`UsageScan.first_edit`): whether it has made its first edit (Claude Code's
    ``Edit``/``Write``/``NotebookEdit``/``MultiEdit``, Codex's ``apply_patch``), the raw and
    cost-weighted tokens of every request up to and including the one that made it, and the
    tool calls before it."""

    edited: bool = False
    tokens: int = 0
    weighted: float = 0.0
    tool_calls: int = 0

    def as_dict(self) -> dict[str, Any]:
        """As ``usage_session.usage["first_edit"]`` stores them (``claude_usage.ScanState``'s
        ``first_edit()``)."""
        return {
            "edited": self.edited,
            "tokens": self.tokens,
            "weighted": self.weighted,
            "tool_calls": self.tool_calls,
        }


@dataclass(frozen=True)
class UsageScan:
    """What one scan of a session's transcript found (:meth:`AgentTranscript.usage`): the
    tokens, tool calls and traces of what was appended since the last (``delta``, a
    ``core.usage.Usage``), the state to hand the next scan (``state``, the reader's own text,
    stored as it is), and the session's first-edit figures so far (``first_edit``)."""

    delta: Usage
    state: str
    first_edit: FirstEdit


@dataclass
class TurnChunk:
    """One stretch of a transcript a sweep reads as a turn: the work between two human
    prompts, cut where the local day changes. ``ended_at`` is the timestamp of the last
    request in it (ISO-8601 UTC, as the transcript writes it)."""

    ended_at: str
    usage: Usage


@dataclass(frozen=True)
class TurnsScan:
    """What one scan of a session's transcript found, cut into its turns
    (:meth:`AgentTranscript.turns`): the turns, oldest first, and the scan they are cut from
    (``scan``: its ``delta`` the whole of them, usage no turn holds included, the state to
    hand the next scan, which :meth:`AgentTranscript.usage` takes too, and the first-edit
    figures)."""

    turns: tuple[TurnChunk, ...]
    scan: UsageScan


@dataclass(frozen=True)
class PromptRecord:
    """The prompts an agent's own record says its sessions ran
    (:meth:`AgentAdapter.first_prompts_since`)."""

    prompts: tuple[str, ...]
    """As typed, in the order their sessions began."""
    own: bool
    """Whether every one of them is this row's agent's, the record having told its sessions
    from other sessions' in the same folder on the same account home (Codex's rollouts, by the
    process that holds each: ``core.process_table``). ``False`` when it could not: a prompt
    may be another session's, so a listing takes the row for the first message's own words
    alone and for no other prompt (``services.fleet``)."""


# --- who steered: a transcript's facts (SCOPE #113 092 row 10) ----------------------------------

FactKind = Literal["p", "c", "i", "d", "e"]
"""What a :class:`TranscriptFact` says, as ``aisquare outcomes``' cache spells it: one of the
``FACT_*`` names below."""

FACT_PROMPT: Literal["p"] = "p"
"""A message that opened a turn, its :data:`PromptClass` the fact's ``detail``."""
FACT_CONTINUATION: Literal["c"] = "c"
"""A Stop hook that kept the turn going (Claude Code's ``Stop hook feedback:`` entry, Codex's
``<hook_prompt hook_run_id="stop:…">`` message)."""
FACT_INTERRUPT: Literal["i"] = "i"
"""The person stopped it while it worked (Esc): Claude Code's ``[Request interrupted by
user]``, Codex's ``turn_aborted`` ``interrupted``."""
FACT_DENIAL: Literal["d"] = "d"
"""The person refused a tool at its permission prompt. The interruption that refusal makes
(Claude Code's ``… for tool use``, the turn Codex's refusal stops) is the same act and no
:data:`FACT_INTERRUPT`."""
FACT_EDIT: Literal["e"] = "e"
"""A file the agent edited, named (absolute, as the agent wrote it) in the fact's ``detail``:
Claude Code's ``Edit``, ``Write``, ``MultiEdit`` or ``NotebookEdit``, Codex's ``apply_patch``."""

PromptClass = Literal["text", "wake", "notice", "command"]
"""Who a prompt is by its words, what infers a turn's origin where none was recorded
(``services.outcomes``): ``text``, words; ``wake``, the fleet's nudge
(``core.prompt_origin.WAKE_TEXT``, an agent's); ``notice``, the agent telling itself a
background task ended (Claude Code's ``<task-notification>``); ``command``, a slash command a
person typed that the agent records as a message (Claude Code's harness blocks)."""


@dataclass(frozen=True)
class TranscriptFact:
    """One fact of a session's transcript that says who steered it
    (:meth:`AgentTranscript.facts`): when (``at``, ISO-8601 UTC as the transcript writes it,
    as :attr:`TurnChunk.ended_at` is), what (``kind``, a :data:`FactKind`) and its detail (a
    prompt's :data:`PromptClass`, an edit's file; ``""`` for the rest)."""

    at: str
    kind: FactKind
    detail: str = ""


class EndedTurn(NamedTuple):
    """A turn that is over (:meth:`AgentTranscript.ended_turn`)."""

    turn: str
    """Its id, as the agent's hooks name it."""
    how: str
    """``completed``, ``failed``, ``cancelled``, or the agent's own word."""


class AgentTranscript(Protocol):
    """One agent's session transcript (the path its hooks report, ``TeamSession.
    transcript_path``), read for Remote: the needs-you scan's facts
    (``services.remote_needs``) and the Transcript tab's pages (``services.transcript``).

    ``services.transcript`` opens the file (a regular one only, never a pipe), bounds what
    is read of it and pages it; the reader decodes the agent's own records, from its lines
    (:meth:`records`: one JSON object a line by default, or one a later line patches), each
    record's ``timestamp`` ISO 8601 (:func:`~aisquare.core.agent_adapters.transcripts.
    record_time`). The shared shapes are in ``core.agent_adapters.transcripts``.
    """

    speaker: str
    """How a page names the agent's own turns: ``* <speaker>`` (``claude``, ``codex``)."""

    def held_open(self, args: Sequence[str]) -> HoldsOpen | None:
        """How the process run with ``args`` (``ps``'s words, any process's) holds the
        transcripts the agent writes open (:data:`HoldsOpen`): ``None`` for a process that is
        not the agent's, told by what it runs (:func:`process_executable`) and never by a word
        in its arguments (a shell or a tmux server that mentions the agent), and for one that
        holds none (Claude Code's, whose session registry says who runs one). Codex's native
        binary holds its rollout for as long as its session lives (``lsof`` on 0.164.0), each
        process of its managed app-server daemon (``codex app-server … --managed-daemon`` and
        ``codex app-server daemon pid-update-loop``, run from ``<CODEX_HOME>/packages/
        app-server-daemon/``, where a ``codex`` started with no arguments runs its thread) for
        its clients and minutes after the last one quit, and a ``codex`` that runs embedded
        (``-c``, ``--search``, ``exec``…) or runs no thread of the daemon's (its own
        ``app-server``, ``exec-server``, ``login``…) is never its client. ``fleet adopt``
        asks the process table (``core.process_table``) then whether a process of the
        agent's holds a conversation whose arguments name no session (a fresh start). Never
        raises."""
        ...

    def server_note(self, run: Sequence[str]) -> str:
        """What ``fleet adopt``'s refusal says of a process of the agent's that holds a
        conversation for the clients it serves (:meth:`held_open`'s ``clients``), named as its
        holder because no client of the agent's runs: what it is, how it lets go and what to
        do. ``run`` runs the agent's binary on the conversation's account (``aisquare accounts
        run <slot>``), the way to give any command of the agent's it names, written with
        ``core.shell_line.command_line``. Codex's: its background app-server, how long it
        keeps a thread, and ``codex app-server daemon stop``. ``""`` for an agent with no such
        process, which is never asked."""
        ...

    def conversations(self, home: Path) -> Iterator[tuple[str, Path]]:
        """Each conversation the agent keeps under config dir ``home``: its native id and its
        transcript, what ``fleet adopt`` lists and looks a session up among (Claude Code's
        ``projects/<folder>/<id>.jsonl``, a subagent's one level further down being no
        conversation of its own; Codex's ``sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl``).
        Reads names, opens no file; none where ``home`` cannot be listed. Never raises."""
        ...

    def compressed(self, home: Path) -> Iterator[Path]:
        """Each transcript under config dir ``home`` that the agent keeps compressed, which this
        reader does not read and :meth:`conversations` does not list, by the path it has when it is
        plain (what a scan's state names it by): Codex's ``rollout-….jsonl.zst``. ``metrics stats``
        and ``metrics backfill`` say how many sessions are not counted for it
        (``usage_stats.compressed_sessions``). Reads names, opens no file. Never raises."""
        ...

    def opening(self, file: Path) -> tuple[str | None, str | None]:
        """``(cwd, first prompt)`` from the head of the transcript ``file``: the folder the
        session ran in and the first thing the human typed, as typed (never the agent's own
        context, a command's wrapper, a meta line or a tool's result); ``None`` for what its
        first ``transcripts.OPENING_LINES`` lines lack. Nothing further is read, and nothing
        of it is kept. Never raises."""
        ...

    def tail_facts(self, file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
        """What the end of the transcript says (SPEC §4.3): the calls still waiting for their
        result, the newest record's kind (``TranscriptTail.newest``), the agent's newest
        words, and ``cut_at`` = ``written`` (the file's mtime) for a walk that ran out of
        ``budget`` bytes back from ``size``, or of ``transcripts.TAIL_RECORDS``, before it saw
        the newest model response whole, while that response calls tools and the turn has
        not ended (a call of it may still wait unseen). A turn seen to end (its last
        words, an interruption) waits on nothing however much is unread. Reads only the
        tail (``transcripts.lines_backwards``), a line past ``transcripts.MAX_LINE`` off its
        bytes alone; may raise ``OSError``."""
        ...

    def records(
        self, lines: Iterable[tuple[int, bytes]], ahead: Iterable[tuple[int, bytes]] = ()
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        """The transcript's records from its ``lines``, newest first as they are given
        (``transcripts.lines_backwards``: ``(offset, line)``), each at its line's offset, and
        ``None`` for a line that is no record of its own: one that does not parse, or a later
        line of another record's (Gemini CLI's ``{"$patch": …}`` that brings a tool call its
        result), which it folds into that record before handing it on. What the Transcript
        tab's pager reads (``services.transcript.read_page``) and a reader's own tail walk may.
        ``ahead`` is the lines after the first of ``lines``, oldest first
        (``transcripts.lines_forward``), read only as far as the reader asks: the pager's are
        the newer pages', where a later line of a record on this page may sit, and a reader
        that folds one reads on through them until it has it. Nothing of ``ahead`` is
        yielded. ``transcripts.one_per_line`` for one whole record a line (Claude Code's,
        Codex's), which reads nothing ahead."""
        ...

    def page_lines(self, record: dict[str, Any], width: int) -> list[str]:
        """One record as the page's terminal lines, wrapped to ``width`` columns: the human's
        words under ``transcripts.YOU``, the agent's under ``transcripts.speaker_line``, a
        call as one dim line (a question or a plan in full); ``[]`` for a record that is
        not conversation (results, thinking, the agent's own injected context)."""
        ...

    def call_asks(self, tool: PendingTool) -> CallAsk:
        """What a pending call waits on the human for: ``question`` (its dialog is the call
        itself; ``input["questions"]`` holds them as ``AskUserQuestion`` does: ``header``,
        ``question``, ``multiSelect``, ``options`` of ``label`` and ``description``),
        ``plan`` (``input["plan"]``, a plan to approve), ``subagent`` (a sub-agent runs
        inside it, and a prompt while it is pending is the sub-agent's) or ``tool`` (a
        permission prompt, when the board's attention says one is up)."""
        ...

    def call_mark(self, tool: PendingTool) -> str | None:
        """What the agent's prompt for the call shows of it (a command, a file's base name, a
        question's words), by which the needs scan tells which of several pending calls
        a dialog on screen is for; ``None`` for a call whose prompt is not known to."""
        ...

    def answer_keys(self, kind: AnswerKind, options: int = 0) -> tuple[AnswerKey, ...]:
        """The quick answers of a card of ``kind`` on this agent's dialog: for ``question``,
        first the key that picks each of its ``options`` (in their order; the card labels
        them), then the rest. ``()`` where the agent has no such dialog."""
        ...

    def usage(self, file: Path, state: str | None) -> UsageScan | None:
        """What the transcript ``file`` (its hooks' ``transcript_path``) added since ``state``,
        the last scan's (``None``: read it from the start): each model request's tokens once,
        by model, priced off the agent's ``price_table``, the tool calls, the characters
        aisquare's hooks put in front of the model and every sign aisquare reached the session
        (:class:`UsageScan`). Reads only the complete lines appended since; a rewritten file
        again from its start, counting what is newer than the last scan read; a second call
        with the state the first returned adds nothing. What a Stop or a session's end records
        (``services.metrics.record_usage``). ``None`` for an agent whose transcript holds no
        token record, for which nothing is recorded (never a session of 0 tokens). Never
        raises: a file that cannot be read, or a record it cannot, reads as nothing."""
        ...

    def ledger(
        self, file: Path, *, since: datetime | None, until: datetime | None
    ) -> SessionLedger:
        """The token ledger's counts of the transcript ``file`` (``core.ledger``: requests and
        their input split, the baseline, context sizes, wakes, deltas, compactions and tool
        calls), from what was written in ``[since, until]``: what ``metrics ledger`` prints
        for a session of this agent (#296's WS-0). Never raises; a line it cannot parse is
        counted as skipped."""
        ...

    def context_tokens(self, file: Path) -> int | None:
        """How large the session's context is now (the last request's input), or ``None``
        when the transcript holds no request: what the quiet-point compaction weighs."""
        ...

    def compacted_since(self, file: Path, since: datetime) -> bool:
        """Whether the transcript says the session was compacted at or after ``since``: the
        quiet-point compaction's acknowledgement for an agent whose compaction fires no hook."""
        ...

    def who_typed(self, file: Path | None, at: datetime, size: int | None) -> Prompted:
        """Whether a person typed the prompt whose hook ran at ``at``, whether it began a turn,
        and when the agent read it, or that it has not yet
        (:class:`~aisquare.core.agent_adapters.transcripts.Prompted`): the agent's own schedule
        starts a turn as a person does, its hook is not told, and it runs as a message is sent,
        however long that waits. ``file`` is the session's transcript, ``size`` bytes long as
        that hook ran (either may be unknown). The prompt is known by its time alone: aisquare
        keeps nothing of its words. Asked once the prompt matters, never in its hook: an agent
        may write it down only after that has passed. An agent that does not write it down says a
        person did; one that does, and whose file does not say, says that it cannot be told.
        Reads little of a long file (``transcripts.asked_at``). Never raises."""
        ...

    def reply_since(self, file: Path, since: datetime | None) -> str | None:
        """The agent's words since the transcript's newest prompt of the human's: every
        message of the turn that answers it, in order, joined by newlines (a call's own
        records are no words), for the captain's reply to what the owner just said. ``""``
        is an answer without words. ``None`` with no prompt, while nothing of the agent's
        follows it, or when it is older than ``since`` (when it was said: the words have not
        reached the transcript yet; a prompt with no time counts). Reads back from the end,
        far enough to find that prompt behind one turn's tool results. Never raises."""
        ...

    def background_work(self, file: Path, since: datetime | None) -> list[str]:
        """The ids of the work the session's turns left running in the agent's own process,
        which an ``/exit`` would kill and a resumed conversation would wait on for good:
        Claude Code's background Bash, ``Monitor``, background subagent or forked skill
        (``core.transcripts.background_running``), Codex's exec sessions its turns left open.
        ``since`` leaves out what was started before it, the start of the process that runs
        the agent now (a restart or a switch resumes the conversation, not the work). A shape
        it does not know counts as running until it is seen to end. What ``[accounts]
        before_limit`` asks before it moves an agent (``services.hooks``). Reads the whole
        transcript a line at a time; ``OSError`` when it cannot be read."""
        ...

    def activity_since(self, file: Path, offset: int) -> bool:
        """Whether the transcript shows a turn begun after byte ``offset`` (its size at a turn
        end), or one about to begin: a prompt, a notice, a queued message taken or the
        agent's own words, not what the agent writes at an idle prompt (its settings, a
        background command's end). A file shorter than ``offset`` (rewritten) counts as
        begun, and so does a line too long to read. What ``[accounts] before_limit`` asks
        between the turn end it looked at and its move. ``OSError`` when it cannot be read."""
        ...

    def ended_turn(self, file: Path) -> EndedTurn | None:
        """The newest turn of the session's own agent where it is over, and how it ended;
        ``None`` while one runs, where none is found, or the file cannot be read. What says which
        turn a hook that does not name it ended (Kimi Code's ``StopFailure``, and its
        ``Interrupt``, which does not say whose the turn is; ``services.agent_events``). ``None``
        always for an agent whose hooks are waited for or say it themselves."""
        ...

    def turns(
        self, file: Path, state: str | None, day_of: Callable[[str], str]
    ) -> TurnsScan | None:
        """:meth:`usage`, cut into the turns the transcript holds, for a reader that was not
        there at each Stop (the usage sweep over transcripts no hook watched,
        ``services.usage_stats``): a turn is what lies between two of the human's prompts (not
        the agent's own context, a tool's result or a summary), cut too wherever
        ``day_of(timestamp)`` changes, so a turn over midnight is charged to each day what was
        spent in it; a stretch with no request carries over into the next. The turns and what
        no turn holds sum to what :meth:`usage` reads of the same bytes, and the state is the
        one it takes: the sweep and the Stop hook read on from each other. ``None`` where
        :meth:`usage` is. Never raises."""
        ...

    def related_files(self, file: Path) -> Sequence[Path]:
        """The other files of the session whose transcript is ``file``, which what is read of
        the session reads with it (:meth:`facts`, by ``services.transcript_facts``), in a
        stable order: Claude Code's subagents' JSONL files, ``<session>/subagents/*.jsonl``
        beside it. ``()`` for an agent that keeps a session in its one file (Codex's: a
        subagent of its runs a thread, and writes a rollout, of its own, which names its
        session: :meth:`parent_session`). Lists a folder at
        most, never reads a file: a week of sessions is asked. Never raises: a folder that
        cannot be listed holds none."""
        ...

    def parent_session(self, file: Path) -> str | None:
        """The native id of the session whose subagent wrote ``file``, a transcript
        :meth:`conversations` lists, when a subagent did: such a file is never a session of
        its own, and the usage sweep counts what it holds under that session, as turns of an
        agent's (``services.usage_stats``). Codex's: a rollout whose ``session_meta`` says
        ``source`` ``{"subagent": …}`` and names its ``parent_thread_id`` (0.166.0's
        ``--approve-for-me`` reviewer, ``thread_source`` ``guardian_review``). ``None`` for a
        session's own transcript, and for an agent whose subagents' files no
        :meth:`conversations` lists (Claude Code's, under ``<session>/subagents/``, read with
        the session's: :meth:`related_files`). Reads the file's first few kilobytes at most:
        every transcript of every home is asked at each sweep. Never raises: a file that
        cannot be read is a session's own."""
        ...

    def facts(self, file: Path, start: int) -> tuple[Sequence[TranscriptFact], int]:
        """What the transcript ``file`` says of who steered its session, read from byte
        ``start`` (``0``: its start): each prompt that opened a turn, continuation, interrupt,
        denial and edit (:class:`TranscriptFact`), oldest first, and the offset to read on
        from. ``aisquare outcomes`` reads a week of transcripts so, each from where it got to
        last (``services.transcript_facts``), and a gigabyte of them is read once: only the
        complete lines from ``start`` are read, the offset is past the last of them (a line
        still being written is read next time), or no further than a record whose fact a
        later line decides (Codex's call at its approval), so no fact is found twice.

        **The file is append-only, one record per line.** An offset at or above ``start`` is
        read as an append: the facts it gives are added to those found before. A file
        shorter than ``start`` was rewritten and is read from its start, the offset then
        below ``start``, which drops what was found before; so a reader of a format the agent
        rewrites whole in place returns an offset below ``start`` each time it reads it again.

        ``file`` may be one :meth:`related_files` names (a subagent's), which adds its edits
        and denials alone: the reader tells its own from the session's. ``((), start)`` for a
        file it cannot read, and for an agent whose transcript says none of it. Never
        raises."""
        ...


@dataclass(frozen=True)
class PriceTable:
    """One agent's model prices (:attr:`AgentAdapter.price_table`): each model its sessions
    run, at its list price in USD per million tokens (``core.pricing.Price``), keyed by
    :attr:`canonical`'s spelling of a model id, read off :attr:`source` on :attr:`as_of`.
    A model it does not list is unpriced, never priced like its neighbour: its tokens are
    counted and reported apart (``core.pricing``). An agent's figure is its API's list
    price whatever its login pays with (a plan's credits), as Claude Code's is."""

    as_of: str
    """The day the prices were read (``YYYY-MM-DD``)."""
    source: str
    """Where they were read: a page, a file of the agent's own, and how."""
    prices: Mapping[str, Price]
    canonical: Callable[[str], str]
    """A model id as :attr:`prices` keys it (no date, no provider prefix, no context-window
    suffix): every key of :attr:`prices` is its own canonical spelling."""
    included: Callable[[str], str | None] | None = None
    """For a model whose tokens a plan includes rather than prices (a Kimi Code model on a
    Kimi-backed Claude Code slot), what its cost reads (``included in the Kimi plan``);
    ``None`` for every other. Such a model is never priced, by this table or any other."""
    own_list: Callable[[str], tuple[str, str, str] | None] | None = None
    """For a model the table prices off another list than :attr:`source` (an Amazon Ergo
    profile on a Claude Code slot, at Bedrock's list), that list's ``(name, as_of, source)``,
    so a summary cites the list that priced it; ``None`` for a model of the table's own."""
    reports: Callable[[str], bool] | None = None
    """For an agent that says itself what each request cost, so its table lists no model: whether
    a name is one of a model as its sessions write it (``anthropic/claude-opus-5-6``). Such a
    model's cost is that agent's figure, never another's list's."""

    def list_of(self, model: str, label: str) -> tuple[str, str, str]:
        """The price list ``model`` is priced off, as ``(name, as_of, source)``: its own
        (:attr:`own_list`) or this table's, named for its agent (``label``)."""
        own = self.own_list(model) if self.own_list is not None else None
        return own if own is not None else (label, self.as_of, self.source)

    def included_note(self, model: str) -> str | None:
        """What ``model``'s cost reads when a plan includes it (:attr:`included`), else
        ``None``."""
        return self.included(model) if self.included is not None else None

    def price_for(self, model: str) -> Price | None:
        """The list price of ``model``, or ``None`` where the table does not have it."""
        return self.prices.get(self.canonical(model))

    def cost_usd(
        self, model: str, tokens: RequestTokens, *, prompt: int | None = None
    ) -> float | None:
        """The list price of one request of ``model`` in USD (``core.pricing.cost_at``), or
        ``None``: an unpriced model, or a cache write at a price that lists none."""
        from aisquare.core import pricing

        return pricing.cost_at(self.price_for(model), tokens, prompt=prompt)

    def weighted_tokens(
        self, model: str, tokens: RequestTokens, *, prompt: int | None = None
    ) -> float | None:
        """Cost-weighted tokens of one request of ``model`` (``core.pricing.weighted_at``),
        or ``None`` for an unpriced model."""
        from aisquare.core import pricing

        return pricing.weighted_at(self.price_for(model), tokens, prompt=prompt)


class TelemetryReader(Protocol):
    """One agent's native OpenTelemetry, as AISquare's per-launch receiver reads it
    (``services.native_telemetry``; :attr:`AgentAdapter.telemetry_reader`, with
    ``capabilities.native_telemetry``): whether the operator's own config exports already,
    what its tools' shells are kept from, and what of each log record is kept."""

    tool_shell_policy: str
    """How a note names the operator's setting of the environment its tools' shells
    inherit (Codex's ``-c shell_environment_policy``)."""

    def operator_configured(self, home: Path, args: Sequence[str], cwd: Path) -> bool:
        """Whether a config layer of a launch from config dir ``home`` with ``args`` in
        ``cwd`` exports the agent's telemetry already, which is kept (AISquare's tracing is
        off). Raises ``ValueError`` for a layer that cannot be read safely."""
        ...

    def tool_shell_excludes(self, home: Path, args: Sequence[str], cwd: Path) -> list[str] | None:
        """The variable patterns the operator's config keeps out of the shells the agent's
        tools run in, which the receiver's header joins (:meth:`AgentAdapter.telemetry_args`'
        ``keep_out``); ``None`` where an override of the operator's own would hand that
        header to every tool, and tracing stays off. Raises ``ValueError`` as above."""
        ...

    def decode(
        self, attributes: Mapping[str, object], event: str | None
    ) -> dict[str, object] | None:
        """What the receiver keeps of one OTLP log record, from its attributes (the
        resource's under the record's own, every scalar) and its ``eventName``: what names
        the model, the provider, the conversation, the tool, the tokens and the timings, and
        ``event.name``; never a prompt, a tool's arguments or a header. ``None`` keeps
        nothing of the record."""
        ...


@dataclass(frozen=True)
class ModelOffer:
    """One model an agent's list offers as the one choice for every agent (UM1)."""

    name: str
    """What the choice keeps, and what :meth:`AgentModelList.asked` is asked of: a model's id,
    or a name whose model changes (Claude Code's ``opus``)."""
    label: str
    """How the page names it: ``Opus (latest)``, ``GPT-6.3-Astra``."""
    efforts: tuple[str, ...] = ()
    """The efforts it takes, lowest first; empty for an agent rlx gives no effort."""


class AgentModelList(Protocol):
    """The models the Accounts page offers for every agent of one kind, and how a session's own
    reading is told to be one of them (UM1, ``services.one_model``). Read off the account's
    own folder or Claude Code's own names; never a request, never a login. ``homes`` are the
    config dirs of the accounts signed in, ``home`` the one a session runs under."""

    @property
    def start(self) -> NativeChoice:
        """The model and effort the page shows before anyone has chosen."""
        ...

    def offers(self, homes: Sequence[Path]) -> tuple[ModelOffer, ...]:
        """The list, in the order it is shown; empty where no account keeps one yet."""
        ...

    def efforts(self, name: str, homes: Sequence[Path]) -> tuple[str, ...]:
        """The efforts ``name`` takes, a model typed by hand included; empty for an agent rlx
        gives no effort."""
        ...

    def asked(self, name: str, home: Path | None) -> str | None:
        """The model a launch under ``home`` is given for ``name``; ``None`` to give it none,
        where the agent then starts on it by itself."""
        ...

    def can_ask(self, name: str, home: Path) -> bool:
        """Whether an account may be given ``name``: ``False`` only where its own list says it
        has no such model."""
        ...

    def meets(self, name: str, runs: str, home: Path | None) -> bool:
        """Whether a session that reports ``runs`` is on ``name``."""
        ...

    def wrote(self, transcript: Path, since: datetime) -> str | None:
        """The model that wrote the session's newest reply since ``since``, by the agent's own
        record of it, which :meth:`meets` then reads; ``None`` where none did, or the record
        does not say. Never what a session was asked for, or what its hooks say at a start:
        Kimi Code's name its home's default there, whatever the session runs. Never raises."""
        ...

    def whole(self, name: str, given: str | None) -> bool:
        """Whether a launch given the model ``given`` asked for the part of ``name`` that no
        session reports: Claude Code's 1M window (``opus[1m]``), which its replies leave out.
        ``True`` for a ``name`` with no such part."""
        ...

    def refused(self, error: str | None, message: str | None) -> bool:
        """Whether a turn that failed with ``error`` and ``message`` failed because the account
        may not run its model, or there is none of that name; ``False`` for any other failure."""
        ...

    def later(self, model: str, than: str) -> bool:
        """Whether ``model`` is a newer one than ``than``, by the version in their names, where
        one choice may mean both: what a choice whose model changes has come to mean. ``False``
        for an agent with no such choice."""
        ...

    def shown(self, model: str, homes: Sequence[Path] = ()) -> str:
        """How a person reads ``model``, a session's reading or a choice's name (``Opus
        5.6``)."""
        ...


class AgentAdapter(Protocol):
    """One terminal agent, in the terms the shared services ask in.

    Identity and installation: ``id`` (the board's and the config's name), ``label``,
    ``release_stage``, ``binary``, ``home_env``/``home_name`` with :meth:`config_dir`,
    ``install_hint`` with
    ``install_routes``, ``version_args`` with :func:`version_in`, :meth:`lasting_installs`.
    Hooks: ``settings_name`` (the hooks file in the config dir), ``capabilities.hooks`` with
    :func:`hook_args` and :meth:`hook_entry`, ``hooks_off_setting`` with
    :meth:`hooks_switch`, ``hook_trust``, ``plugin``. Events: :meth:`decode_event` and
    :meth:`encode_reply`. Launch: :meth:`model_args`, :meth:`permission_args`,
    :meth:`store_access`, :meth:`sandbox_writes`, :meth:`broker_access`, :meth:`fleet_args`,
    :meth:`label_args`, :meth:`resume_args`, :meth:`fork_args`, :meth:`copy_session`,
    ``exit_command``, ``dismiss_key``, :meth:`queue_args`, ``message_door``,
    :meth:`mcp_args`, :meth:`tools_only_args`, :meth:`confined_args` with
    :meth:`confined_reply`, :meth:`instruction_files`,
    :meth:`disable_native_teams`, :meth:`fleet_settings`, :meth:`settings_layer`,
    :meth:`launch_line`,
    :meth:`unattended_env`, :meth:`account_move_env`, ``mcp_registration``,
    :meth:`telemetry_args` with ``telemetry_reader``. Personas: :meth:`system_prompt_args`,
    :meth:`skill_dirs`, :meth:`headless_call` with :meth:`headless_answer`. Accounts:
    ``accounts``.
    Remote: ``transcript_reader``. Usage: ``price_table``. ``capabilities`` says the rest.
    """

    id: str
    label: str
    release_stage: ReleaseStage
    """``stable``, ``beta`` or ``experimental`` (:data:`ReleaseStage`): a beta or experimental
    agent's name carries :func:`stage_mark` wherever a person chooses or sees it, a stable
    one's nothing."""
    mark: AgentMark | None
    """Its rows' mark where one table or list holds more than one agent's accounts
    (:class:`AgentMark`: Claude Code's ``✻``, Codex's ``>_``); ``None`` for an agent with
    none, whose rows the Accounts page marks with the shortest start of its label no
    other agent's shares, as it marked every agent's before (``Fa`` for a Fake Agent)."""
    binary: str
    home_env: str
    home_name: str
    settings_name: str
    capabilities: AgentCapabilities
    install_hint: str
    install_page: str
    """The agent's own install page (``https://…``): what asq links where it would have named an
    install command, which asq never asks a person to type (R13, #146). The shell's surfaces
    keep ``install_routes``."""
    install_routes: tuple[InstallRoute, ...]
    """Every way to install the agent, best first (:class:`InstallRoute`): its own installer,
    a package manager's, ``install_hint`` among them. At least one."""
    version_args: tuple[str, ...]
    """Arguments that print the version without starting a session (``--version``)."""
    hooks_off_setting: str
    """The setting that switches every hook off, as a message names it without a file."""
    exit_command: str
    """What the fleet types into the agent's prompt to end the session gracefully, so its
    ``SessionEnd`` hook runs (``/exit``)."""
    dismiss_key: str
    """The tmux key that closes a dialog of the agent's own with its least answer (No to a
    permission prompt, back out of Codex's ``Switch to gpt-6-luna?`` offer) and leaves it
    at its prompt (``Escape``). The automatic usage-limit hand-over presses it once where
    the agent's screen shows anything but its empty prompt, then types
    :attr:`exit_command` once that prompt is back, as Remote's ``dismiss_dialog`` does
    (``services.fleet._dismissed``): a window killed instead fires no ``SessionEnd``, and
    the session it leaves stays on the board, parked on its limit. Never ``Enter``, which
    answers a dialog with its highlighted choice."""
    key_spellings: Mapping[str, str]
    """tmux key names this agent reads under another spelling, which the fleet UI's pane and
    Remote's key pad send instead (``core.keys.translate``, ``services.remote_server.
    remote_keys_spelled``): Codex submits on ``S-Enter`` and takes ``C-j`` as its newline.
    Empty where every key means what tmux names it."""
    undo_key: str | None
    """The tmux key that undoes the last edit in the agent's prompt, which the fleet UI's
    pane sends for ctrl+z (CZ1): Claude Code's ``C-_`` (its ``chat:undo``, measured on
    2.1.340). ``None`` where no such key was measured, and ctrl+z then sends nothing. Never
    a key that carries ``0x1a`` (``core.keys.carries_suspend``): that byte suspends the
    agent, and a pane in rlx has no shell to bring it back from."""
    follows_colours: bool
    """Whether the agent goes from light to dark, and back, with the colours its terminal says
    it has, while it runs. The fleet UI's pane then has its theme's ground and text named to
    tmux as the pane's own; one that reads them once, or never, keeps the pane it has."""
    screen: AgentScreen | None
    """How its screen is read (:class:`AgentScreen`); ``None`` for an agent whose screen is
    not read, which the shared code reads as :data:`NO_SCREEN` (:func:`screen_of`)."""
    message_door: MessageDoor | None
    """How the fleet hands a running session a message (:class:`MessageDoor`): ``fleet tell``,
    the manager's wake and upkeep's lines then go through it, and nothing is typed into its
    pane once its session has started. ``None`` for an agent whose messages are typed at its
    prompt, or queued (:meth:`queue_args`)."""
    model_flags: tuple[str, ...]
    """Every spelling of its model option, as its command line takes one (``--model``;
    Codex's ``-m`` too): what ``harness.model_arg`` reads the model an argv names by,
    whichever agent the argv is for, so a spawn's ``-m gpt-5.5`` is a model it names."""
    effort_levels: tuple[str, ...]
    """The efforts it takes, lowest first, by the names it takes them by (Claude Code's
    ``harness.EFFORT_SCALE`` and ``ultracode``; Codex's ``model_reasoning_effort`` levels,
    ``minimal`` among them): what the Spawn dialog's Effort field offers while it follows
    this agent, and the efforts its pick keeps (``services.model_memory``)."""

    @property
    def accounts(self) -> AgentAccounts | None:
        """Numbered login slots (``aisquare accounts``); ``None`` for an agent without them."""
        ...

    @property
    def plugin(self) -> AgentPlugin | None:
        """The aisquare plugin route for this agent; ``None`` when there is none."""
        ...

    @property
    def hook_trust(self) -> AgentHookTrust | None:
        """How it records that aisquare's hooks are trusted (:class:`AgentHookTrust`), for an
        agent that runs a hook only once it is; ``None`` for one that runs every hook its
        files hold (Claude Code)."""
        ...

    @property
    def mcp_registration(self) -> AgentMcpRegistration | None:
        """How the agent's own CLI registers an MCP server at user scope, and how its config
        says one is there (:class:`AgentMcpRegistration`); ``None`` for an agent whose
        install registers none."""
        ...

    @property
    def hooks_file(self) -> AgentHooksFile | None:
        """How its hooks file (:attr:`settings_name`) is read and written, where it is not
        JSON (:class:`AgentHooksFile`); ``None`` for a JSON one."""
        ...

    @property
    def home_mode(self) -> AgentHomeMode | None:
        """Where its home names the mode an ``ask`` intent runs it in, for an agent no flag
        puts in a mode that asks (:class:`AgentHomeMode`); ``None`` where one does."""
        ...

    @property
    def telemetry_reader(self) -> TelemetryReader | None:
        """How the receiver reads the agent's OpenTelemetry (:class:`TelemetryReader`), with
        ``capabilities.native_telemetry``; ``None`` for an agent without."""
        ...

    @property
    def transcript_reader(self) -> AgentTranscript | None:
        """The reader of the agent's session transcript, for Remote's needs-you cards and
        Transcript tab; ``None`` for an agent whose transcript AISquare cannot read (its
        rows then have no card a transcript decides, and an empty page)."""
        ...

    @property
    def model_list(self) -> AgentModelList | None:
        """The models one choice may give every agent of its kind (:class:`AgentModelList`),
        which the Accounts page's *One model for every agent* offers; ``None`` for an agent
        that takes no part in it: the page has no row for it, and its agents run what they
        ran."""
        ...

    @property
    def price_table(self) -> PriceTable | None:
        """The list prices of the models its sessions run (:class:`PriceTable`), which its
        token usage is priced at: Claude Code's Anthropic table, Codex's OpenAI one.
        ``None`` for an agent whose prices AISquare has not read: every model of it is
        unpriced, and reported apart."""
        ...

    def config_dir(self, home: Path, env: Mapping[str, str], explicit: Path | None = None) -> Path:
        """The config dir the agent reads, launched with ``env``: ``explicit``, else
        ``env[home_env]``, else ``home / home_name`` (:func:`config_home`)."""
        ...

    def layout_version(self, binary: str) -> str | None:
        """The version the install layout of ``binary`` (the agent's executable as ``PATH``
        finds it) names, read off the filesystem with NO process started: what ``accounts``
        and the Accounts page show beside it (:func:`package_version` reads an npm
        install's). ``None`` for a layout that names none. Never raises."""
        ...

    def upgrade_hint(self, binary: str) -> str:
        """How the install at ``binary`` is brought to today's release, for a shell: a command,
        or the page that says how. ``install_hint``, unless one install of the agent stands in
        another's way. Reads the filesystem at most, and never raises."""
        ...

    def hooks_switch(
        self, home: Path, settings_path: Path, args: Sequence[str] = ()
    ) -> HooksSwitch | None:
        """What switches every hook off for the agent in ``home``, launched with ``args``;
        ``None`` when nothing does. Read-only; never raises."""
        ...

    def hook_entry(self, spec: HookSpec, command: str) -> dict[str, Any]:
        """The handler ``core.agents.install_hooks`` writes into a group of
        :attr:`settings_name` for ``spec``, running ``command`` (the whole ``aisquare hook …``
        line): the agent's own shape, ``spec.timeout`` (seconds) in its own unit, and a
        ``timeout`` key, where it has one, that an operator's longer value outlives.
        :func:`command_entry` for Claude Code's and Codex's shape."""
        ...

    def lasting_installs(self, home: Path) -> tuple[LastingInstall, ...]:
        """What config dir ``home`` keeps of aisquare's in the agent's own files, each with
        the agent's command that removes it (:class:`LastingInstall`): what ``aisquare
        uninstall`` leaves and names, and refuses a purge over where it would make the
        aisquare home again. Read-only; never raises; ``()`` for a home that keeps none."""
        ...

    def decode_event(self, payload: Mapping[str, Any]) -> AgentEvent | None:
        """The hook payload as an :class:`AgentEvent`; ``None`` for one AISquare ignores.

        The event is the payload's ``hook_event_name`` (``aisquare hook <subcommand>``
        sets it from the :class:`HookSpec` that installed it, where the agent does not).
        """
        ...

    def encode_reply(self, kind: EventKind, reply: str | None) -> str:
        """What the hook prints for ``reply``: context for ``session_start`` and
        ``prompt``, a continuation reason for ``stop``; ``""`` prints nothing."""
        ...

    def mcp_args(
        self,
        executable: str,
        args: list[str],
        env_vars: list[str] | None = None,
    ) -> LaunchPart:
        """What registers AISquare's MCP server (``executable`` with ``args``, inheriting the
        variables ``env_vars`` names) for this session only (:class:`LaunchPart`)."""
        ...

    def resolve_model(
        self,
        role: str,
        *,
        binary: str,
        env: dict[str, str],
        probe: bool | None,
        refresh: bool,
        effort: str | None,
    ) -> harness.ModelResolution | None: ...
    def default_model(self, home: Path | None = None) -> str | None:
        """The model rlx starts it on where nothing names one: under a launch's own arguments,
        the spawn's pick, ``[agents.models.<agent>]`` and the user's last pick, in place of
        the agent's own default (Kimi Code: K3.1 Pro, where its own is another). ``home`` is
        the config dir it would start under, once known: ``None`` there for a model that home
        cannot run, which a spawn then leaves out, with a note. ``None`` for an agent that
        starts on its own default (Claude Code, Codex)."""
        ...

    def native_args(self, args: list[str]) -> list[str]:
        """``args`` with AISquare's spellings of native values made native (effort aliases)."""
        ...

    def native_choice(self, args: Sequence[str]) -> NativeChoice:
        """The model and effort ``args`` choose natively, the last one winning. Asked of every
        agent by ``harness.model_arg`` too, for a model no :attr:`model_flags` spelling names
        (Codex's ``-c model=…``), whichever agent the argv is for."""
        ...

    def validate(self, model: str | None, effort: str | None) -> None:
        """Raise :class:`BadEffortError` for an effort the agent cannot take."""
        ...

    def claims_model(self, model: str) -> bool:
        """Whether ``model`` is one of the agent's own model names, by its families as much as
        by its :attr:`price_table` (Claude Code's ladders' families, ``harness.model_family``:
        ``opus``, ``claude-opus-5-5``; Codex's ``gpt-*``, ``o<digit>*``, ``codex-*`` and the
        models its catalog bundles): a model one agent claims keeps a launch that names it on
        that agent (``agent_adapters.model_owner``), and is never another agent's pick
        (``services.model_memory``). Never raises."""
        ...

    def effort_alias(self, effort: str) -> str: ...
    def instruction_files(self, home: Path, cwd: Path | None) -> tuple[Path, ...]:
        """The instruction files a session of config dir ``home`` started in ``cwd`` loads, in
        the order it loads them: its config dir's, then its project's along ``cwd``'s chain,
        each chosen as the agent chooses among a folder's files by what is on disk (Codex's
        ``AGENTS.override.md`` over its ``AGENTS.md``, so only a file there is listed), or every
        one of a fixed set, a file not there listed where the agent would read one (Claude
        Code's; it loads nothing from it): what a session's start leaves out of the
        context it injects, a preference such a file holds already. ``cwd`` ``None``: the
        config dir's alone, every one it may read there in its precedence, read or not
        (``capabilities.first_context_file_only``), which ``agents connect`` imports and the
        doctor shows (``core.agents.context_files``). Absolute where ``home`` and ``cwd`` are;
        read-only, never raises."""
        ...

    def browser_tools(self, home: Path) -> list[str] | None:
        """The browser tooling the agent brings itself in config dir ``home``, as the
        doctor names it (empty: none, or switched off); ``None`` for an agent whose
        browser the doctor finds another way (Claude Code's MCP servers and plugins,
        ``services.diagnostics``). Read-only; never raises."""
        ...

    def model_args(self, model: str | None, effort: str | None) -> list[str]: ...
    def merged_args(self, under: Sequence[str], over: Sequence[str]) -> list[str]:
        """``under`` (a role's arguments, or its binding's) less each option the agent takes
        once that ``over`` (the spawn's own, after them on the line) names: ``over`` wins, and
        no such option is passed twice, which an agent that refuses one given twice would not
        start on (Codex's ``--model``; :func:`without_options_named`)."""
        ...

    def role_defaults(self, role: str, *, binary: str, args: Sequence[str]) -> harness.RoleDefaults:
        """The flags ``role`` needs on this agent wherever it starts (the ui-tester's
        browser), less what ``args`` already says, with a note for each it withholds."""
        ...

    def first_prompts_since(
        self, home: Path, cwd: Path, since: datetime, pane: PaneProcesses
    ) -> PromptRecord | None:
        """The prompts the agent's sessions under ``home`` started in ``cwd`` since ``since``
        ran, as typed, from its own record of them (Codex's rollouts), whether or not its hooks
        ran: what settles a first message no session has spoken for (``services.fleet``,
        #113's #17). ``pane`` is the row's pane: of the sessions in that folder on that home,
        the row's own are the ones its processes hold (``PaneProcesses.held_below``), and a
        record that is named for no process tells them apart by that, answering ``own=False``
        when ``pane`` cannot say; an agent that cannot tell them apart declares it so. ``None``
        for an agent whose hooks always say it (Claude Code's ``SessionStart`` fires at rest,
        before its first prompt), or that keeps no such record."""
        ...

    def tool_policy(
        self,
        role: str,
        *,
        binary: str,
        args: Sequence[str],
        fleet: FleetSettings,
        effort: str | None = None,
    ) -> harness.ToolPolicy:
        """How a launch of ``role`` on this agent carries the role's deny set and skill
        listing (``harness.denied_for``, P1 WS-1, #280): its own flags, every deny already in
        ``args`` folded into them; or none, with a note (``harness.withheld_policy``), for an
        agent whose tools its permission decides."""
        ...

    def permission_args(
        self, intent: PermissionIntent, role: str, native: Sequence[str] = ()
    ) -> PermissionArgs:
        """The native flags for ``intent``, less what the ``native`` arguments the launch
        already carries settle (they win, as an explicit native flag always does), with
        :meth:`store_access` for its write scope wherever its flags choose the sandbox, and
        the notes a receipt says of them (:class:`PermissionArgs`): an agent without
        ``capabilities.approves_for_me`` runs ``auto`` as ``ask`` (:func:`stepped_down`).
        Raises ``ValueError`` for an intent the agent cannot express."""
        ...

    def held_back(self, folder: Path, home: Path) -> tuple[str, ...]:
        """What ``folder``'s project has of the agent's own settings, each as a person knows it
        (``opencode.json``, ``plugin deploy.js``), that rlx's launch on config dir ``home`` goes
        without, as nobody trusted the project there (``accounts.trust``): for an agent that
        runs what such settings name and asks nobody, opencode. ``()`` for none, and for an
        agent that asks its own question."""
        ...

    def default_intent(self, role: str) -> PermissionIntent | None:
        """The intent a spawn of ``role`` runs it with where neither the role's settings nor
        the spawn names a permission, for an agent whose own differs from every agent's
        (:meth:`PermissionIntent.for_role`): Kimi Code's Never Ask. ``None`` for that one."""
        ...

    def store_access(self, write: WriteScope, store: Path) -> list[str]:
        """Launch arguments that run a session sandboxed at ``write`` with the aisquare
        store in ``store`` (:func:`store_dir`) read-only in its sandbox, all of it
        (:func:`store_read_only`); its board calls go through its broker
        (:meth:`broker_access`). ``[]`` without ``capabilities.sandboxes_tools`` (nothing
        stands between them) and for a scope the agent runs unsandboxed (``full``)."""
        ...

    def sandbox_writes(
        self, args: Sequence[str], cwd: Path, home: Path | None = None
    ) -> SandboxWrites | None:
        """What the sandbox of a session launched with ``args`` in ``cwd`` may write, read
        as the agent reads its settings: its config in ``home`` (its config dir; ``None``
        is this shell's), the profile ``args`` select, then ``args`` themselves, whatever
        chose the sandbox (the store's profile, a native flag or setting, the directories
        added); ``None`` where the session runs unsandboxed.
        ``services.store_broker.refuse_inside`` refuses a launch whose sandbox may write
        the aisquare its hooks and broker run."""
        ...

    def broker_access(
        self,
        args: Sequence[str],
        store: Path,
        inbox: Path,
        *,
        protect: Sequence[Path] = (),
        writable: Sequence[Path] = (),
    ) -> list[str] | None:
        """``args`` with ``inbox``, the launch's broker inbox (``services.store_broker``),
        the one path under ``store`` the sandbox may write, and the rest of the store
        read-only whatever ``args`` recorded (a launch spec from before this rule); every
        launch of an agent with ``capabilities.sandboxes_tools`` asks this before it
        starts. ``protect`` is read-only there too, outside the store, whether or not it
        exists yet (the launch inputs of the project's trees, the other agents' worktrees,
        the tmux sockets' directory: ``services.store_broker.launch_paths``), and
        ``writable`` stays writable within it (the agent's own worktree, the launch's
        reports, a manager's own state directory: ``services.store_broker.own_state_dir``),
        the more specific path winning: the adapter spells each in its sandbox's terms and
        decides none. ``None`` where ``args`` run no sandbox of :meth:`store_access`'s (the
        agent unsandboxed, or a sandbox the operator chose), which no broker serves."""
        ...

    def sandbox_mount_point(self, path: Path) -> bool:
        """Whether ``path``, an empty file at a path its sandbox holds read-only
        (:meth:`broker_access`'s ``protect``), is the mount point the agent's sandbox made
        there, on the disk, for a command of it still running, by the agent's own record of
        it: no file of the checkout. A brokered call reads the checkout while that command
        runs (``services.store_broker.sandbox_mount_targets``), and a report the sandbox
        saved would read as changed since it ran. ``False`` for any file the agent cannot
        say it made, and for an agent that sandboxes nothing."""
        ...

    def fleet_args(
        self,
        role: str,
        label: str,
        permission_mode: str | None,
        *,
        sandbox: str | None = None,
        approval: str | None = None,
        approve_for_me: bool | None = None,
        native: Sequence[str] = (),
    ) -> list[str]:
        """A fleet spawn's flags from the role's native permission settings, and its label."""
        ...

    def args_refusal(
        self, args: Sequence[str], *, may_prompt: bool, home: Path | None = None
    ) -> str | None:
        """Why the agent would not start on ``args``, one list of a fleet launch's, which the
        fleet refuses naming the list before a window opens; ``None`` leaves them to the agent.
        ``may_prompt``: a word after the options there may be the agent's prompt. ``home``: the
        agent's home the launch runs under, once its account is chosen (a Codex profile is a
        file there); ``None`` before, where what only the home can say is not asked."""
        ...

    def label_args(self, label: str) -> LaunchPart:
        """What shows the fleet label in the agent's UI (Claude Code's ``--name``); empty
        where it has none."""
        ...

    def resume_args(self, native_session_id: str, transcript_path: Path | None) -> list[str]:
        """Arguments that resume a session, put before every other argument."""
        ...

    def fork_args(self, native_session_id: str, transcript_path: Path | None) -> ForkArgs | None:
        """Arguments that start a NEW session carrying this one's conversation, which goes on
        unchanged (a hand-off's Fork; :class:`ForkArgs`); ``None`` for an agent that cannot
        fork one, whose fork starts fresh with a hand-off prompt instead. Run in the session's
        own config dir unless ``capabilities.resumes_across_homes``."""
        ...

    def copy_session(
        self,
        native_session_id: str,
        *,
        source: Path,
        target: Path,
        cwd: Path,
        binary: str,
        env: Mapping[str, str],
    ) -> SessionCopy | None:
        """A copy of the session in the config dir ``target``, where the agent goes on in it, in
        ``cwd``: made before the agent is moved there from ``source``, whose own session stays
        as it is, so a copy that cannot be made moves nobody. ``ValueError`` says why not.
        ``None`` for an agent whose sessions need none: resumed from where they are, or in
        their own home alone."""
        ...

    def adoptable(self, args: Sequence[str]) -> str | None:
        """The session a process whose command line is ``args`` (word by word, as ``ps``
        lists it) runs, as those words name it, when the process is this agent's: its native
        id, or the path of its transcript where the agent takes one. What ``fleet adopt``
        reads for a live process still holding a conversation started by hand, which it
        refuses to adopt (``services.adopt``). ``None`` for another program's process, and
        for one of this agent's that names no session (a fresh start, a resume picked at run
        time)."""
        ...

    def tools_only_args(
        self,
        server: str,
        command: str,
        args: list[str],
        env: dict[str, str],
        *,
        inherit: Sequence[str],
        home: Path,
        cwd: Path,
        launch_args: Sequence[str],
    ) -> list[str] | None:
        """Launch arguments that leave the session no tool but those of the one MCP server
        ``server`` (run as ``command`` with ``args`` and ``env``, keeping the session's own
        values of the variables ``inherit`` names), each of its tools allowed without asking,
        and no other MCP server loaded, the operator's own included: the captain's session,
        launched from config dir ``home`` in ``cwd`` with ``launch_args``. ``None`` for an
        agent that cannot be confined so, which then cannot be the captain. ``ValueError``
        for a server (``server``, or one of the operator's to keep out) its arguments cannot
        name."""
        ...

    def confined_args(
        self, commands: Sequence[str], *, files: Sequence[Path], ask: str
    ) -> list[str] | None:
        """Launch arguments that leave the session its shell for ``commands`` alone (each a
        command's first words, with plain words after them) and the reading and writing of
        ``files`` alone, with no MCP server of the operator's, for a session started so that what
        is not allowed is refused (``dontAsk``): *Your week*'s agent (``services.share.maker``).
        Nor does the agent tell it of the repository its folder is in.

        Whatever the operator's own settings allow every session: the agent runs ``ask``, a command
        line of rlx's (``core.agents.held_command``), before each tool call, and that answers with
        :meth:`confined_reply`. ``None`` for an agent that cannot be held so, which is then not
        started for it."""
        ...

    def confined_reply(
        self, payload: Mapping[str, Any], commands: Sequence[str], *, files: Sequence[Path]
    ) -> str:
        """What ``ask`` prints for the tool call in ``payload``: ``""`` lets it go on to the
        session's own rules, and anything else is this agent's way to refuse it. Whatever cannot
        be read as one of ``commands`` or ``files`` is refused (``agent_adapters.confined``)."""
        ...

    def queue_args(self, native_session_id: str, message: str) -> list[str] | None:
        """Arguments to the agent's binary that queue ``message`` for its RUNNING session,
        delivered as the next turn once the current one ends (``fleet tell`` to a busy
        agent), run with :attr:`home_env` set to the session's config dir; ``None`` for
        an agent without such a queue (the message is then a board note)."""
        ...

    def disable_native_teams(self) -> LaunchPart:
        """What keeps the agent's own sub-agent teams off (``[fleet]
        disable_native_agent_teams``)."""
        ...

    def fleet_settings(self, home: Path, args: Sequence[str]) -> LaunchPart:
        """What the agent of a fleet window launches with to keep a dialog of its own out of a
        pane the fleet types into, from config dir ``home`` with ``args``, less what a config
        layer of the operator's sets itself (``services.agent_launch.fleet_settings``, asked
        in a fleet window alone: elsewhere the human answers the agent's dialogs). Codex's
        ``notice.hide_rate_limit_model_nudge`` and ``check_for_update_on_startup``."""
        ...

    def settings_layer(
        self,
        settings: Mapping[str, Any],
        file: Path,
        *,
        home: Path,
        env: Mapping[str, str],
        cwd: Path,
    ) -> LaunchPart | None:
        """What gives the session ``settings`` as a settings layer of its own, ABOVE the
        operator's: a value their own config sets (a user's, a project's) loses to it. The
        settings are the :class:`LaunchPart` settings a launch's slots answered
        (:func:`merged_settings`); ``file`` is this launch's own, its directory made, written
        where the layer is a file; the session runs from config dir ``home`` in ``cwd`` with
        the launch's environment ``env``, which an agent whose top layer stands in for a
        file of the machine's reads that file by, to keep it: Claude Code's ``--settings
        <file>``, Codex's ``-c`` pairs, Gemini CLI's ``GEMINI_CLI_SYSTEM_SETTINGS_PATH``
        (its system settings, over every other settings file, the machine's own carried in
        it). Its ``notes`` say what of ``settings`` such a file of the machine's kept out.
        ``None`` for an agent with none, whose slots answer no settings."""
        ...

    def launch_line(self, argv: list[str], env: dict[str, str], *, home: Path) -> AgentStart:
        """The agent's word on its whole launch, once every other part has been added: the line
        it is started with from config dir ``home``, and where (:class:`AgentStart`: an agent
        whose window runs the code of the folder it starts in has one of rlx's), its environment
        ``env`` changed in place.
        A first message is on the line by then (``capabilities.prompt_on_line``), for an agent
        whose message must wait for rlx's plugin to be there to be taken off it.
        For an agent whose model, permission or session is not a word of its command line but
        part of one document it is given (opencode's). ``argv`` as it is for any other.
        ``ValueError`` refuses the launch, saying why."""
        ...

    def unattended_env(self) -> Mapping[str, str]:
        """Environment for every fleet window, whose session nobody may be watching and into
        which rlx types wakes and messages: it keeps out a prompt of the agent's own that would
        hold its pane for the human and is no work's (Claude Code's session-rating survey);
        empty where none is kept out this way."""
        ...

    def account_move_env(self) -> Mapping[str, str]:
        """Environment for every fleet window, whose session rlx may resume on another of the
        agent's accounts than the one it began on (``fleet switch``, the usage-limit
        hand-over, a restart onto another slot): what lets the agent go on in that same
        session, its id and transcript as they were, where it would otherwise stop to ask
        whose session it is (Claude Code's account prompt, 2.1.339 on); empty for an agent
        that does not ask."""
        ...

    def telemetry_args(self, endpoint: str, *, keep_out: Sequence[str] = ()) -> LaunchPart:
        """What exports the agent's OpenTelemetry logs to ``endpoint`` (OTLP/HTTP JSON);
        empty without ``native_telemetry``. Never the receiver's ``Authorization``:
        argv is every local user's to read, so the header rides in the launch environment
        (``services.native_telemetry.HEADERS_ENV``), and ``keep_out`` names the variables
        the shells the agent's tools run in must not inherit, that one among them. Whether
        the operator configured an exporter of their own, which is kept, is its
        :attr:`telemetry_reader`'s ``operator_configured``."""
        ...

    def system_prompt_args(
        self, block: Path, text: str, args: Sequence[str], home: Path, *, cwd: Path
    ) -> list[str] | None:
        """Launch arguments that add ``text`` to the agent's system prompt for the session,
        beside its own (``aisquare launch --persona``: the persona's briefing, which the file
        ``block`` holds), for an agent launched with ``args`` from config dir ``home`` in
        ``cwd``.
        ``None`` where ``args`` already set that seam, the operator's, or where the agent has
        none: the session-start hook alone briefs the persona then. An agent that takes the
        text itself rather than the file puts it in argv, which every local user can read:
        a persona is no secret, and its 12,000-character cap sits far under ``ARG_MAX``."""
        ...

    def skill_dirs(self, home: Path, repo: Path | None) -> SkillDirs:
        """Where a session of config dir ``home`` reads skills, the user's and, in
        ``repo`` (``None``: outside one), the project's (:class:`SkillDirs`): absolute, in the
        agent's own order."""
        ...

    def headless_call(
        self,
        schema: Path,
        out: Path,
        model: str | None,
        *,
        home: Path,
        cwd: Path,
        version: str | None = None,
    ) -> list[str] | None:
        """Arguments to the agent's binary for ONE headless turn whose answer is JSON that
        the JSON Schema in the file ``schema`` describes (``persona import --engine
        manager``), with ``model`` pinned where given: the instructions and the source go on
        its stdin, it keeps no session, it runs no tool and no MCP server (the source is
        untrusted), not even one the config layers of a session from config dir ``home`` in
        ``cwd`` name, its hooks are off where a launch argument can say so, and
        :meth:`headless_answer` reads its answer from what it printed or wrote to ``out``. The
        whole line goes through :meth:`launch_line` before it runs, as every launch does.
        ``None`` for an agent without such a call: the engine ladder goes on to the next
        engine; ``ValueError`` for one whose tools cannot be switched off here. Run with the
        environment of the agent's manager account, in ``cwd``. ``version`` is the binary's, as
        its install says it (:meth:`layout_version`), ``None`` where it says none: for arguments
        only some versions take (Codex's)."""
        ...

    def headless_answer(self, stdout: str, out: Path) -> object | None:
        """The JSON answer of a :meth:`headless_call` that exited 0, from its ``stdout`` or
        the file ``out``; ``None`` when there is none (no JSON, an error the agent reported).
        Never raises."""
        ...


@dataclass(frozen=True)
class ForkArgs:
    """How one session forks into a new one that carries its conversation
    (:meth:`AgentAdapter.fork_args`): ``args``, put first as :meth:`AgentAdapter.resume_args`
    are, and ``mints_id``, whether the launch names the new session itself (Claude Code's
    ``--session-id <new>`` beside ``--fork-session``, with ``capabilities.
    assigns_session_id``) or the agent's first hook tells it (Codex's)."""

    args: tuple[str, ...]
    mints_id: bool


@dataclass(frozen=True)
class SkillDirs:
    """Where an agent reads skills, one ``<name>/SKILL.md`` folder each
    (:meth:`AgentAdapter.skill_dirs`): ``user``, the dirs every session of a config dir
    reads, and ``project``, those a session in the repository reads, each in the agent's
    own order. The first of each is where ``persona export --skill`` writes; ``persona
    import --list`` reads them all, the user's first."""

    user: tuple[Path, ...]
    project: tuple[Path, ...] = ()


@dataclass(frozen=True)
class NativeChoice:
    """What a native argv chooses: the model, the effort, and where an effort AISquare
    validates was given (``effort_index``): Claude Code's ``--effort`` takes AISquare's
    scale, so a saved one is AISquare's to refuse; ``None`` where the native CLI
    validates the value itself (Codex's ``-c model_reasoning_effort``)."""

    model: str | None = None
    effort: str | None = None
    effort_index: int | None = None


def hook_args(adapter: AgentAdapter, hook: HookSpec, home: Path) -> list[str]:
    """What ``aisquare hook`` is given for ``hook``: its subcommand, the agent and the
    event for :data:`GENERIC_HOOK`, and the config dir where the hook must be told it."""
    argv = [hook.command]
    if hook.command == GENERIC_HOOK:
        argv += ["--agent", adapter.id, "--event", hook.event]
    if adapter.capabilities.hook_names_home:
        argv += ["--config-dir", str(home)]
    return argv


def config_home(
    adapter: AgentAdapter,
    home: Path,
    env: Mapping[str, str],
    explicit: Path | None = None,
) -> Path:
    """Resolve against the environment the selected executable will actually use.

    ``env[home_env]`` names the agent's home, which is its config dir only where its
    accounts say so (:meth:`AgentAccounts.config_dir`: Gemini CLI's names the folder its
    ``.gemini`` is in). A ``~olduser`` this machine does not have is kept as written
    (``paths.expand_user``), so ``paths.names_no_home`` still refuses to make it; a symlink
    loop is not resolved. Claude Code's directory, as ``core.agents`` names it, is
    ``core.agents._claude_home``.
    """
    named = env.get(adapter.home_env, "").strip()
    if explicit is not None:
        raw = explicit
    elif named and adapter.accounts is not None:
        raw = adapter.accounts.config_dir(paths.expand_user(Path(named)))
    else:
        raw = Path(named) if named else home / adapter.home_name
    path = paths.expand_user(Path(raw))
    if paths.names_no_home(path):
        return path
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


@dataclass(frozen=True)
class OptionValue:
    index: int
    value_index: int
    prefix: str
    value: str


def option_occurrences(args: Sequence[str], *options: str) -> Iterator[OptionValue]:
    """Read native option values up to the native CLI's own ``--`` boundary.

    The outer AISquare separator has already been consumed. Like the native
    CLI, ``-mfoo`` is a model; a literal dash-prefixed prompt needs native ``--``.
    """
    tokens = iter(enumerate(args))
    for index, arg in tokens:
        if arg == "--":
            break
        if arg in options:
            following = next(tokens, None)
            if following is not None and following[1] != "--":
                yield OptionValue(index, following[0], "", following[1])
            elif following is not None:
                break
        else:
            for option in options:
                if arg.startswith(option + "="):
                    yield OptionValue(index, index, option + "=", arg[len(option) + 1 :])
                    break
                if len(option) == 2 and arg.startswith(option) and len(arg) > 2:
                    yield OptionValue(index, index, option, arg[2:])
                    break


def option_values(args: Sequence[str], *options: str) -> list[str]:
    return [item.value for item in option_occurrences(args, *options)]


def without_options_named(
    under: Sequence[str],
    over: Sequence[str],
    *,
    once: Sequence[Sequence[str]] = (),
    switches: Sequence[Sequence[str]] = (),
    keyed: Sequence[str] = (),
    same: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """``under`` less each option ``over`` names (:meth:`AgentAdapter.merged_args`): one of
    ``once`` by any of its spellings (``("--model", "-m")``), with its value; one of
    ``switches``, which takes none, by any of its spellings; and an assignment through an
    option of ``keyed`` (``-c key=value``) to a key ``over`` assigns through one, each key on
    its own. A key of ``same`` is one choice with the option it maps to (Codex's ``model``
    and ``--model``, which ``once`` holds too): ``over`` naming the one takes ``under``'s
    other as well. Both are read up to the native ``--`` (:func:`option_occurrences`); the
    rest of ``under`` is kept, in its order."""
    dropped: set[int] = set()

    def drop(names: Sequence[str]) -> None:
        for item in option_occurrences(under, *names):
            dropped.update(range(item.index, item.value_index + 1))

    for names in once:
        if next(option_occurrences(over, *names), None) is not None:
            drop(names)
    given, held = _before_separator(over), _before_separator(under)
    for names in switches:
        if any(arg in names for arg in given):
            dropped.update(index for index, arg in enumerate(held) if arg in names)
    keys = {
        parsed[0]
        for item in option_occurrences(over, *keyed)
        if (parsed := config_assignment(item.value)) is not None
    }
    for key, names in (same or {}).items():
        if key in keys:
            drop(names)
        if next(option_occurrences(over, *names), None) is not None:
            keys.add(key)
    for item in option_occurrences(under, *keyed):
        parsed = config_assignment(item.value)
        if parsed is not None and parsed[0] in keys:
            dropped.update(range(item.index, item.value_index + 1))
    return [arg for index, arg in enumerate(under) if index not in dropped]


def _before_separator(args: Sequence[str]) -> list[str]:
    return list(args[: args.index("--")] if "--" in args else args)


def rewrite_option_values(
    args: Sequence[str], transform: Callable[[str], str], *options: str
) -> list[str]:
    """Transform values while preserving native spelling and the literal boundary."""
    result = list(args)
    for item in option_occurrences(args, *options):
        result[item.value_index] = item.prefix + transform(item.value)
    return result


def is_config_assignment(value: str) -> bool:
    return re.match(r"^[A-Za-z_][\w.-]*\s*=", value.lstrip()) is not None


def config_assignment(assignment: str) -> tuple[str, str] | None:
    key, sep, value = assignment.partition("=")
    if not sep:
        return None
    try:
        decoded = tomllib.loads("value=" + value)["value"]
    except (ValueError, RecursionError):
        decoded = value  # Native CLI validation owns malformed/future TOML values.
    return key.strip(), decoded if isinstance(decoded, str) else value


def model_overrides(agent: str, args: Sequence[str]) -> tuple[str | None, str | None]:
    """Explicit native model/effort wins over AISquare's configured defaults."""
    from aisquare.core.agent_adapters import get_adapter

    choice = get_adapter(agent).native_choice(args)
    return choice.model, choice.effort


def executable_name(binary: str) -> str:
    """Canonical native executable name, including Windows paths and npm shims."""
    name = binary.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    for suffix in (".exe", ".cmd", ".ps1"):
        if name.endswith(suffix):
            return name.removesuffix(suffix)
    return name


SCRIPT_RUNNERS = frozenset({"node", "nodejs"})
"""The interpreters an agent's npm shim runs under (``#!/usr/bin/env node``), which ``ps``
lists as ``node …/bin/<binary>``: the script is what the process runs (:func:`
process_executable`)."""


def process_executable(args: Sequence[str]) -> str | None:
    """What a process runs, from ``ps``'s words: its first word, or for an npm shim under its
    interpreter (:data:`SCRIPT_RUNNERS`) the script, the first word after the interpreter's
    options. Never a word further on: a shell, tmux or another agent whose arguments merely
    mention an agent (``zsh -c "… codex …"``, a tmux server's ``--agent codex``) runs none
    (#47's reopen). ``None`` for no words."""
    if not args:
        return None
    if executable_name(args[0]) not in SCRIPT_RUNNERS:
        return args[0]
    return next((word for word in args[1:] if not word.startswith("-")), None)


def fleet_extra_args(
    adapter: AgentAdapter, legacy: Sequence[str], native: Mapping[str, list[str]]
) -> list[str]:
    """Old fleet args belong to Claude; native argument lists name their owner."""
    return [
        *(legacy if adapter.capabilities.legacy_fleet_args else []),
        *native.get(adapter.id, []),
    ]


class BadEffortError(ValueError):
    """An explicit reasoning level is invalid for the selected agent."""


# --- accounts: one login per home directory, in numbered slots --------------------------
#
# ``core.claude_accounts`` owns the slot directories for every agent that has this
# slot; what differs per agent is here. One ladder numbers the slots of every agent
# (a managed slot's number is unique across them), and each agent's PLAIN home —
# whatever its binary uses in this shell — has a reserved number of its own.

UsageFetch = Callable[
    [str, Mapping[str, str], float],
    tuple[int, bytes] | tuple[int, bytes, Mapping[str, str]],
]
"""``(url, headers, timeout) -> (status, body[, headers])``: how an agent that reads usage
over the network reaches it. Supplied by the service layer; core never opens a socket. The
answer's headers are optional, so a fetch with none to give still works; they carry a
429's ``Retry-After``."""


@dataclass(frozen=True)
class SharePart:
    """One thing an agent's accounts can have in common (``[accounts] share`` names it,
    ``aisquare accounts share --enable`` turns it on): :attr:`name`, where it sits in the
    agent's config dir, and how the accounts come to share it."""

    name: str
    """What the operator writes: ``skills``, ``claude_md``, ``agents_md``. A name two agents
    both declare is one switch for both, each into its own entry."""
    entry: str = ""
    """Its entry in the agent's config dir (``AgentAccounts.config_dir`` of a home): a folder
    or a file. ``""`` for a merged part, which is no entry of one dir."""
    is_dir: bool = True
    """Whether :attr:`entry` is a folder (made empty in the plain home when it has none, so
    every account follows what is added there later) or a file (refused when the plain home
    has none: an empty one would hide the account's own)."""
    how: Literal["link", "merge"] = "link"
    """``link``: each managed account's entry becomes a link to the plain home's, its own
    kept beside it as ``<entry>.own-<stamp>`` until the part is turned off. ``merge``: the
    accounts' own copies are merged into one place once, and :attr:`AgentAccounts.memory`
    points every launch at it (nothing is linked)."""
    experimental: bool = False
    """The part can carry what is one account's alone (a login, a plugin store): said in the
    help, never on by default."""


class SharedMemory(Protocol):
    """How an agent's accounts share its auto-memory, the one ``merge`` part
    (:attr:`SharePart.how`): one directory per project, merged from every account the first
    time the part is turned on and handed to every launch (``AgentAccounts.memory``)."""

    root_name: str
    """The folder under the aisquare home that keeps the shared copies (``claude-shared``)."""
    override: str
    """The operator's own way of setting it that wins over this one, in the words the
    stand-down line uses (``its own --settings``)."""

    def key(self, cwd: Path) -> str:
        """The key the agent files a folder's memory under."""
        ...

    def projects(self, account: ClaudeAccount) -> Mapping[str, Path]:
        """The memory directories ``account`` holds, by project key, those that exist."""
        ...

    def apply(
        self, args: Sequence[str], operator_args: Sequence[str], directory: Path
    ) -> list[str] | None:
        """``args`` (a launch's own, the role's) with the agent's auto-memory pointed at
        ``directory``, merged into the arguments it already sets that way; ``None`` when
        ``operator_args`` (the operator's line: a binding's, a fleet's, what was typed) set it
        already, which wins (:attr:`override`)."""
        ...

    def warnings(self, account: ClaudeAccount) -> list[str]:
        """What is wrong with ``account``'s memory as it stands (the doctor row's words), or
        ``[]``."""
        ...


class AgentAccounts(Protocol):
    agent: str
    home_env: str
    """The variable naming the home a login lives in (``CLAUDE_CONFIG_DIR``, ``CODEX_HOME``)."""
    extra_env: tuple[str, ...]
    """Further per-slot variables, each set to the slot's own directory under ``cache``."""
    home_paths: Mapping[str, str]
    """Further per-slot variables, each with the file or folder in the slot's home it names
    (``{"X_DB": "x.db"}``), for an agent whose home variable does not move all of a login's
    files. Empty for one whose home holds everything (Claude Code's, Codex's, Kimi Code's)."""
    plain_vars: Mapping[str, str]
    """Each launch variable → where a launch onto a managed slot keeps the shell's own."""
    dir_name: str
    """The slots' parent under the aisquare home (``claude-accounts``, ``codex-accounts``)."""
    plain_slot: int
    """The plain home's slot number: Claude Code's 1, Codex's 0, and a negative one for an agent
    registered after them, since the managed ladder runs from 2 (``core.slot_number``)."""
    plain_label: str
    plain_runs: bool
    """Whether rlx starts agents on the plain home, so that it is one of the accounts once rlx
    took it on. ``False`` for an agent whose plain home is the person's alone (opencode's): the
    Accounts page names it where :meth:`plain_in_use`, and offers an account beside it."""
    install_command: str
    network_usage: bool
    """Whether :meth:`usage` leaves the machine (Claude's endpoint) or reads local files:
    a local reading is what the account's own sessions recorded, as fresh as their last
    turn, so a listing says how old it is, and it is keyed to no token it would send."""
    legacy_slots: bool
    """Its slots are those aisquare kept before any other agent had slots (Claude Code's),
    and read as they did then: their arrangement is the store's own ``claude_account`` table
    and project key, their plain slot is listed before its home exists, a role's binding to
    one takes a slot of any agent, and every listing names them as it did (the top level of
    ``accounts --json``, the Accounts page's first section, the doctor's ``claude-*`` rows).
    ``False`` for every other agent: its slots are keyed by its id (store v29's
    ``agent_account``) and listed after. One adapter at most."""
    noun: str
    """What prose calls one of its accounts: ``a Claude account``, ``a Codex account``."""
    relogin: str
    """What the human types in the agent's TUI to sign in again where it does not ask by
    itself, for an agent that signs in from its TUI (:meth:`sign_in_args` ``()``): Claude
    Code's ``/login``. ``""`` for an agent whose sign-in command signs in (Codex's)."""
    sign_out: str
    """How the human signs its plain home out, as a refusal to remove that slot says it:
    Claude Code's ``inside Claude Code (/logout)``, Codex's ``with `codex logout```."""
    shares_settings: bool
    """``[accounts] share_settings`` links a managed slot's settings to its plain home's
    (Claude Code's ``settings.json``, ``services.claude_accounts.share_settings``); ``False``
    for an agent whose settings are each slot's own (Codex's)."""
    share_parts: tuple[SharePart, ...]
    """What its accounts can share (``[accounts] share``, ``aisquare accounts share``): each
    part's name, its entry in the agent's config dir and whether it is linked or merged
    (:class:`SharePart`). Claude Code's are memory, skills, agents, commands, ``CLAUDE.md``
    and plugins; Codex's ``AGENTS.md`` and skills. ``()`` for an agent that shares none."""
    memory: SharedMemory | None
    """How its ``merge`` part is shared (:class:`SharedMemory`), or ``None`` for an agent
    with no such part. Read for the launch, never by name."""
    keychain_login: bool
    """Its login is kept in the macOS login Keychain (Claude Code's), which no process in an
    SSH login's security session can read. A fleet tmux server started from an SSH login on
    macOS, and every pane it opens, is in that session (``core.login_session``). So an SSH
    login starts no server for it, and it is never opened in a server an SSH login started
    (``services.fleet._refuse_a_server_from_ssh``, #20). Which item a slot's login is in is
    :meth:`keychain_item`'s, asked only when this is ``True``. ``False`` for an agent whose
    login is a file in its home (Codex's ``auth.json``): it starts the server from SSH, and
    that server is marked as one an SSH login started."""
    plan_units: Mapping[str, float]
    """Capacity units per plan, as :meth:`subscription` names it (lower case), which the
    balanced account pick weighs (``services.claude_accounts.balanced_pick``): Claude Code's
    ``max 20x`` four, ``max 5x`` one, ``pro`` a fifth. A plan it does not name counts one
    unit; empty for an agent whose plans are not weighed, every account of it one unit."""
    reserves_for_person: bool
    """The balanced pick keeps part of the week of the account the person uses for their own
    sessions (the status line's, else the agent's first account): Claude Code's, whose
    sessions ``asq-statusline`` reports. ``False`` for an agent whose accounts are all the
    fleet's to spend."""

    def keychain_item(self, account: ClaudeAccount) -> str | None:
        """The service name of the login Keychain item ``account``'s login is kept in on macOS,
        as the agent itself names it, for an agent of :attr:`keychain_login`: Claude Code's
        ``Claude Code-credentials``, with ``-`` and eight hex digits of the config dir's hash
        after it for a slot of its own (``core.claude_accounts.keychain_service``). It keys
        the row in which a process that can read the item says the login it holds
        (:meth:`login_fingerprint`; Claude Code's token and expiry), which a process whose
        Keychain is locked, an SSH login's, serves the Mac's readings for
        (``services.claude_accounts._logins``), and a removed slot's row is dropped by it. A
        locked read is a ``LoginUnreadable`` whose ``problem`` is ``"locked"``.

        ``None`` for an agent that names no item, and is never asked for one whose
        login is no Keychain item: its slots have no row, and their readings are served
        for its fingerprint as a file login's are. Never raises."""
        ...

    def refresh_args(self) -> tuple[str, ...]:
        """Arguments to the agent's binary that renew a slot's stale token quietly and wait for
        the answer: no terminal, no turn, no request to a model. They run headless, in the
        slot's session environment, when a usage read finds the token expired or refused
        (``token_expired``, ``token_rejected``), whether that read is a request
        (:attr:`network_usage`) or read off the slot's home
        (``services.claude_accounts._refresh_stale``). The refresh is claimed for the login
        the stale reading belongs to: Claude Code's token, another agent's
        :meth:`login_fingerprint`, so an agent that keeps no fingerprint (``None``) has none
        run. The row reads ``token_refreshing`` while they run, naming the agent in its
        reason and fix, then the login is read again. One retry follows a minute later, and
        only then is a log-in asked for. Claude Code's are ``mcp get`` of a server no one can
        have.

        ``()`` for an agent that declares none, and whose stale token then reads as it is.
        Codex renews its own ``auth.json`` in its sessions and reads its usage offline, so
        its slot never reads stale."""
        ...

    def sign_in_args(self) -> tuple[str, ...]:
        """Arguments to the agent's binary that start its own sign-in in a slot's env.

        Codex's are ``login --device-auth``: Codex prints a URL and a one-time code, and the
        human opens the URL on any device and enters the code there, so no browser on this
        machine and no localhost callback it must reach are needed, and it works over SSH
        (:meth:`browser_sign_in_args` keeps its browser's).

        ``()`` means the agent has no sign-in command: it signs in from its own TUI, which
        starts its first-run sign-in in a slot that has none (Claude Code's, whose ``/login``
        does it again; Gemini CLI's). A sign-in window then starts the binary in the slot
        with nothing after it, and waits until :meth:`login_fingerprint` changes
        (``services.claude_accounts.sign_in_landed``): the human signs in there and leaves
        it with the adapter's ``exit_command``. A slot with no login is told to sign in with
        it, after ``aisquare accounts run <slot>``, else with :attr:`relogin`: the doctor's
        accounts row and the Accounts page's ``!`` (``claude_accounts.usage_fix``)."""
        ...

    sign_in_steps: str
    """What the human does in :meth:`sign_in_args`'s sign-in, as ``accounts add`` and the
    sign-in pane say it after the command they name: Codex's ``open the URL it prints, on any
    device, and enter the code it shows``. ``""`` for an agent that signs in from its TUI,
    whose own words say what to do there."""

    def browser_sign_in_args(self) -> tuple[str, ...]:
        """Arguments to the agent's binary for its sign-in through a browser on this machine,
        where :meth:`sign_in_args` signs in without one: Codex's ``login``, whose browser
        sends the login to a localhost callback. ``aisquare accounts add --browser`` runs
        them, for a login that refuses the other way (a ChatGPT workspace that does not allow
        device codes). ``()`` for an agent with no such choice, Claude Code's: ``--browser``
        is refused for it."""
        ...

    browser_sign_in_hint: str
    """When :meth:`sign_in_args`'s sign-in fails and :meth:`browser_sign_in_args` is the way,
    as a sign-in that ended with no login says it, before the command that runs the browser's:
    Codex's names where device-code sign-in is turned on. ``""`` for an agent with no browser
    sign-in to choose."""

    sign_ins: tuple[SignIn, ...]
    """The ways to sign in a person chooses from, a new slot's first unless told: opencode's
    account, and the keys of a few providers. ``()`` for an agent with one,
    :meth:`sign_in_args`."""

    def sign_in_for(self, name: str | None, account: ClaudeAccount | None = None) -> SignIn | None:
        """The way called ``name`` (the first for ``None``), one :attr:`sign_ins` does not list
        among them (any provider's key); the way ``account`` was signed in, where it was, so
        that logging in again asks for the same. ``None`` for no such way, and always for an
        agent with one."""
        ...

    opt_in: bool
    """Whether an automatic pick (headroom, the order's rank 1, a hand-over, one crossing onto
    it from another agent) takes an account of it only once the owner opted it in: ``accounts
    enable``, or naming it the machine's default (``core.claude_accounts.needs_opt_in``,
    whose marker field is a Kimi-backed slot's, ``claude_kimi.AUTO_FIELD``). A flag and a
    role binding run it all the same. Kimi Code's (decision 100, as a Kimi-backed Claude
    Code slot's, decision 9): a Kimi plan's quota is spent only where the owner said. False
    for Claude Code's and Codex's.

    Nor has a hand-over anywhere on such an agent to go until it has a slot
    (``services.handoff.other_agents``). Whether rlx offers the agent at all is its switch's to
    say, never this (``core.claude_accounts.offered_agents``)."""

    limits_from_errors: bool
    """Whether an account of it whose usage cannot be read now still has room in a pick while
    no limit mark is in force on it (``services.claude_accounts.headroom_decision``), as a
    Kimi-backed Claude Code slot has: its limits come from the errors its sessions hit (each
    quota its ``StopFailure`` names marks the account), and a reading is a figure on top.
    Kimi Code's: it renews its access token in its own sessions alone, so a slot idle past
    the token's life reads ``token_expired`` until one starts there. False for Claude Code's
    and Codex's, whose readings are their limits."""

    regions: tuple[str, ...]
    """The regions its sign-in can be pointed at, in rlx's names (``global``, ``china``) as
    ``accounts add --region`` takes them, the first the one a new slot gets unless told
    (:meth:`prepare_slot`): Kimi Code's, whose ``kimi login`` signs in to one of two. ``()``
    for an agent whose one sign-in serves everywhere (Claude Code's, Codex's): ``--region``
    is refused for it."""

    def prepare_slot(self, home: Path, region: str | None) -> None:
        """Ready a new slot's ``home`` before its first sign-in runs (``core.claude_accounts.
        create_account``): Kimi Code's names the region its ``kimi login`` signs in to,
        ``region`` (one of :attr:`regions`) or the first of them. Nothing for an agent with no
        :attr:`regions`. ``OSError`` when the home cannot be written."""
        ...

    def by_hand(
        self, home: Path, folder: Path, argv: Sequence[str], env: dict[str, str]
    ) -> AgentStart:
        """How ``argv``, the agent's program with the words a person gave it, is started on the
        account at ``home`` from ``folder`` (``accounts run``, a sign-in in a terminal, the
        renewal of one), ``home`` readied for it and ``env`` changed in place. An agent that
        starts a project's own code unasked holds that back here as a launch does
        (``AgentAdapter.held_back``), and starts in a folder of rlx's what would run the code of
        the one it is in. ``argv`` as it is for an agent that asks its own question.
        ``ValueError`` or ``OSError``, saying why, for words it cannot be started with so."""
        ...

    profile: SlotProfile | None
    """What rlx itself keeps in a slot to say who is signed in there, when the agent's own
    login names nobody: Kimi Code's ``/me`` answer (decision 104). ``None`` for an agent whose
    login file names its person (Claude Code's ``.claude.json``, Codex's ``auth.json``)."""

    def plain_home(self, home: Path, plain: Mapping[str, str]) -> Path:
        """The plain home, from the shell's own launch variables (``plain``)."""
        ...

    def plain_in_use(self, home: Path, plain: Mapping[str, str]) -> bool:
        """Whether the person has used the agent in that home, where rlx starts none on it
        (:attr:`plain_runs`); ``False`` for an agent it does."""
        ...

    def launched_account(
        self, env: Mapping[str, str], accounts: Sequence[ClaudeAccount]
    ) -> ClaudeAccount | None:
        """The one of ``accounts`` (its own) that the agent's binary started with ``env``
        runs on, if any: the slot whose home it reads (``core.claude_accounts.
        account_in_home``), Claude Code's by the ``.claude.json`` it reads, the plain one's
        being beside its directory. What ``[accounts]`` sharing shares into."""
        ...

    def config_dir(self, slot_dir: Path) -> Path:
        """The config dir the agent reads in a home :attr:`home_env` names (a slot's, the
        plain one): where its hooks file, settings and login are. The home itself for
        Claude Code and Codex; Gemini CLI's names the folder its ``.gemini`` is in."""
        ...

    def transcript_roots(self, config_dir: Path) -> tuple[Path, ...]:
        """The folders under ``config_dir`` (an account's, :meth:`config_dir`) that hold its
        sessions' transcripts, every one its reader's ``AgentTranscript.conversations`` lists
        there among them: how a transcript's path names the account it ran on, which the
        usage sweep and a Stop's first record ask (``services.usage_stats``). Claude Code's
        ``projects``, Codex's ``sessions``; ``()`` for an agent whose transcripts are kept
        nowhere an account names."""
        ...

    def identity(
        self, account: ClaudeAccount, *, env: Mapping[str, str] | None = None
    ) -> ClaudeIdentity | None: ...
    def signed_in(self, account: ClaudeAccount, *, fresh: bool = False) -> bool:
        """A login is recorded in the slot and usable; ``fresh`` reads the store it is kept in
        again rather than take the read this process kept (Claude Code's Keychain, until
        something can have changed the item: ``claude_accounts.forget_keychain_reads``)."""
        ...

    def subscription(self, account: ClaudeAccount) -> str | None: ...
    def pays_per_use(self, account: ClaudeAccount) -> bool:
        """Whether ``account`` is paid for by use: :meth:`usage` then says what it cost
        (``ClaudeUsage.spend``) and no window, from files on this machine, so it is read each
        time and never from the usage cache. ``False`` for an agent whose logins are plans."""
        ...

    def token_state(self, account: ClaudeAccount) -> str:
        """``ok``, ``expired`` or ``missing`` — read, never refreshed; ``unreadable`` when the
        store the login is kept in would not say (a locked Keychain), which is no login to
        do again."""
        ...

    def usage(
        self,
        account: ClaudeAccount,
        *,
        now: datetime | None,
        fetch: UsageFetch,
        fresh: bool = False,
    ) -> ClaudeUsage:
        """The slot's usage windows, or why they cannot be read; ``fresh`` reads its login
        again, as :meth:`signed_in`'s does (after Claude Code's quiet refresh of a stale
        token, the token it left)."""
        ...

    def limit_from_transcript(
        self, path: Path, *, now: datetime | None = None
    ) -> LimitNotice | None:
        """A usage limit the session's own transcript records at its end, or ``None``."""
        ...

    def failed_turn(self, path: Path) -> FailedTurn | None:
        """The transcript's newest turn when it ended on an error that fired no hook, or
        ``None`` (an agent whose hooks report every failure: ``None`` always). Read on
        every fleet listing of a working row, so it reads only the transcript's end."""
        ...

    def login_fingerprint(self, account: ClaudeAccount) -> str | None:
        """A digest of the login stored for ``account`` (its tokens), never a token: what a
        sign-in window opened over a login still on disk waits to see change, so that login
        does not count as the new one at the first poll
        (``services.claude_accounts.sign_in_landed``). ``None`` when no usable login is
        stored. Read afresh. Raises ``core.claude_accounts.LoginUnreadable`` with the reason
        when the store would not say (a locked Keychain, its ``problem`` ``"locked"``):
        ``None`` there would let the login already stored land. For an agent of
        :attr:`keychain_login`, the rows' look on every tick asks it through Claude Code's
        Keychain memo, by :meth:`keychain_item` (``core.claude_accounts.item_login``): once,
        and again only once something can have changed the item (focus, the Accounts page
        opened, a forced refresh: ``forget_keychain_reads``). Its row
        carries no expiry, so a locked process serves that login's readings until the row
        names another."""
        ...

    @property
    def trust(self) -> FolderTrust | None:
        """Where the agent records that the human trusts a folder, per account; ``None``
        for an agent that asks nothing per folder (no trust to share between accounts)."""
        ...

    project_answers: ProjectAnswers | None
    """A person's answers about the projects whose own code the agent would run, for an agent
    that has no question of its own about it (opencode): rlx asks. ``None`` for one that asks."""


class FolderTrust(Protocol):
    """One agent's folder-trust records, one set per account home: what ``[accounts]
    share_trust``, ``accounts trust`` and ``--sync`` copy between that agent's accounts
    (``services.claude_accounts.share_for_launch``), so an agent on an account that was
    never asked does not stop at the question a yes on another account answered.

    ``file_name`` names the file that holds them in a note, or the folder (Kimi Code's
    ``workspace-trust/``, one record a trusted root). A scope's ``folder`` is the
    folder resolved and its ``key`` what a yes there records, the canonical repository
    root in a git checkout, else the folder (``core.claude_sharing.trust_scope``, which
    both Claude Code and Codex 0.162.1 record by): :meth:`scope` reads it in the agent's
    own rules. The records read as ``{key: yes}``, ``False`` for a decision against it
    that a share never overrides."""

    file_name: str

    def scope(self, base: TrustScope) -> TrustScope:
        """``base`` in this agent's rules: its spelling of ``key``, and in ``covering`` every
        entry that decides whether it asks in ``folder``, in the order the agent reads them,
        the first one there deciding (:func:`trusted_by`)."""
        ...

    def read(self, account: ClaudeAccount) -> dict[str, bool]:
        """The account's records, ``{key: trusted}`` in the file's order. Raises
        ``core.claude_sharing.SharingError`` saying why they cannot be read, its
        ``NotStartedYet`` when there is nothing to add to yet."""
        ...

    def grant(self, account: ClaudeAccount, *keys: str) -> list[str]:
        """Record a yes for each of ``keys`` in the account's file; those written. A key
        already trusted is left out, and nothing else in the file changes. Raises
        ``core.claude_sharing.SharingError``, the file left as it was."""
        ...


@dataclass(frozen=True)
class ProjectPart:
    """One thing a project brings for an agent, as a person is asked about it."""

    name: str
    """What they know it by: a file from the project's top, a package, a server's name."""
    what: str
    """``a plugin``, ``an MCP server: npx db-mcp``, ``settings``."""
    runs: bool
    """Whether it is code by itself, which starts with the agent."""


class ProjectAnswers(Protocol):
    """A person's answers about the projects whose own code an agent runs, for an agent that
    asks nobody itself (opencode): rlx asks them, once a project, and keeps the answer in each
    account (:attr:`AgentAccounts.trust`, whose ``read`` has every one). Until one is there the
    agent starts without that code. A yes and a no are a person's alone
    (``services.project_trust``). ``scope`` is the folder the agent works in
    (``claude_sharing.trust_scope``; a worktree still to be made: ``worktree_scope``). Each method
    raises ``core.claude_sharing.SharingError`` for a record that cannot be read or written."""

    def brings(self, scope: TrustScope) -> tuple[ProjectPart, ...]:
        """What the project of ``scope`` has that the agent would read or run, its code first."""
        ...

    def said(self, scope: TrustScope, home: Path) -> bool | None:
        """What the account at ``home`` holds of ``scope``'s project; ``None`` for no answer."""
        ...

    def allow(self, account: ClaudeAccount, scope: TrustScope) -> None:
        """Keep a yes to ``scope``'s project, in place of a no, for all that :meth:`brings` names
        there."""
        ...

    def copy(self, other: ClaudeAccount, account: ClaudeAccount, key: str) -> None:
        """Give ``account`` the yes ``other`` has for ``key``, as it was given; never over a no."""
        ...

    def refuse(self, account: ClaudeAccount, key: str) -> None:
        """Keep a no for ``key`` (``TrustScope.key``), in place of a yes."""
        ...

    def forget(self, account: ClaudeAccount, key: str) -> bool:
        """Take the answer for ``key`` back, a yes or a no; whether there was one."""
        ...


class SlotProfile(Protocol):
    """Who a slot is signed in as, kept by rlx in the slot (:attr:`AgentAccounts.profile`):
    the name a person reads there (an email, else a nickname) and the plan tier, for display
    alone (decision 104). Never an id, never a token; and what it names never reaches the
    store, a log, the board or metrics: a usage wait is keyed by a digest of it
    (``services.claude_accounts._login_key``), a removed slot's role bindings are not
    retargeted to it, and the slot's removal deletes :attr:`files` rather than keep them in
    the retired folder."""

    files: tuple[str, ...]
    """The files it is kept in, by their names in the slot's home."""

    def refresh(
        self, account: ClaudeAccount, *, now: datetime, fetch: UsageFetch, force: bool = False
    ) -> None:
        """Ask the agent's service who ``account``'s login is, when the profile is missing, old
        or another login's (or ``force``: the person just changed the login in the agent), and
        keep the answer: what a sign-in that landed runs
        (``services.claude_accounts.complete_sign_in``), so a new login reads as itself at
        once. Best effort: a refusal, the network or a file that cannot be written leave the
        profile as it was."""
        ...

    def workspace(self, account: ClaudeAccount) -> str | None:
        """The name of the workspace ``account``'s login is on (Kimi Code's personal one or a
        Kimi Business one), for display; ``None`` while unread."""
        ...

    def refused(self, account: ClaudeAccount, *, ref: str) -> PlanRefusal | None:
        """Whether ``account``'s login is on a plan or workspace the agent's service refuses
        to serve it on (Kimi Code's: no Kimi Code), with the fix, which names ``ref`` in its
        commands, each a shell's (``core.program.shell_advice``); ``None`` otherwise. Such a
        login is out of every automatic choice (``services.claude_accounts.auto_pickable``)."""
        ...

    def note_turn(self, account: ClaudeAccount, failure: str | None, *, now: datetime) -> bool:
        """How a turn on ``account`` ended, from its hooks: ``failure`` is the words it failed
        with, ``None`` for a turn that ended. The service's refusal of the plan is kept
        (:meth:`refused` reads it after), and a turn that ends clears it. Whether the turn was
        that refusal. Reads the slot's own files alone: every turn's end of the agent asks."""
        ...


def trusted_by(records: Mapping[str, bool], scope: TrustScope) -> str | None:
    """The entry of ``records`` (:meth:`FolderTrust.read`) that trusts ``scope``'s folder,
    or ``None``: the first of ``scope.covering`` the records hold decides."""
    for key in scope.covering:
        said = records.get(key)
        if said is not None:
            return key if said else None
    return None


def held_secrets(patterns: Sequence[str], names: Iterable[str]) -> list[str]:
    """Each of ``names`` (an environment's) that ``patterns`` name
    (:attr:`AgentCapabilities.tool_child_secrets`: a whole name, or a prefix ending in ``*``),
    sorted; never a value."""
    exact = {pattern for pattern in patterns if not pattern.endswith("*")}
    prefixes = tuple(pattern[:-1] for pattern in patterns if pattern.endswith("*"))
    return sorted({name for name in names if name in exact or name.startswith(prefixes)})
