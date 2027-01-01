"""Root Typer application: global flags, version, and command registration.

Bare ``aisquare`` / ``asq`` at a terminal opens the fleet UI; in a pipe or with
``TERM=dumb`` it prints usage and exits 2 exactly as it always did, so scripts
never meet a full-screen app (docs/plans/fleet-tui.md §3.8). Under ``--json``
the same refusal is one JSON object, because there stdout belongs to a program.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from typing import Annotated, Any

import typer

from aisquare.cli import (
    accounts,
    agents,
    app_entry,
    auth,
    brief,
    captain,
    capture,
    code,
    command_reports,
    connectors,
    context,
    enforce,
    explainability,
    fleet,
    home,
    hook,
    launch,
    persona,
    policy,
    project,
    remote,
    root,
    serve,
    service,
    task,
    team,
    watcher,
)
from aisquare.cli import config as config_cli
from aisquare.cli import instances as instances_cli
from aisquare.cli import metrics as metrics_cli
from aisquare.cli import outcomes as outcomes_cli
from aisquare.cli import power_saver as power_saver_cli
from aisquare.cli import share as share_cli
from aisquare.cli import star as star_cli
from aisquare.cli import tidy as tidy_cli
from aisquare.cli.common import fail
from aisquare.cli.global_flags import DISPATCHED_WORDS, GlobalFlagsGroup
from aisquare.core import feature_use, sharing
from aisquare.core.state import RuntimeState, get_state, set_state
from aisquare.core.version import release_name

app = typer.Typer(
    cls=GlobalFlagsGroup,
    no_args_is_help=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    pretty_exceptions_show_locals=False,
)


def _print_version(value: bool) -> None:
    """Eager callback for ``--version``."""
    if value:
        typer.echo(release_name())
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the version and exit.",
            callback=_print_version,
            is_eager=True,
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Enable verbose output.")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress non-essential output.")
    ] = False,
    json_output: Annotated[
        bool,
        typer.Option(
            "--json",
            help="Emit machine-readable JSON on stdout. Put --json before the "
            "subcommand to also get usage errors (unknown command/option) as JSON.",
        ),
    ] = False,
    profile: Annotated[
        str, typer.Option("--profile", help="Configuration profile to use.", metavar="NAME")
    ] = "default",
    no_color: Annotated[bool, typer.Option("--no-color", help="Disable coloured output.")] = False,
) -> None:
    """rlx is a manager for your AI coding agents. Tell it the goal: it runs Claude Code
    and Codex on accounts with room. Then relax.

    Underneath, a memory keeps your preferences and each project's conventions
    across sessions.
    """
    state = RuntimeState(
        verbose=verbose,
        quiet=quiet,
        json_output=json_output,
        profile=profile,
        no_color=no_color,
    )
    set_state(state)
    ctx.obj = state
    if not _asks_for_help(list(ctx.meta.get(DISPATCHED_WORDS, []))):
        _refuse_a_home_naming_no_user(ctx.invoked_subcommand)
    if ctx.invoked_subcommand in _NOT_DURING_A_MOVE and not _only_asks(ctx):
        _refuse_during_a_move()
    if ctx.invoked_subcommand not in _WITHOUT_ITS_HOME and not _only_asks(ctx):
        _refuse_a_home_that_is_away(ctx)
    if ctx.invoked_subcommand not in _THROUGH_A_MOVE and not _only_asks(ctx):
        _refuse_a_half_moved_home(ctx.invoked_subcommand)
    if ctx.invoked_subcommand is None:
        _no_arguments(ctx)
    else:
        _count_command(ctx)
        _scope_to_its_launch(ctx)


LAUNCH_SCOPED_COMMANDS = frozenset({"note", "task", "team", "brief", "standby"})
"""rlx's commands whose ``--as`` and task references an agent's launch scopes
(``team.scope_to_launch``): the board's, every one an agent's rules may let run unasked
(``claude_provider.BOARD_COMMANDS``) among them. Not ``fleet``, a manager's, whose ``--as``
is its own already and which no agent runs unasked, nor the hooks and the MCP servers, which
act for sessions of their own (the captain's span every board)."""


def _scope_to_its_launch(ctx: typer.Context) -> None:
    """A board command an agent rlx launched runs acts only as itself, on its own board's
    tasks (``team.scope_to_launch``; #113), until the command is done."""
    if ctx.invoked_subcommand not in LAUNCH_SCOPED_COMMANDS:
        return
    from aisquare.services import team as team_service

    ended = team_service.scope_to_launch()
    if ended is not None:
        ctx.call_on_close(ended)


#: The commands that run while the home's move is unfinished: the move itself, and the upgrade,
#: which runs it (#31).
_THROUGH_A_MOVE = frozenset({"move-home", "upgrade"})


#: The commands that run while the home cannot be used: the one that brings it back or starts
#: anew, and the one that takes rlx away.
_WITHOUT_ITS_HOME = frozenset({"move-home", "uninstall"})


#: The commands that take away what a move of the home to another folder runs on, or copies.
_NOT_DURING_A_MOVE = frozenset({"uninstall", "upgrade"})


def _refuse_during_a_move() -> None:
    """Start none of them while the home moves to another folder, its long copy included."""
    from aisquare.core import home_away

    if home_away.moves_now():
        fail(
            "rlx's files are being moved to another folder right now: wait until that is done, "
            "or stop it first",
            error="home_moving",
        )


def _refuse_a_home_that_is_away(ctx: typer.Context) -> None:
    """Start no command while the home's disk is not connected, or something else stands where
    it was (``core.home_away``): one would make a new empty home, or write into the wrong one.
    A hook does nothing and says nothing, so no agent is held up by it. The service waits for
    the home by itself (``service_host.wait_for_the_home``), and the app on a page of its own
    (``cli.ui.home_gone``); everything else says where the home is."""
    from aisquare.core import home_away

    away = home_away.why_no_home()
    words = list(ctx.meta.get(DISPATCHED_WORDS, []))
    if away is not None and words[:1] == ["hook"]:
        raise typer.Exit(0)
    if home_away.needs_mending():
        from aisquare.services import home_change  # lazy: hardly ever

        with contextlib.suppress(OSError, sqlite3.Error):
            home_change.mend()
    if away is None:
        return
    if words[:2] == ["service", "run"]:
        return
    opens_the_app = ctx.invoked_subcommand in (None, "ui") or words[:2] == ["fleet", "ui"]
    if opens_the_app and not get_state().json_output and fleet.interactive_terminal():
        from aisquare.cli.ui.home_gone import wait_on_a_page  # lazy: only the app needs textual

        if wait_on_a_page():
            return
        raise typer.Exit(1)
    fail(away.said, error=f"home_{away.kind}", detail=away.said)


def _only_asks(ctx: typer.Context) -> bool:
    """Whether the command line only asks (a help page, an uninstall's dry run): it changes
    nothing, so it runs on a home part-way through its move too (the reviewer's nits)."""
    words = list(ctx.meta.get(DISPATCHED_WORDS, []))
    if _asks_for_help(words):
        return True
    return ctx.invoked_subcommand == "uninstall" and "--dry-run" in words


def _refuse_a_home_naming_no_user(command: str | None) -> None:
    """Start no command on a home naming a user this machine does not have
    (``RLX_HOME=~nosuchuser/x``, PH1). Kept as written, it is a relative path, and a command
    that writes under it (``config set``'s save, the store) would make it in the working
    directory. ``paths.NoSuchUsersHome`` is said in one line by the dispatch's
    ``expected_home_creation_errors``, under ``--json`` too. Only a help page is read
    through it. A hook does nothing and says nothing, as on a home part-way through its
    move, so no agent is held up by it."""
    from aisquare.core import paths

    named = paths.named_home()
    if named is None or not paths.names_no_home(named):
        return
    if command == "hook":
        raise typer.Exit(0)
    raise paths.NoSuchUsersHome(named)


def _refuse_a_half_moved_home(command: str | None) -> None:
    """Start no command on a home whose move a crash stopped (its journal still open): one
    would make a new empty store in the old layout's place, and the move could then never be
    finished (the reviewer's M3 on #31). A hook does nothing and says nothing, so no agent is
    held up by it; everything else is refused, naming the way out."""
    from aisquare.core import paths
    from aisquare.core import program as prog

    journal = paths.unfinished_home_move()
    if journal is None:
        return
    if command == "hook":
        raise typer.Exit(0)
    from aisquare.services import home_migration

    unreadable = home_migration.journal_refusal(journal)
    if unreadable is not None:
        fail(unreadable, error="home_mid_move")
    word = prog.word()
    fail(
        f"rlx's home is part-way through its move to the new layout (a run of the move "
        f"stopped): `{word} move-home` finishes it, or `{word} move-home --rollback` puts it "
        "back",
        error="home_mid_move",
        hint=f"{word} move-home",
    )


#: Commands that tools run for the user, on every prompt or for the life of a session: what
#: they do is not a choice of the user's, so they are not counted as features used. And
#: ``uninstall``, whose plan must change no file of the home and whose purge removes it. And
#: ``service``, whose ``run`` the OS or ``start`` runs for weeks: counted, it sent the daily
#: active ping on every day it was up, which the ruling on #32 (Q2) keeps out (#1743). And
#: ``move-home``, the home's move, which ``rlx upgrade`` runs and which writes nothing into a
#: home it refuses to move (#31).
_NOT_FEATURES = frozenset({"hook", "serve", "inject", "uninstall", "service", "move-home"})


#: The detached shipper and the detached pinger themselves: not features, and neither may start
#: another.
_SHIPPER = "cli.metrics.ship"
_PINGER = "cli.metrics.ping"


#: The hidden aliases of a group (registered below with the group's own app): counted under the
#: name of the group, so ``ctx list`` and ``context list`` are one feature.
_GROUP_ALIASES = {"ctx": "context", "workspace": "project"}

#: The hidden aliases of a command (``app.command("reset", hidden=True)(fresh)``), by the path
#: they resolve to: counted under the command's own name.
_COMMAND_ALIASES = {
    "cli.project.reset": "cli.project.fresh",
    "cli.standby": "cli.team.standby",
}


def _asks_for_help(words: list[str]) -> bool:
    """Whether the words after the command ask for its help page (``--help`` / ``-h`` before any
    ``--``): the page is read, nothing is run, and the root callback has already run."""
    for word in words:
        if word == "--":
            return False
        if word in ("--help", "-h"):
            return True
    return False


def command_path(ctx: typer.Context) -> str | None:
    """The command being run as ``cli.<group>.<verb>``, built from the NAMES of the commands
    it resolves to and nothing the user typed: a word counts only when it names a subcommand
    of the group before it, and the walk stops at the first one that does not (an argument,
    or an option's value). A hidden alias of a group or a command counts as the group or the
    command (:data:`_GROUP_ALIASES`, :data:`_COMMAND_ALIASES`). ``None`` for a command
    that is not a feature (:data:`_NOT_FEATURES`), or for a request for its help page.
    """
    name = ctx.invoked_subcommand
    if name is None or name in _NOT_FEATURES:
        return None
    if _asks_for_help(list(ctx.meta.get(DISPATCHED_WORDS, []))):
        return None
    names = [_GROUP_ALIASES.get(name, name)]
    # Duck-typed: Typer 0.27's groups are not click's ``Group``.
    command: Any = (
        ctx.command.get_command(ctx, name) if hasattr(ctx.command, "get_command") else None
    )
    rest = list(ctx.meta.get(DISPATCHED_WORDS, []))[1:]  # the first word is `name`
    while hasattr(command, "get_command"):
        words = [word for word in rest if not word.startswith("-")]
        child = command.get_command(ctx, words[0]) if words else None
        if child is None:
            break
        names.append(child.name or words[0])
        rest = rest[rest.index(words[0]) + 1 :]
        command = child
    path = "cli." + ".".join(names)
    return _COMMAND_ALIASES.get(path, path)


def _count_command(ctx: typer.Context) -> None:
    """Count this command in the local feature counters: an append to a spool file, failing
    open (``core.feature_use``). Not one run in the launch of an agent whose usage is not
    shared (:func:`_launch_usage_shared`). Also the day's anonymous active ping
    (:func:`_ping_today`), whoever runs the command: once the command is done, so that the
    command that turns the ping off (``config set sharing.active_ping false``) sends none."""
    try:
        path = command_path(ctx)
        if path is not None and path not in (_SHIPPER, _PINGER):
            if _launch_usage_shared():
                feature_use.record(path)
            sharing.start_background_ship()  # a detached `metrics ship`, once in 6 h if on
            ctx.call_on_close(_ping_today)
    except Exception:  # a counter never costs a command
        return


def _ping_today() -> None:
    """Start the detached ``metrics ping`` if today's anonymous active ping is due: a feature
    command or the app opening is a day rlx is used. Imported here and not at the top, so a
    hook, which never gets here, never loads it (``services.active_ping``)."""
    try:
        from aisquare.services import active_ping

        active_ping.start_background()
    except Exception:  # the ping never costs a command
        return


def _launch_usage_shared() -> bool:
    """Whether a command run here may be counted: one a person runs (no agent's run in its
    environment), or one run under an agent whose usage is shared
    (``services.usage_stats.shared_usage``: Claude Code's), by ``usage_stats.run_agent``. A
    launch exports its agent (``AISQUARE_LAUNCH_AGENT``) to the agent and so to its tools'
    shells, and the broker of a sandboxed agent runs the board calls it is handed in the
    launch's environment: a Codex agent's ``aisquare task done``, run there or through its
    broker, is in no count (owner, 2026-10-27; tester-42 on #42). Nor is one run in the tool
    shell of an agent started by hand, which no launch marks: each agent's own mark of its
    tools' shells says it (``AgentCapabilities.tool_shell_env``: Codex's ``CODEX_THREAD_ID``;
    review r29 of #113, m2).

    Not counted locally either: the counters are one table (``feature_use``), and every build
    that shares the store ships each row of it, 0.9.1's among them, so a count kept there is
    a count shared. A count of its own would need a table of its own, a schema step, for
    names alone; and what an agent runs by its board's protocol is no feature the person
    chose, as a hook or the MCP server is not (:data:`_NOT_FEATURES`)."""
    from aisquare.services.usage_stats import run_agent, shared_usage

    agent = run_agent()
    return agent is None or shared_usage(agent)


def _no_arguments(ctx: typer.Context) -> None:
    """Bare ``asq``: the fleet UI at a terminal; usage everywhere else, as before.

    Exit 2 with the help text is what ``no_args_is_help`` produced for every
    earlier release, so a script that ran ``aisquare`` by mistake sees nothing
    new. ``--json`` never opens a UI either — a machine asked for a
    machine-readable answer and there is none — but it does not get the help
    page: under ``--json`` stdout belongs to a program (empty, or ONE parseable
    object — ``tests/test_json_stdout_is_machine_readable.py``), and echoing
    ~40 lines of rich-formatted human text there hands a ``jq`` pipeline a
    parse error. It is also what ``no_args_is_help`` never did: click sent its
    ``Missing command.`` to stderr and left stdout empty. So the refusal is the
    same usage object ``global_flags._handle_usage_error`` emits for an unknown
    command or option — same key, same exit code, one line.
    """
    if get_state().json_output:
        typer.echo(json.dumps({"error": "usage", "message": "Missing command."}))
        raise typer.Exit(2)
    if not fleet.interactive_terminal():
        typer.echo(ctx.get_help())
        raise typer.Exit(2)
    _ping_today()
    fleet.ui()


root.register(app)

# Roadmap groups (connectors, capture, policy, enforce) are hidden: every
# leaf still reports the not-implemented contract when invoked, but listing them
# in --help alongside working commands made a third of the surface look real.
app.add_typer(auth.app, name="auth")
app.add_typer(agents.app, name="agents")
app.add_typer(accounts.app, name="accounts")
app.add_typer(connectors.app, name="connectors", hidden=True)
app.add_typer(context.app, name="context")
app.add_typer(context.app, name="ctx", hidden=True, help="Alias of 'context'.")
app.add_typer(project.app, name="project")
app.add_typer(project.app, name="workspace", hidden=True, help="Alias of 'project'.")
app.add_typer(capture.app, name="capture", hidden=True)
app.add_typer(config_cli.app, name="config")
app.add_typer(metrics_cli.app, name="metrics", hidden=True)
app.add_typer(policy.app, name="policy", hidden=True)
app.add_typer(enforce.app, name="enforce", hidden=True)
app.add_typer(team.app, name="team")
app.add_typer(task.app, name="task")
app.add_typer(brief.app, name="brief")
app.command("note")(team.note)
# What "go on rlx standby" reads as, typed as it is said: `team standby`, by its short name.
app.command("standby", hidden=True)(team.standby)
app.command("board")(team.board)
app.command("outcomes")(outcomes_cli.outcomes)
launch.register(app)  # needs context_settings to forward agent args
command_reports.register(app)  # `exec` forwards everything after -- to the command
app.command("serve")(serve.serve)
app.add_typer(remote.app, name="remote")
app.add_typer(service.app, name="service")
app.add_typer(app_entry.app, name="app-entry")
app.add_typer(fleet.app, name="fleet")
app.add_typer(watcher.app, name="watch")
app.add_typer(code.app, name="code")
app.add_typer(persona.app, name="persona")
app.add_typer(power_saver_cli.app, name="power-saver")
# Experimental, and off until turned on: not in the top-level --help (owner, 2026-11-17).
# `rlx captain …` runs, and `rlx captain --help` prints, as before.
app.add_typer(captain.app, name="captain", hidden=True)
app.command("ui")(fleet.ui)
app.command("instances")(instances_cli.instances)
app.command("tidy")(tidy_cli.tidy)
app.add_typer(hook.app, name="hook", hidden=True)
# `rlx upgrade` moves a home from before 0.10.2, in the new install, by this (#31). Not a
# `home` group: "the rlx home" in prose would then read as a command (test_program_name).
app.command("move-home", hidden=True)(home.migrate_home)
# The GitHub star ask's state (ST1), for testers and the owner's sandbox: hidden, as `service
# install --if-undecided` is, since nobody needs it to use rlx.
app.add_typer(star_cli.app, name="star", hidden=True)

# What the agent of Your week's *Make it your own* runs (SHR1): hidden, as a person does it all in
# the app.
app.add_typer(share_cli.app, name="share", hidden=True)
# Visible: unlike the roadmap groups above, every leaf here does something on a
# stock machine — `enable` is the one command that turns tracing on, and the
# rest report or wire it. A surface an operator has to be told exists is not an
# operator surface, and the cutover is done by a human reading --help.
app.add_typer(explainability.app, name="explainability")


def main(prog_name: str | None = None) -> None:
    """Console-script entry point for both ``aisquare`` and ``asq``.

    In an agent's sandbox, where the aisquare store is read-only, a command goes to its
    launch's broker outside it and prints what ran there (``services.store_broker``).
    ``prog_name`` is what a usage line calls the program: ``python -m aisquare`` (what the
    broker, the hooks and the fleet run) passes the word hints print (``program.word``),
    where Click would otherwise print ``python -m aisquare`` (SMOKE6).

    First of all, a Windows pipe or file gets stdout and stderr in UTF-8
    (``console.ensure_utf8_output``): a command printing with ``typer.echo``, and what the
    broker hands back, raised on their first ``✓`` in the ANSI code page (#74)."""
    import sys

    from aisquare.core.console import ensure_utf8_output
    from aisquare.services import store_broker

    ensure_utf8_output()
    code = store_broker.forward(sys.argv[1:])
    if code is not None:
        raise SystemExit(code)
    why = store_broker.check_cwd()
    if why is not None:
        store_broker.record_refusal("board", why)
        sys.stderr.write(f"rlx: {why}\n")
        raise SystemExit(2)
    app(prog_name=prog_name)
