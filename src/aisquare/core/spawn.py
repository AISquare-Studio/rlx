"""Every place this CLI starts a process, and whether it carries an identity.

Tracing identity is PROCESS-level: it rides in ``ANTHROPIC_BASE_URL`` plus the
``X-Agent-Name``/``X-Pipeline-Id`` pair in ``ANTHROPIC_CUSTOM_HEADERS``, and a
child inherits the parent's environment unless told otherwise. That makes every
``subprocess``/``exec`` call in this package a decision — traced or excluded —
and an *undecided* one is not neutral: a probe subprocess that inherits a real
role's identity mints a junk Run under that role and corrupts the dataset the
morning experiments measure.

The headers are not the whole identity. A traced launch also exports a MARKER
beside them — :data:`MARKER_ENV_VARS`, written by
``services.explainability.trace_marker`` — and that is what a process
DOWNSTREAM of the agent keys its records on: ``core.insights.run_key`` files
every insight under the run key, and the session→Run join the hook writes reads
the rest. So a child that keeps the marker files its work under the parent's
Run even when its own model traffic is untraced — which is why
:data:`IDENTITY_ENV_VARS`, not :data:`TRACING_ENV_VARS`, is what a stripping
seam removes.

The names are deliberately not re-spelled in this prose. The marker started as
a pair and is three names now, and every place that had written the pair out by
hand had to be found and widened by hand when the third arrived — one of them
was missed, and a session inherited a stale run trace id and filed its join
against the previous session's Run. Point at the tuple; it is the inventory.

So the decisions are written down here rather than left implicit, and
``tests/test_spawn_seams.py`` walks the AST of this package on every run to
assert that ``SEAMS`` still names every call site that exists. A docstring
inventory drifts silently the first time someone adds a ``subprocess.run``;
this one fails the build instead. That is the whole reason the registry lives
in ``src`` and not in the test: it is the artefact, the test is only the latch.

``untraced_env`` is how a seam acts on an "excluded" ruling.

THE INVENTORY (see ``SEAMS`` for the machine-readable copy)

Traced — these ARE the agent, and are meant to carry an identity:
  * ``cli/launch.py::_exec`` — ``aisquare launch`` replaces itself with the
    agent. Wired by ``services.explainability.wire_session``.
  * ``cli/team.py::spawn`` — ``aisquare team spawn --exec``, same wiring.

Excluded, and actively stripped — these talk to a model or to us, and would
otherwise inherit a live identity:
  * ``core/harness.py::probe_model`` — runs ``claude -p`` once per alias to
    check entitlement. A real LLM process, but NOT a session: it is a
    yes/no question about the account, and a Run for it is pure noise
    attributed to whoever happened to be probing.
  * ``services/persona_import.py::draft_with_manager`` — ``persona import``'s
    manager engine: one headless ``claude -p`` under the manager role's binding
    that turns a source into a persona draft (docs/plans/spawn-personas.md
    §3.9). A real model process but not a session — like the probe, one
    question and one answer — so a Run for it would be attributed to whoever
    happened to import.
  * ``services/hooks.py::_detach`` — a detached ``aisquare hook hand-over`` of
    our own. A background worker of ours is not an agent session and has no
    business wearing one's identity; it also outlives the pane whose hook
    started it, which is the whole point of detaching it.
  * ``services/bedrock_bridge/lifecycle.py::_spawn`` — an Amazon Ergo slot's
    local bridge to Bedrock, detached. It talks to a model on Claude Code's
    behalf but is no session: one bridge serves every agent on the slot and
    outlives each, so it wears no agent's identity.
  * ``services/claude_accounts.py::_run_token_refresh`` — ``claude mcp get``
    of a server no one has, on an account whose token went stale: Claude
    Code's own startup refreshes the token. No model request; a chore on the
    account, in a plain session's environment, so no identity.

Excluded, nothing stripped — these are not model processes at all, and
narrowing their environment would be change without a reason:
  * ``core/claude_accounts.py::_ask_keychain`` — ``/usr/bin/security
    find-generic-password`` on macOS: the Claude Code login an account's
    Keychain item holds, read for its usage. No model.
  * ``core/claude_accounts.py::_run_security`` — ``/usr/bin/security`` on macOS, for the
    home's move (#31): an account's Keychain item read, copied to its new name through
    ``security -i`` on stdin, and the old one deleted. No model.
  * ``core/agents.py::hook_binary_version`` — ``<hook's aisquare> --version``,
    a string: doctor asking another install of this CLI what version it is,
    so hooks that name a stale binary stop grading as healthy (#84).
  * ``core/workspace.py::git_common_root`` — ``git rev-parse``; stripped, as every
    git seam is (:func:`git_env`).
  * ``core/workspace.py::repository_has_hooks`` — ``git config --get core.hooksPath`` and
    ``git rev-parse --git-path hooks``, for the line a guarded spawn says (#96, #97);
    stripped, as every git seam is.
  * ``services/ci_snapshot.py::_git`` — the CI test bed's snapshot plumbing
    (``stash create``, ``update-ref``, ``rev-parse``, ``remote get-url``). No
    model; stripped anyway because it runs inside a traced session's hook and
    a child of a hook is not the agent.
  * ``core/editor.py::edit_text`` — the operator's ``$EDITOR``. It is theirs,
    and it should get their environment.
  * ``core/clipboard.py::write`` — the platform's clipboard tool (``pbcopy``,
    ``clip.exe``, ``wl-copy``, ``xclip``, ``xsel``), handed a copy's text on
    stdin. No model.
  * ``core/clipboard.py::_run_picture`` — the same for a picture (``osascript``,
    PowerShell, ``wl-copy``, ``xclip``): the share card's PNG. No model.
  * ``core/folders.py::_run_show`` — ``open -R``, ``explorer /select`` or ``xdg-open``:
    the file manager on a picture the person saved. No model.
  * ``core/clipboard.py::_ask`` — ``tmux show-environment SSH_CONNECTION`` in the
    user's own tmux, and ``ps`` for this process's ancestors: whether the session
    is remote. Strings, no model.
  * ``core/process_table.py::work`` — the one place ``_run`` runs ``ps -A -o pid=,ppid=``
    (which processes are below a fleet pane's) and ``lsof -p`` on those, where there is no
    ``/proc`` (which files they hold open, #24), on a thread the listing can leave behind
    when the tool cannot be killed. Numbers and paths, no model.
  * ``core/procs.py::_inspect_ps`` — ``ps -o ppid=,lstart=,comm=`` on macOS and the BSDs:
    one process's parent, start and image, for the proof behind a session's own MCP
    server row (``services/mcp_host``). A string, no model.
  * ``core/instance_scan.py::_ps`` — ``ps -U <uid> -o pid=,ppid=,etime=,tty=,command=``: this
    user's processes, for the instance gate's look for an asq older than the registry (#21).
    A listing, no model.
  * ``core/instance_scan.py::_environment`` — ``ps -E -p <pid>`` on macOS and the BSDs: one
    such asq's ``AISQUARE_HOME``/``HOME``, whether it runs on this home (#21). No model.
  * ``core/process_table.py::ps_text`` — ``ps -A -o pid=,ppid=,pcpu=,rss=,etime=,state=,comm=``:
    every process at once, for ``fleet top``, asq's Agent resources page, a stopped agent's tree
    (``services.suspended``) and auto-stop's look for an agent's own running work (AS1). A
    listing, no model.
  * ``core/file_events.py::_run`` — ``ps -A -o pid=,ppid=,uid=,comm=`` then ``top -l 1 -pid
    <pid>`` on macOS: the footprint of the file-event service, fseventsd, for the Doctor, a
    busy hold's reason, power saver and the watcher (#92, FS1). A listing and a size, no model.
  * ``services/file_events.py::_ask_macos`` — ``osascript`` on macOS: the Doctor's *Free it*,
    fseventsd restarted behind macOS's own administrator dialog (FS1). One fixed line, only
    ever from a person's click. No model.
  * ``services/leftovers.py::_ps`` — ``ps -U <uid>``: this user's processes, for the
    background processes an ended agent left running, which rlx says and never ends (FS1). A
    listing, no model.
  * ``services/power_saver.py::_run_quietly`` — ``ionice -c3`` (and ``-c0`` back) on the
    agents' processes, power saver's idle I/O class on Linux (PS1). The OS's tool, no model.
  * ``cli/watch.py::action_open_transcript`` — a pager/viewer on a file.
  * ``cli/ui/terminal.py::wsl_path`` — ``wslpath -u`` on a Windows path pasted into a
    pane under WSL (#288). A path converter, no model.
  * ``core/paths.py::restrict_to_owner`` — ``icacls``, locking the
    credentials file to this account on Windows. A permissions tool, not a
    model process; it is also the seam that guards the API key, so an
    inherited base URL is irrelevant to it either way.
  * ``core/paths.py::_whoami_sid`` — ``whoami /user``, reading this
    account's SID so the ``icacls`` above can name a trustee that cannot be
    spoofed by a stray ``USER`` in the environment. Same argument as its
    caller.
  * ``services/explainability_ops.py::install_sdk`` — ``pip install``.
  * ``services/install_route.py::run_installer`` — ``uv tool install --force``,
    ``aisquare upgrade`` replacing its own install. A package manager, not a
    model process.
  * ``services/install_route.py::run_captured`` — the NEW install after an
    upgrade, asked ``--version`` and ``agents refresh-hooks``. Our own CLI, like
    ``core/selfcli.py::run`` below.
  * ``services/lifecycle.py::_spawn_mover`` — ``rlx --json move-home --yes``, the home's
    mover, started detached by ``rlx upgrade`` (0.10.2.1): it pauses the fleet it may run
    beside, so it outlives the terminal that started it. Stripped, its fleet row too.
  * ``services/home_migration.py::_lock_held`` — ``lsof -w -t -- <index.lock>``: whether a
    live process holds git's lock in a worktree the home's move paused an agent in, before
    the move removes a stale one (0.10.2.1). Pids, no model.
  * ``services/home_place.py::_refuse_by_trying`` — this Python, with a few lines of ours that
    try in a folder the person chose whether its disk can hold rlx's home (0.10.8). In a
    process of its own, as a disk that stops answering would hold ours. No model.
  * ``services/install_route.py::exec_replace`` — ``uv tool uninstall``, the
    last step of ``aisquare uninstall``, which this process becomes.
  * ``core/selfcli.py::exec_self`` — asq handing its terminal to ``aisquare
    upgrade`` or ``uninstall`` (the Doctor view's buttons), and ``upgrade
    --reopen`` opening asq again. Our own CLI, like ``core/selfcli.py::run``.
  * ``services/explainability_ops.py::sdk_doctor`` — the SDK's own doctor
    script. Not stripped: it needs the ``EXPLAINABILITY_*`` environment to
    diagnose the machine it is running on.

Excluded, the fleet's own plumbing (docs/plans/fleet-tui.md §3.4):
  * ``core/tmux.py::_tmux`` — every tmux command, stripped: the private server
    outlives every agent and would hand an inherited identity to all of them.
  * ``core/tmux_control.py::_spawn_client`` — the UI's one long-lived ``tmux -C`` client
    per server, which carries the pane on screen's commands; stripped, since its
    ``attach-session`` starts a server when none runs.
  * ``core/selfcli.py::run`` — our own CLI as a subprocess for the fleet UI's
    onboarding (``init``, ``doctor``); no model process; not stripped, for the
    same reason ``sdk_doctor`` is not.
  * ``cli/fleet.py::_exec_attach`` — ``tmux attach``, a terminal client.
  * ``services/fleet.py::_git`` — ``git worktree`` (add, remove, list) and the
    branch queries behind ``fleet reap`` (§3.5); no model, stripped, as every git
    seam is (:func:`git_env`).
  * ``services/handoff.py::_git`` — ``git status``/``log``/``branch`` read into a hand-off
    brief across agents (task #15 of #113); no model, stripped, as every git seam is.
  * ``services/fleet.py::_run_native`` — ``codex queue`` for ``fleet tell`` to a
    busy Codex agent: a client of the agent's local session store, no model;
    stripped, so the caller's identity is not handed to a Codex process.
  * ``services/ngrok_tunnel.py::popen_tied`` — the R panel's ngrok, under the
    parent that ends it with this process; a tunnel to ``127.0.0.1``, no model,
    not stripped.
  * ``services/captain/speaker.py::run_subprocess`` — the captain's speech
    synthesiser (``powershell.exe`` + System.Speech, ``say``, ``spd-say``), the
    text on stdin or as one argument; no model process, and stripped anyway:
    a synthesiser has no use for an identity, and ``powershell.exe`` is a shell.

Excluded, command reports (docs/command-reports.md):
  * ``services/command_reports.py::run_command`` — ``asq exec``'s command, the
    operator's or agent's own, with its environment unchanged: running it through
    the wrapper must not change what it does. Not stripped; it is the caller's
    action, under the caller's identity, exactly as if run directly.
  * ``core/source_revision.py::_git`` — ``git rev-parse`` and ``git ls-files``
    for the per-file source identity a ``--project`` report records; no model,
    stripped, as every git seam is (:func:`git_env`).

NOT a spawn seam, and not fixable here: Claude Code subagents (``Task``) and
Workflow agents run IN-PROCESS inside one agent and inherit its environment
verbatim, so they collapse into the parent's identity — one pipeline session,
one trace, one AGENT span (runner receipt, 2026-08-17). Process is the identity
boundary. Nothing in this module can change that; it is a property of where
those agents run.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

#: The HEADER half of a tracing identity — the routing the wiring sets, and the
#: names it stands down on when the operator already owns them. Kept beside the
#: seam registry rather than imported from ``services.explainability`` because
#: ``core`` does not depend on ``services`` — ``tests/test_spawn_seams.py`` pins
#: the two against each other so they cannot drift apart. What a seam strips is
#: :data:`IDENTITY_ENV_VARS`, which is this plus :data:`MARKER_ENV_VARS` below.
TRACING_ENV_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_CUSTOM_HEADERS")

LAUNCH_AGENT_ENV = "AISQUARE_LAUNCH_AGENT"

#: The pid ``aisquare launch`` ran as, which the agent it execs keeps (POSIX): a hook
#: whose agent hands it this pid (``AgentCapabilities.pid_env``) is the launch's own
#: process (``core.agent_sessions.own_process``).
LAUNCH_PID_ENV = "AISQUARE_LAUNCH_PID"

#: The MARKER half, and the INVENTORY of it: the run key, the role the launch
#: ran as, and — when the launch owns its Run rather than letting the proxy key
#: it — the gateway Run key, all exported beside the headers by
#: ``services.explainability.trace_marker``. Duplicated here for the same reason
#: as above, and pinned to the wiring's own names by
#: ``tests/test_spawn_seams.py`` in both directions.
#:
#: THIS TUPLE IS WHERE A NEW MARKER IS ADDED, and everything that strips,
#: unsets or disowns an identity reads it rather than naming its members: the
#: seams here through :data:`IDENTITY_ENV_VARS`, the printed ``team spawn``
#: prelude, and ``services.explainability.disown_inherited_trace``. It went from
#: two names to three once, and the copies that were prose rather than reads had
#: to be chased down one at a time — the one in the spawn prelude was missed.
#:
#: They are not decoration: ``core.insights.run_key`` files every insight under
#: the run key when it is set, and the hook reads the marker to write the
#: session→Run join. Stripping only the headers left an excluded child with the
#: parent's run key — measured on the tmux seam, where the private server hands
#: its environment to every window: an agent that then launched untraced (the
#: default) filed its insights and its join under whoever started the server,
#: which ``trace_marker``'s own docstring calls "worse than no record because it
#: reads as evidence".
MARKER_ENV_VARS = (
    "AISQUARE_PIPELINE_ID",
    "AISQUARE_TRACE_AGENT_NAME",
    "AISQUARE_RUN_TRACE_ID",
    "AISQUARE_LAUNCH_ID",
    LAUNCH_AGENT_ENV,
    "AISQUARE_FLEET_AGENT",
)

AGENT_TREE_ENV = "AISQUARE_AGENT_TREE"
"""The tree of the agent a launch starts (its directories, ``os.pathsep``-joined), in that
agent's environment and so its tools' shells (``services.agent_launch.name_tree``): a board
command run there reads a file it is named only in it (``services.store_broker.read_named``).
Not part of the tracing identity, and stripped by :func:`untraced_env` as the broker's scope
is: a tmux server an agent's shell starts hands its environment to every window, a person's
shell too, and that shell is no agent's."""

MANAGER_DIR_ENV = "AISQUARE_MANAGER_DIR"
"""A manager's own state folder, ``<rlx home>/projects/<project id>/manager``, in the
environment of a manager-role launch (``services.agent_launch.name_tree``): where the manager
protocol keeps its contracts, outside its checkout, and the one place outside its tree a board
command it runs reads a file it is named in (``services.store_broker.manager_folder``, #104).
Stripped by :func:`untraced_env`, as the tree is."""

#: Everything :func:`untraced_env` removes: the whole identity, header and
#: marker. Separate from :data:`TRACING_ENV_VARS` because that tuple has a
#: second job — it is the stand-down list the wiring shares, and it is joined
#: into a shell snippet the CLI prints — so widening it in place would change
#: user-visible output and the reserved-var guard.
IDENTITY_ENV_VARS = (*TRACING_ENV_VARS, *MARKER_ENV_VARS)

TMP_KEY_ENV = "AISQUARE_TMP_KEY"
"""The agent's own temporary directory's key, a fleet window's alone (``fleet.spawn``'s
``-e`` pair, from its launch spec): ``aisquare launch`` makes ``<home>/tmp/<key>`` its
``TMPDIR`` (``services.agent_tmp``, #57)."""

OUTER_TMPDIR_ENV = "AISQUARE_OUTER_TMPDIR"
"""The ``TMPDIR`` an agent's launch inherited (``""``: none), kept beside the agent's own: a
tmux server started from the agent's tool shell gets it back (:func:`tmux_client_env`), so no
window opened there by hand is left with a directory that goes when the agent ends."""

#: The variables that tie a process to one board, seat or role. A fleet window gets
#: each of its own (``fleet.spawn``'s ``-e`` pairs). A tmux server copies the
#: environment of the client that starts it into its global environment, and every
#: window opened on it inherits that, so none of these may reach a server (fix 3 of
#: the fleet-board card, follow-up tsk_01m3k89bkhpj): the owner's asqui launcher
#: exported the launch folder's git root as AISQUARE_TEAM_HUB, and the server it
#: started pinned every window opened there by hand to that board. The switches
#: (``AISQUARE_TEAM``, ``AISQUARE_TEAM_DELTA``) are not here: a shell that sets one
#: has made a choice for its whole fleet.
TEAM_ENV_VARS = (
    "AISQUARE_TEAM_HUB",
    "AISQUARE_FLEET_AGENT",
    "AISQUARE_ROLE",
    "AISQUARE_PERSONA",
    "AISQUARE_BOARD_CONTEXT",
    TMP_KEY_ENV,
)

TMUX_DIR_ENV = "TMUX_TMPDIR"
"""tmux's socket folder (``$TMUX_TMPDIR/tmux-<uid>/<socket>``, ``core.tmux``): with the home's
``[fleet] tmux_socket``, it is which tmux server an rlx talks to."""

TRACED = "traced"
EXCLUDED = "excluded"


@dataclass(frozen=True)
class Seam:
    """One process-spawn site and the ruling on it."""

    decision: str
    reason: str
    #: True when the seam actively removes the identity rather than merely not
    #: adding one. Only meaningful for ``EXCLUDED``.
    strips_identity: bool = False


#: Every ``subprocess``/``os.exec*`` call site in this package, keyed by
#: ``<path under src>::<enclosing function>``. Line numbers are deliberately
#: not part of the key: they move on every edit, and a guard that fails on
#: reformatting is a guard people learn to silence.
SEAMS: dict[str, Seam] = {
    "aisquare/services/native_telemetry.py::start_receiver": Seam(
        EXCLUDED, "local OTLP receiver; not a model process", strips_identity=True
    ),
    "aisquare/cli/launch.py::_exec": Seam(
        TRACED, "the launch seam — this process BECOMES the agent"
    ),
    "aisquare/cli/team.py::spawn": Seam(
        TRACED, "the spawn seam (--exec) — this process BECOMES the agent"
    ),
    "aisquare/core/harness.py::probe_model": Seam(
        EXCLUDED,
        "runs `claude -p` to test an entitlement; a Run for it is junk data "
        "attributed to whoever was probing",
        strips_identity=True,
    ),
    "aisquare/services/persona_import.py::draft_with_manager": Seam(
        EXCLUDED,
        "`persona import`'s manager engine runs `claude -p` once to draft a persona; like "
        "the entitlement probe it is a question, not a session, and a Run for it is junk "
        "attributed to whoever imported",
        strips_identity=True,
    ),
    "aisquare/services/github_prs.py::_run_gh": Seam(
        EXCLUDED,
        "`gh api` for `aisquare watch` and the captain queue's pull requests (P2-W2, #284). "
        "No model process; run untraced",
        strips_identity=True,
    ),
    "aisquare/services/star.py::_run_star_gh": Seam(
        EXCLUDED,
        "`gh api` on github.com for the GitHub star ask (ST1): whether rlx is starred, and "
        "starring it. No model process; run untraced",
        strips_identity=True,
    ),
    "aisquare/services/github_prs.py::repo_of": Seam(
        EXCLUDED,
        "`git remote get-url origin`, to name a project's GitHub repository (P2-W2). No model "
        "process; stripped, as every git seam is (`git_env()`)",
        strips_identity=True,
    ),
    "aisquare/services/git_clone.py::_start": Seam(
        EXCLUDED,
        "`git clone` for the sidebar's + ▸ Clone from GitHub, the `git config --get "
        "core.sshCommand` it keeps, and on Windows the `taskkill` a cancel ends a clone's tree "
        "with (#95). No model process; stripped, as every git seam is (`git_env()`)",
        strips_identity=True,
    ),
    "aisquare/services/watch.py::_run_source": Seam(
        EXCLUDED,
        "an operator's `[watch.sources.<name>]` command (P2-W2, #284). It may run a model "
        "(a `claude -p` one-shot), so it runs untraced and cannot inherit an identity",
        strips_identity=True,
    ),
    "aisquare/services/hooks.py::_detach": Seam(
        EXCLUDED,
        "a detached `aisquare hook hand-over` of ours (#146; review of #205, finding 1) — the "
        "worker that moves a limited agent is not an agent session, and it outlives the pane "
        "whose hook started it",
        strips_identity=True,
    ),
    "aisquare/services/bedrock_bridge/lifecycle.py::_spawn": Seam(
        EXCLUDED,
        "an Amazon Ergo slot's detached bridge to Bedrock (EG1): it serves every agent on the "
        "slot and outlives each, so it is no session and wears no agent's identity",
        strips_identity=True,
    ),
    "aisquare/services/explainability.py::_start_root_worker": Seam(
        EXCLUDED,
        "a detached `aisquare explainability post-root` of ours (#129 e) — it posts a "
        "launched session's Run root off the launch path; a worker, not an agent session",
        strips_identity=True,
    ),
    "aisquare/cli/accounts.py::_exec": Seam(
        EXCLUDED,
        "`aisquare accounts run` replaces itself with a plain Claude Code session on one "
        "account — not a board role, so it takes no identity and drops an inherited one",
        strips_identity=True,
    ),
    "aisquare/services/claude_accounts.py::run_session": Seam(
        EXCLUDED,
        "the foreground Claude Code session `aisquare accounts add` waits on so the user can "
        "sign in — the same plain session as `accounts run`, and identity-stripped for the "
        "same reason",
        strips_identity=True,
    ),
    "aisquare/services/claude_accounts.py::_run_token_refresh": Seam(
        EXCLUDED,
        "`claude mcp get` of a server no one has, on an account whose token went stale: Claude "
        "Code's startup refreshes the token, with no model request — a chore, not a session, "
        "run in a plain session's environment (`session_env`), identity-stripped",
        strips_identity=True,
    ),
    "aisquare/core/claude_accounts.py::_ask_keychain": Seam(
        EXCLUDED,
        "`/usr/bin/security find-generic-password` on macOS — reads the login Claude Code keeps "
        "in an account's Keychain item, for its usage; a string, no model",
    ),
    "aisquare/core/claude_accounts.py::_run_security": Seam(
        EXCLUDED,
        "`/usr/bin/security` on macOS, for the home's move (#31): an account's Keychain item "
        "read, copied to the name its new place hashes to through `security -i` on stdin, and "
        "the old one deleted; strings, no model",
    ),
    "aisquare/core/agents.py::hook_binary_version": Seam(
        EXCLUDED,
        "`<the aisquare a hook names> --version`, a string — doctor asking another "
        "install of this CLI its version, so hooks pointing at a stale binary stop "
        "grading as healthy (#84). An eager callback that exits before any command "
        "runs; no model process",
    ),
    "aisquare/core/ignore.py::head_sha": Seam(
        EXCLUDED, "`git rev-parse HEAD`, in `git_env()`", strips_identity=True
    ),
    "aisquare/core/code_index.py::_git_files": Seam(
        EXCLUDED,
        "`git ls-files -co --exclude-standard` for the symbol index's file list (#285), in "
        "`git_env()`; no model",
        strips_identity=True,
    ),
    "aisquare/core/sharing.py::_spawn": Seam(
        EXCLUDED,
        "a detached `aisquare metrics ship` of ours — the opt-in usage shipper, started from a "
        "command at most every half hour; a worker, not an agent session, and it outlives the "
        "command that started it",
        strips_identity=True,
    ),
    "aisquare/services/lifecycle.py::_spawn_mover": Seam(
        EXCLUDED,
        "`rlx --json move-home --yes` of ours, DETACHED (since 0.10.2.1): the home's mover, which "
        "pauses every agent, the watcher and the other rlx windows, moves the home and resumes "
        "them, so it outlives the terminal, pane or tmux server of the upgrade that started it; "
        "a worker, not an agent session, its fleet row dropped too",
        strips_identity=True,
    ),
    "aisquare/services/home_migration.py::_lock_held": Seam(
        EXCLUDED,
        "`lsof -w -t -- <index.lock>`: whether a live process holds git's lock in a worktree "
        "the home's move paused an agent in, before it removes a stale one (since 0.10.2.1). Pids, "
        "no model",
        strips_identity=True,
    ),
    "aisquare/services/home_place.py::_refuse_by_trying": Seam(
        EXCLUDED,
        "this Python with a few lines of ours that try whether a disk can hold rlx's home "
        "(0.10.8), in a process of its own, as a disk may stop answering. No model process; run "
        "untraced",
        strips_identity=True,
    ),
    "aisquare/services/service_host.py::_spawn_service": Seam(
        EXCLUDED,
        "`rlx service run` of ours in the background: the headless rlx that keeps Remote, the "
        "usage reads and the held-back nudges going for the home; a worker, not an agent "
        "session, and it outlives the command (or the upgrade) that started it (#32)",
        strips_identity=True,
    ),
    "aisquare/services/service_host.py::_detached": Seam(
        EXCLUDED,
        "the rlx service's own workers, one at a time: the usage sweep, the anonymous usage "
        "shipment (when sharing is on) and the tray (#34); aisquare's work for the home, not an "
        "agent session (#32)",
        strips_identity=True,
    ),
    "aisquare/services/tray.py::_spawn_terminal": Seam(
        EXCLUDED,
        "the tray's Open rlx, and the app entry's (AE1): the person's terminal app running rlx, "
        "on its own, so it outlives the tray; a window for the person, not an agent session (#34)",
        strips_identity=True,
    ),
    "aisquare/services/app_entry.py::_run_tool": Seam(
        EXCLUDED,
        "the app entry's OS tools (AE1): `update-desktop-database`, `kbuildsycoca6`/`5` and "
        "Launch Services' `lsregister`, so the menus and Spotlight list rlx; never a model process",
        strips_identity=True,
    ),
    "aisquare/core/terminal_app.py::_ask": Seam(
        EXCLUDED,
        "`gsettings get` (GNOME's default terminal) or, under WSL, `reg.exe query` (Windows'): "
        "the person's terminal app read from the OS's own settings, for the tray's Open rlx and "
        "App settings (#94); a string, never a terminal or a model",
        strips_identity=True,
    ),
    "aisquare/services/tray.py::_spawn_rlx": Seam(
        EXCLUDED,
        "the tray's Restart rlx and Quit rlx: a detached `rlx service restart` or `stop`, since "
        "either stops the service and the service stops the tray; and its Power saver item, a "
        "detached `rlx power-saver on` or `off` (PS1); aisquare's own command (#34)",
        strips_identity=True,
    ),
    "aisquare/core/netcheck.py::_run_flush": Seam(
        EXCLUDED,
        "Flush DNS (NR1): the OS's own DNS flush (`osascript`'s password prompt over "
        "`dscacheutil` and `killall -HUP mDNSResponder` on macOS, `ipconfig /flushdns` on "
        "Windows), which a person runs from the app or the menu bar; never a model process",
        strips_identity=True,
    ),
    "aisquare/services/service_login.py::_service_manager": Seam(
        EXCLUDED,
        "`launchctl`, `systemctl --user`, `loginctl` and `busctl`: the rlx service's login item "
        "added, read and taken away (#33), and the desktop session its tray reads (SV3); the "
        "OS's own tools, never a model process",
        strips_identity=True,
    ),
    "aisquare/services/active_ping.py::_spawn": Seam(
        EXCLUDED,
        "a detached `aisquare metrics ping` of ours — the anonymous daily active ping, started "
        "once a day by a command or the app opening; a worker, not an agent session, and it "
        "outlives the command that started it",
        strips_identity=True,
    ),
    "aisquare/services/outcomes.py::_commit_lines": Seam(
        EXCLUDED,
        "`git diff-tree --numstat` over a week's commits, for `aisquare outcomes`' lines added "
        "and deleted, run in `git_env()`; no model",
        strips_identity=True,
    ),
    "aisquare/core/repo_profile.py::git_output": Seam(
        EXCLUDED,
        "`git config`/`remote -v`/`ls-files` for a repository's profile (Usage & stats): a "
        "remote's host and file counts, run in `git_env()`; no model",
        strips_identity=True,
    ),
    "aisquare/core/workspace.py::git_common_root": Seam(
        EXCLUDED, "`git rev-parse`, in `git_env()`", strips_identity=True
    ),
    "aisquare/core/workspace.py::repository_has_hooks": Seam(
        EXCLUDED,
        "`git config`/`rev-parse --git-path hooks` for a spawn's line, in `git_env()`; no model",
        strips_identity=True,
    ),
    "aisquare/services/ci_snapshot.py::_git": Seam(
        EXCLUDED,
        "git plumbing for the CI turn snapshot — a child of a traced hook is not the agent",
        strips_identity=True,
    ),
    "aisquare/core/editor.py::edit_text": Seam(
        EXCLUDED, "the operator's $EDITOR — it is theirs, it gets their environment"
    ),
    "aisquare/core/clipboard.py::write": Seam(
        EXCLUDED, "the platform's clipboard tool, handed a copy's text on stdin; no model"
    ),
    "aisquare/core/clipboard.py::_run_picture": Seam(
        EXCLUDED, "the platform's clipboard tool, handed the share card's picture; no model"
    ),
    "aisquare/core/folders.py::_run_show": Seam(
        EXCLUDED, "the platform's file manager, shown a picture the person saved; no model"
    ),
    "aisquare/core/clipboard.py::_ask": Seam(
        EXCLUDED, "`tmux show-environment` and `ps`, asking whether the session is remote"
    ),
    "aisquare/core/process_table.py::work": Seam(
        EXCLUDED,
        "`ps` (which processes are below a fleet pane's) and `lsof -p` (which files they hold "
        "open), on a thread `_run` can leave behind; no model",
    ),
    "aisquare/core/procs.py::_inspect_ps": Seam(
        EXCLUDED,
        "`ps -o ppid=,lstart=,comm=` on macOS and the BSDs: one process's parent, start and "
        "image, for the proof behind a session's own MCP server row (#397). A string, no model",
    ),
    "aisquare/core/instance_scan.py::_ps": Seam(
        EXCLUDED,
        "`ps -U <uid> -o pid=,ppid=,etime=,tty=,command=`: this user's processes, for the "
        "instance gate's look for an asq older than the registry (#21). A listing, no model",
    ),
    "aisquare/core/instance_scan.py::_environment": Seam(
        EXCLUDED,
        "`ps -E -p <pid>` on macOS and the BSDs: one asq's AISQUARE_HOME and HOME, whether it "
        "runs on this home (#21). No model",
    ),
    "aisquare/core/kill_guard.py::_process_groups": Seam(
        EXCLUDED,
        "`ps -A -o pid=,ppid=,pgid=`: which processes are in the group an agent asks to kill, "
        "for rlx's kill guard (PK1), which lets an agent signal only a group of its own. A "
        "listing, no model",
    ),
    "aisquare/core/process_table.py::ps_text": Seam(
        EXCLUDED,
        "`ps -A -o pid=,ppid=,pcpu=,rss=,etime=,state=,comm=`: every process at once, for `fleet "
        "top`, asq's Agent resources page, a stopped agent's tree and auto-stop's look for an "
        "agent's own running work (AS1). A listing, no model",
    ),
    "aisquare/cli/watch.py::action_open_transcript": Seam(
        EXCLUDED, "a pager/viewer on a transcript file"
    ),
    "aisquare/services/power_saver.py::_run_quietly": Seam(
        EXCLUDED,
        "`ionice -c3 -p <pids>` and `-c0`: power saver's idle I/O class for the agents' "
        "processes on Linux, and back (PS1). The OS's own tool, never a model process",
    ),
    "aisquare/cli/ui/terminal.py::wsl_path": Seam(
        EXCLUDED, "`wslpath -u` on a Windows path pasted into a pane under WSL; no model"
    ),
    "aisquare/core/paths.py::restrict_to_owner": Seam(
        EXCLUDED, "`icacls` — locks the credentials file to this account; no model"
    ),
    "aisquare/core/paths.py::_whoami_sid": Seam(
        EXCLUDED,
        "`whoami /user` — reads THIS account's SID for the icacls trustee above. "
        "An identity question about the operating system, not the model API",
    ),
    "aisquare/services/explainability_ops.py::install_sdk": Seam(
        EXCLUDED, "`pip install` — reaches PyPI, never the model API"
    ),
    "aisquare/services/install_route.py::run_installer": Seam(
        EXCLUDED,
        "`uv tool install --force` for `aisquare upgrade` — a package manager reaching an "
        "index, never the model API; not stripped, like `install_sdk`",
    ),
    "aisquare/services/install_route.py::run_captured": Seam(
        EXCLUDED,
        "the upgraded install asked `--version` and `agents refresh-hooks`: our own CLI as "
        "a subprocess, no model process; not stripped, like `core/selfcli.py::run`",
    ),
    "aisquare/services/install_route.py::exec_replace": Seam(
        EXCLUDED,
        "`uv tool uninstall` replacing this process as the last step of `aisquare "
        "uninstall` — a package manager, never the model API; not stripped",
    ),
    "aisquare/core/selfcli.py::exec_self": Seam(
        EXCLUDED,
        "asq handing its terminal to `aisquare upgrade`/`uninstall`, and `upgrade "
        "--reopen` opening asq again: our own CLI replacing this process (a waited "
        "child on Windows). Starts no model process; not stripped, like `run`",
    ),
    "aisquare/services/explainability_ops.py::sdk_doctor": Seam(
        EXCLUDED,
        "the SDK's own `explainability-doctor` console script. Deliberately NOT "
        "stripped: it talks to the GATEWAY, not the model API, and it needs the "
        "EXPLAINABILITY_* environment to answer at all — stripping would make "
        "the diagnostic lie about the machine it is diagnosing",
    ),
    # --- the fleet (docs/plans/fleet-tui.md §3.4) ---------------------------------
    "aisquare/core/tmux.py::_tmux": Seam(
        EXCLUDED,
        "every tmux command, including the one that starts the fleet's private "
        "server. The server outlives every agent and hands its environment to all "
        "of them, so an inherited identity here would become EVERY agent's identity; "
        "each window's agent takes its own through `aisquare launch` instead",
        strips_identity=True,
    ),
    "aisquare/core/tmux_control.py::_spawn_client": Seam(
        EXCLUDED,
        "the fleet UI's one long-lived `tmux -C` control client per server — a tmux "
        "client, not an agent. Stripped like `_tmux`: its `attach-session` starts the "
        "server when none is running, and the server hands its environment to every window",
        strips_identity=True,
    ),
    "aisquare/core/selfcli.py::run": Seam(
        EXCLUDED,
        "our own CLI as a subprocess (`init`, `doctor`, `project onboard` for the "
        "fleet UI, run with cwd=<project>). Starts no model process. NOT stripped: "
        "`explainability doctor --live` needs the EXPLAINABILITY_* environment to diagnose the "
        "machine it is on, the same reason `sdk_doctor` is not",
    ),
    "aisquare/services/store_broker.py::run_broker": Seam(
        EXCLUDED,
        "the store broker a launch of a sandboxed agent starts outside its sandbox (review "
        "r9 of #113): a process of ours, no model process. NOT stripped: what it runs is the "
        "agent's own board calls, which keep the agent's Run as from its tool shell",
    ),
    "aisquare/services/store_broker.py::_run": Seam(
        EXCLUDED,
        "one whitelisted board call (`aisquare <argv>`) the broker runs for its sandboxed "
        "agent; no model process. NOT stripped: it is the agent's own call, filed under its "
        "Run as it would be from the tool shell it came from",
    ),
    "aisquare/statusline.py::_wrapped": Seam(
        EXCLUDED,
        "`asq-statusline --wrap CMD`: the user's own Claude Code status line, run with the "
        "payload Claude Code handed ours, as Claude Code would run it (#287); their command, "
        "in their session's environment; no model process of ours",
    ),
    "aisquare/core/agent_adapters/opencode_sessions.py::_run": Seam(
        EXCLUDED,
        "`opencode session export` and `import`: a launch copies the session it goes on from. "
        "No session of its own and no model, and none of rlx's plugin; it ends before the agent "
        "starts",
    ),
    "aisquare/services/adopt.py::_process_args": Seam(
        EXCLUDED,
        "`ps -A -o pid=,args=` for `fleet adopt` (#290): whether a live claude names the "
        "session it would adopt; pids and arguments, no model",
    ),
    "aisquare/cli/fleet.py::_exec_attach": Seam(
        EXCLUDED,
        "`tmux attach` — a terminal client on the fleet server, not an agent; "
        "the agents inside already have their identities",
    ),
    "aisquare/services/fleet.py::_run_native": Seam(
        EXCLUDED,
        "`codex queue --thread <id> --message <text>` for `fleet tell` to a busy Codex "
        "agent (`AgentAdapter.queue_args`): a client of the agent's local session store, "
        "no model process; stripped, so the caller's run and fleet identity stay its own",
        strips_identity=True,
    ),
    "aisquare/services/fleet.py::_git": Seam(
        EXCLUDED,
        "`git worktree add/remove/list` and `git branch --merged` for the fleet's "
        "per-coder worktrees (docs/plans/fleet-tui.md §3.5). No model process; "
        "stripped, as every git seam is (`git_env()`)",
        strips_identity=True,
    ),
    "aisquare/services/handoff.py::_git": Seam(
        EXCLUDED,
        "`git status --porcelain`, `git log --oneline` and `git branch --show-current` "
        "of the tree a hand-off across agents leaves, for its brief (task #15 of #113). "
        "No model process; stripped, as every git seam is (`git_env()`)",
        strips_identity=True,
    ),
    "aisquare/core/memory.py::_sysctl": Seam(
        EXCLUDED,
        "`sysctl -n kern.bootsessionuuid` (macOS) or `kern.boottime` (macOS, the BSDs), at a "
        "fleet spawn and when uninstall, upgrade and fleet shutdown ask whether an agent may "
        "still run; and `kern.memorystatus_vm_pressure_level` and `hw.memsize` (macOS) for "
        "the fleet's admission (#283); identifiers, a time and numbers, no model",
    ),
    "aisquare/cli/fleet.py::gate": Seam(
        EXCLUDED,
        "`aisquare fleet gate -- CMD`: the agent's own heavy command (a test run, a build), "
        "started once memory allows (#283). It is the agent's shell command, run in the "
        "agent's own environment as if typed; no model process of ours",
    ),
    "aisquare/core/memory.py::_vm_stat": Seam(
        EXCLUDED,
        "`vm_stat` (macOS): the page counts the fleet's admission reads as available memory "
        "(#283); no model",
        strips_identity=True,
    ),
    "aisquare/core/file_events.py::_run": Seam(
        EXCLUDED,
        "`ps -A -o pid=,ppid=,uid=,comm=` and `top -l 1 -pid <pid>` (macOS): the footprint of "
        "macOS's file-event service, fseventsd, for the Doctor, a busy hold's reason, power "
        "saver and the watcher (#92, FS1); numbers and names, no model",
        strips_identity=True,
    ),
    "aisquare/services/file_events.py::_ask_macos": Seam(
        EXCLUDED,
        "`osascript` (macOS): the Doctor's Free it, fseventsd restarted behind macOS's own "
        "administrator dialog (FS1); one fixed line, from a person's click, no model",
        strips_identity=True,
    ),
    "aisquare/services/leftovers.py::_ps": Seam(
        EXCLUDED,
        "`ps -U <uid>`: this user's processes, for the background processes an ended agent "
        "left running, which rlx says and never ends (FS1); a listing, no model",
        strips_identity=True,
    ),
    "aisquare/core/load.py::_notifyutil": Seam(
        EXCLUDED,
        "`notifyutil -g com.apple.system.thermalpressurelevel` (macOS): the thermal pressure "
        'level auto admission reads (`max_agents_per_project = "auto"`); a number, no model',
    ),
    "aisquare/services/ngrok_tunnel.py::popen_tied": Seam(
        EXCLUDED,
        "the R panel's ngrok, run by a small Python parent (`-I`) that ends its process "
        "group once this process is gone. A tunnel to 127.0.0.1, never the model API; not "
        "stripped, like `tmux attach`",
    ),
    "aisquare/services/captain/speaker.py::run_subprocess": Seam(
        EXCLUDED,
        "the captain's speech synthesiser (`powershell.exe` + System.Speech, `say`, "
        "`spd-say`) with the text on stdin or as one argument (T3). No model process; "
        "stripped anyway — a synthesiser has no use for an identity, and powershell "
        "is a shell",
        strips_identity=True,
    ),
    "aisquare/services/command_reports.py::run_command": Seam(
        EXCLUDED,
        "`asq exec`'s command, the caller's own, with its environment and semantics "
        "unchanged; not stripped — it runs under the caller's identity, as if run directly",
    ),
    "aisquare/core/source_revision.py::_git": Seam(
        EXCLUDED,
        "`git rev-parse` / `git ls-files` for a command report's per-file source identity; "
        "no model, stripped, as every git seam is (`git_env()`)",
        strips_identity=True,
    ),
}


def untraced_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """``base`` (default the current environment) without the tracing identity.

    A plain copy minus :data:`IDENTITY_ENV_VARS` — the headers AND the marker
    pair, because a child that keeps the run key files its records under the
    parent's Run however its own model traffic is routed. Never mutates
    ``base``, and never raises — this runs on paths whose whole contract is that
    they degrade quietly, and a child losing four variables it was not entitled
    to is not a failure worth reporting.
    """
    source = os.environ if base is None else base
    # Nor the scope of a command a sandboxed agent's broker runs (``AISQUARE_BROKERED*``,
    # ``services.store_broker``): its children are aisquare's own work
    # outside the sandbox, run in the board's directory, which the scope's tree need not hold
    # (review r12 of #113, finding 5). Nor an agent's tree (:data:`AGENT_TREE_ENV`) or a
    # manager's folder (:data:`MANAGER_DIR_ENV`), which are its own launch's, never a child's:
    # a window of a tmux server started here is a person's.
    return {
        key: value
        for key, value in source.items()
        if key not in IDENTITY_ENV_VARS
        and key not in (AGENT_TREE_ENV, MANAGER_DIR_ENV)
        and not key.startswith("AISQUARE_BROKERED")
    }


GIT_REPOSITORY_VARS: tuple[str, ...] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)
"""What points git at another repository than the one it is asked about: a git hook sets
``GIT_DIR``, and an aisquare it runs judged the hook's repository, not the tree named with
``-C`` (review of #58). None of them reaches a git aisquare runs."""


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment of every git command aisquare runs: ``base`` (default the current
    environment) without the tracing identity (:func:`untraced_env`) nor any variable that
    points git at another repository (:data:`GIT_REPOSITORY_VARS`), with
    ``GIT_OPTIONAL_LOCKS=0`` and ``GIT_TERMINAL_PROMPT=0``.

    No git aisquare runs is a model process, and one started from a traced session's hook is
    not the agent, so none keeps the identity. ``GIT_OPTIONAL_LOCKS=0``: a command that only
    reads takes no optional lock, so a ``git status`` never writes the index back under the
    developer's own git or a fleet agent's ``checkout`` (review of #259, round 20); the
    variable, not ``--no-optional-locks``, which a git before 2.15 refuses (round 27, 4/7).
    ``GIT_TERMINAL_PROMPT=0``: git fails rather than wait on a credential prompt no one sees.
    The one place they are set: the fleet's seam and the CI snapshot's had drifted apart,
    so a fix to one did not reach the other (round 28, 10/10).
    """
    env = untraced_env(base)
    for name in GIT_REPOSITORY_VARS:
        env.pop(name, None)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def agent_identity_env_vars() -> tuple[str, ...]:
    """Every registered agent's process-identity variables: the one it sets in its tools'
    shells alone (``AgentCapabilities.tool_shell_env``, Codex's ``CODEX_THREAD_ID``), the
    others those shells get for that one session or sandbox (``tool_shell_vars``: Codex's
    ``CODEX_SESSION_ID``, ``CODEX_CI``, …), the one it hands each hook its pid in
    (``pid_env``, Claude Code's ``CLAUDE_PID``) and the one it sets in every process it
    starts (``process_env``, Claude Code's ``CLAUDECODE``).

    Each says which agent process a shell is under. A tmux server started from inside an
    agent's tool shell pinned them for every window opened on it, and a ``codex`` started by
    hand in such a window took itself for that thread's nested child
    (``core.agent_sessions.own_process``), and every ``fleet tell`` or spawn sent from such a
    window was an agent's (``core.prompt_origin.origin_sender``: review r36 of #113, finding
    9); ``aisquare launch`` clears them only for the agent it starts."""
    from aisquare.core.agent_adapters import adapters

    named = (
        name
        for adapter in adapters()
        for name in (
            adapter.capabilities.tool_shell_env,
            adapter.capabilities.pid_env,
            adapter.capabilities.process_env,
            *adapter.capabilities.tool_shell_vars,
        )
        if name
    )
    return tuple(dict.fromkeys(named))


def place_env_vars() -> tuple[str, ...]:
    """Beside the home's own two (``RLX_HOME``, ``AISQUARE_HOME``), every variable that decides
    where an rlx lands: which tmux server (:data:`TMUX_DIR_ENV`); which account each agent's
    plain slot is (``core.claude_accounts.account_vars``: Claude Code's config and scratch
    folders, Codex's home), with the copies of them a launch onto a managed slot keeps
    (``plain_vars``); and the folder Claude Code keys its Keychain item on
    (``core.claude_accounts.SECURE_STORAGE_VAR``, which wins over the rest), with rlx's pin
    beside it (``KEYCHAIN_PIN_VAR``).

    An rlx the OS starts is handed none of them: the tray's *Open rlx* (a ``.command`` that
    ``open`` hands the person's terminal app) and the login item (launchd's plist, systemd's
    unit) carry the ones set. Without them a named home's TUI opened on the default home's tmux
    server, and took ``~/.claude`` for its account (RB1 of 0.10.2). Read off the adapters, as
    :func:`agent_identity_env_vars` is, so a new agent's are carried with no edit here."""
    from aisquare.core.agent_adapters import adapters
    from aisquare.core.claude_accounts import KEYCHAIN_PIN_VAR, SECURE_STORAGE_VAR, account_vars

    named = [TMUX_DIR_ENV]
    for adapter in adapters():
        accounts = adapter.accounts
        if accounts is not None:
            named += [*account_vars(accounts), *accounts.plain_vars.values()]
    named += [SECURE_STORAGE_VAR, KEYCHAIN_PIN_VAR]
    return tuple(dict.fromkeys(named))


def tool_shell_homes(env: Mapping[str, str]) -> tuple[str, ...]:
    """The config-dir variable (``AgentAdapter.home_env``) of every agent whose tool shell
    ``env`` is: one holding a variable only its tools' shells are given
    (``AgentCapabilities.tool_shell_env``, ``tool_shell_vars``). That home is the spawner's
    own: a fleet server started from a Codex tool shell pinned its ``CODEX_HOME`` for every
    window, while the one a slot's window runs under travels with that window
    (``claude_accounts.carry_environment``) and the launch sets its agent's (SMOKE8 of
    #113). Claude Code's hooks get its ``CLAUDE_PID``, its shells nothing of their own, so
    its home is never one."""
    from aisquare.core.agent_adapters import adapters

    homes = (
        adapter.home_env
        for adapter in adapters()
        if any(
            env.get(name)
            for name in (adapter.capabilities.tool_shell_env, *adapter.capabilities.tool_shell_vars)
            if name
        )
    )
    return tuple(dict.fromkeys(homes))


def run_agents(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The agents a command run in ``env`` (this process's by default) runs under: its
    launch's (:data:`LAUNCH_AGENT_ENV`, which ``aisquare launch`` exports to the agent and so
    to its tools' shells), then every registered agent whose tool shell ``env`` is (one
    holding its ``AgentCapabilities.tool_shell_env``, which the agent sets in its tools'
    shells alone: Codex's ``CODEX_THREAD_ID``). A ``codex`` started by hand and hooked by
    ``agents connect`` runs its tools with no launch agent, and its board commands read as a
    person's at a shell (review r29 of #113, m2). Empty for a person's, at a shell no agent
    started."""
    from aisquare.core.agent_adapters import adapters

    source = os.environ if env is None else env
    launch = source.get(LAUNCH_AGENT_ENV, "").strip()
    shells = (
        adapter.id
        for adapter in adapters()
        if adapter.capabilities.tool_shell_env and source.get(adapter.capabilities.tool_shell_env)
    )
    return tuple(dict.fromkeys(agent for agent in (launch, *shells) if agent))


def tmux_client_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """What a tmux client runs with: :func:`untraced_env` less :data:`TEAM_ENV_VARS`, every
    agent's process identity (:func:`agent_identity_env_vars`) and, from an agent's tool
    shell, that agent's home (:func:`tool_shell_homes`). From an agent's tool shell, the
    ``TMPDIR`` its launch inherited (:data:`OUTER_TMPDIR_ENV`) in place of the agent's own.

    The client that finds no server starts one, and the server keeps that client's
    environment as its global one, so a server the fleet starts holds no team
    variable: ``AISQUARE_PERSONA`` among them, so a window opened in it by hand is briefed
    as no one's persona (review of #201, F7). Nor the identity of the agent whose tool
    shell started it. The home (``AISQUARE_HOME``) stays: the windows need it.
    """
    env = untraced_env(base)
    dropped = {*TEAM_ENV_VARS, *agent_identity_env_vars(), *tool_shell_homes(env)}
    client = {k: v for k, v in env.items() if k not in dropped}
    # An agent's own TMPDIR goes when the agent ends: the server keeps the one it inherited.
    outer = client.pop(OUTER_TMPDIR_ENV, None)
    if outer is not None:
        client.pop("TMPDIR", None)
        if outer:
            client["TMPDIR"] = outer
    return client


def spawn_close_fds(argv: Sequence[str]) -> bool:
    """The ``close_fds`` that starts ``argv`` without a ``fork`` on macOS: ``False`` there, so
    CPython takes ``posix_spawn``; ``True``, the default, everywhere else.

    A forked child runs the parent's fork handlers before it reaches ``exec``. On macOS,
    once the process has a malloc stack logger (macOS can turn one on by itself, as under
    memory pressure), libmalloc's handler prints ``MallocStackLogging: can't turn off malloc
    stack logging because it was not enabled.`` on fd 2, in the child, before CPython points
    the child's fd 2 at its pipe: ``capture_output`` never holds it, and asq draws on that
    fd, so each fork put a line over the panes. ``posix_spawn`` is one system call on macOS
    and runs no handler. CPython 3.11 to 3.13 (``Popen._execute_child``) take it only for
    an executable named with a directory, ``close_fds=False`` (3.13's ``closefrom`` file
    action is glibc's, not macOS's) and none of ``cwd``, ``preexec_fn``, ``pass_fds``,
    ``start_new_session``, ``process_group``, ``user``, ``group``, ``extra_groups`` or
    ``umask``: a caller passes none of those. A bare name (``ps``) forks as before, with
    ``close_fds`` as before.

    Not closing them hands the child every INHERITABLE descriptor this process holds:
    Python makes none (PEP 446), so only what the process itself was started with. Fine
    for a child that ends with its answer; never for one that may outlive us (a tmux
    command that may start the fleet's server, ``core.tmux``), which keeps ``True``.
    Linux keeps ``True`` too: CPython ``vfork``s there, which runs no fork handler either,
    and Windows does not fork.
    """
    import subprocess  # every caller has it already: no cost, and none here for the rest

    if sys.platform != "darwin" or not getattr(subprocess, "_USE_POSIX_SPAWN", False):
        return True
    return not (argv and os.path.dirname(argv[0]))
