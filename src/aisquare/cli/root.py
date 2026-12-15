"""Top-level commands: setup, memory shortcuts, diagnostics and account."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from aisquare.cli import auth as auth_cli
from aisquare.cli import envelope
from aisquare.cli import install as install_cli
from aisquare.cli.common import (
    emit_block,
    emit_doctor,
    emit_entry,
    emit_injection_record,
    emit_prompts,
    emit_setup,
    emit_status,
    expected_config_write_errors,
    fail,
    resolve_pool,
)
from aisquare.core import program as prog
from aisquare.core.agent_adapters import agents_named
from aisquare.models import CheckStatus
from aisquare.services import context as context_service
from aisquare.services import diagnostics as diagnostics_service
from aisquare.services import explainability as explainability_service
from aisquare.services import lifecycle as lifecycle_service
from aisquare.services import project as project_service
from aisquare.services import sync as sync_service


def init(
    path: Annotated[
        Path | None,
        typer.Argument(help="Directory to initialise (defaults to the current directory)."),
    ] = None,
    api_key: Annotated[
        str | None, typer.Option("--api-key", help="API key to store during setup.")
    ] = None,
    local: Annotated[
        bool, typer.Option("--local", help="Local-only mode (no cloud account).")
    ] = False,
    agent: Annotated[
        list[str] | None,
        typer.Option("--agent", help=f"Agent to connect ({agents_named()}); repeat for several."),
    ] = None,
    no_onboard: Annotated[
        bool, typer.Option("--no-onboard", help="Skip project onboarding after setup.")
    ] = False,
    no_project: Annotated[
        bool,
        typer.Option(
            "--no-project",
            help="Register no project (and onboard none): set up the machine only. Without "
            "it and without a directory, the current directory is registered.",
        ),
    ] = False,
    first_run_if_new: Annotated[
        bool,
        typer.Option(
            "--first-run-if-new",
            help="When this home holds no project and no agent yet, rlx's first start asks "
            "for the first repo to work on, even with a project registered here. The "
            "installer passes it; a home holding anything is left as it is.",
        ),
    ] = False,
    reinit: Annotated[
        bool,
        typer.Option(
            "--reinit",
            help="Re-run setup, resetting config.toml to defaults. Discards role "
            "bindings made with team bind; keeps whether the rlx service starts at login.",
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Answer yes to every prompt.")] = False,
    explainability: Annotated[
        bool | None,
        typer.Option(
            "--explainability/--no-explainability",
            help="Ship rlx's insights (prompts, board events) to the "
            "explainability gateway. Off unless you ask for it.",
        ),
    ] = None,
    no_service: Annotated[
        bool,
        typer.Option(
            "--no-service",
            help="Do not set the rlx service to start at login, and keep that: later inits and "
            "installer runs leave it off (a choice already made stays as it is). The first init "
            "of the default home sets it, unless CI is set; `rlx service install` turns it on.",
        ),
    ] = False,
) -> None:
    """Set up rlx on this machine and connect your agents."""
    from aisquare.services import service_login

    if no_project and path is not None:
        fail(
            f"--no-project registers nothing, so it takes no directory ({path})",
            error="no_project_with_a_directory",
            ref=str(path),
            exit_code=2,
        )
    # What --reinit --yes replaces with the defaults: a file it could not read held a choice
    # about the login item nobody can tell now, so that item is left as it is (#33, round 2).
    unreadable_before = service_login.config_unreadable() if reinit else None
    try:
        with expected_config_write_errors():
            report = lifecycle_service.initialize(
                path,
                api_key=api_key,
                local=local,
                agents=agent or [],
                onboard=not no_onboard,
                reinit=reinit,
                assume_yes=yes,
                explainability=_explainability_decision(explainability),
                register=not no_project,
                first_run_if_new=first_run_if_new,
            )
    except project_service.NotAFolder as exc:
        fail(str(exc), error="not_a_directory", ref=str(path or Path.cwd()))
    except lifecycle_service.UnreadableConfigResetRefused as refused:
        fail(
            f"--reinit would replace config.toml, which cannot be read ({refused.summary}), "
            "so whether it holds this machine's explainability configuration cannot be "
            "checked. Fix the file, or re-run with --yes to replace it with the defaults.",
            error="reinit_would_discard_unreadable_config",
            hint=f"{prog.word()} init --reinit --yes",
        )
    except lifecycle_service.ExplainabilityResetRefused as refused:
        fail(
            f"--reinit would discard this machine's explainability configuration "
            f"({refused.summary}) and nothing afterwards would report it missing. "
            f"Re-run with --yes if that is what you mean.",
            error="reinit_would_discard_explainability",
            hint=f"{prog.word()} init --reinit --yes",
        )
    # On by default (S2, #33): the first init of the default home adds the login item, not
    # under CI; a choice on record, a removal in the OS's own settings with it, is left as it
    # is, the item only refreshed. --no-service records the no, for every later init.
    with expected_config_write_errors():
        if unreadable_before is not None:
            # Carried from its text when it held one (lifecycle.initialize); else recorded as
            # the OS has it, so no later init adds an item the person had turned off.
            report.notes.append(
                f"the {service_login.SERVICE}'s login item was left as it is: {unreadable_before}"
                " before --reinit replaced it"
                + ("; --no-service changed nothing there" if no_service else "")
                + "; "
                + service_login.record_from_the_item()
            )
        elif no_service:
            report.notes.append(service_login.decline_by_default())
        else:
            report.notes.append(service_login.register_by_default())
    # rlx in the installed apps (AE1): the default home's entry, unless the person removed it;
    # a named home's only when asked (`app-entry install` there).
    from aisquare.services import app_entry

    try:
        said = app_entry.write_if_wanted()
    except Exception as exc:  # the entry never fails init, the installer or onboarding
        said = f"rlx's app entry was not written: {exc}"
    if said:
        report.notes.append(said)
    emit_setup(report)


def _explainability_decision(flag: bool | None) -> bool | None:
    """What the user said about shipping insights — asking only where we may.

    Ordinary ``init`` is non-interactive and idempotent, and scripts and CI
    depend on that, so the question is asked ONLY at a terminal, and only when
    the step could actually be accepted. Anywhere else the answer is "not
    asked", which changes nothing.

    ``--yes`` deliberately does NOT imply consent here. It exists to unblock
    prompts, and "ship my prompts to a server" is not a prompt anyone should
    answer by reflex — #50's boundary is that nothing ships before the user has
    configured it.
    """
    if flag is not None:
        return flag
    if not sys.stdin.isatty():
        return None
    try:
        if not explainability_service.shipping_offer().available:
            return None
    except Exception:  # an optional step may not break setup
        return None
    level = explainability_service.redaction_now()
    question = f"Ship {explainability_service.what_ships(level)} to the explainability gateway?"
    # Said before the question, with redaction off: what the answer sends (SH2).
    said = explainability_service.redaction_off_said(level)
    return typer.confirm(f"{said} {question}" if said else question, default=False)


def status() -> None:
    """Show installation health, the active project and connected agents."""
    emit_status(diagnostics_service.status())


@envelope.versioned_command()
def doctor(
    live: Annotated[
        bool,
        typer.Option(
            "--live",
            help="Also run the checks that leave this machine (the TLS handshake, each "
            "account's usage, each workspace's balance, a key owed a revocation).",
        ),
    ] = False,
    fix: Annotated[
        bool,
        typer.Option("--fix", help="Repair what can be repaired, then re-check."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option("--yes", "-y", help="Accepted and ignored: --fix asks nothing."),
    ] = False,
    only: Annotated[
        diagnostics_service.DoctorOnly | None,
        typer.Option(
            "--only",
            help="Run these checks alone, reading no account and running no agent: the rows "
            "of the fleet's hosts that run. Not with --live or --fix.",
        ),
    ] = None,
) -> None:
    """Run diagnostics and suggest fixes for common problems."""
    if only is not None and (live or fix):
        raise typer.BadParameter(
            f"{'--live' if live else '--fix'} is the whole doctor's: --only runs its checks alone",
            param_hint="--only",
        )
    # --fix creates the aisquare home when it is missing (looking never does), then checks
    # again. It asks nothing, so --yes changes nothing; it stays because the fleet UI's
    # one-click fix (services.onboarding.KNOWN_FIXES), scripts and the runbooks pass it.
    del yes
    # Under --schema-version 1 the fixes are data.fixes, so stdout is the one envelope (#7);
    # bare --json keeps its `fix:` lines before the rows, as every reader of it has them.
    fixes: list[str] = []
    if fix:
        for action in diagnostics_service.apply_fixes():
            if envelope.on():
                fixes.append(action)
            else:
                typer.echo(f"fix: {action}")
    checks = (
        diagnostics_service.doctor(live=live)
        if only is None
        else diagnostics_service.doctor_only(only)
    )
    emit_doctor(checks, fixes=fixes)
    # Under --schema-version 1 the exit follows ok (#7): the diagnosis ran, and its failing
    # checks are data. Bare --json and the human form keep exit 1 for one, as always.
    if not envelope.on() and any(check.status is CheckStatus.fail for check in checks):
        raise typer.Exit(1)


def inject() -> None:
    """Inject relevant context into the current agent session."""
    emit_block(context_service.inject())


def remember(
    text: Annotated[str, typer.Argument(help="The fact, preference or convention to remember.")],
    user: Annotated[bool, typer.Option("--user", help="Store in the user (global) pool.")] = False,
    project: Annotated[
        bool, typer.Option("--project", help="Store in the current project pool.")
    ] = False,
    tag: Annotated[
        list[str] | None,
        typer.Option("--tag", help="Tag for the entry; repeat for several."),
    ] = None,
) -> None:
    """Remember something across sessions (shorthand for `context add`)."""
    from aisquare.services.store_broker import OutOfScope, brokered_call, record_refusal

    try:
        entry = context_service.remember(text, pool=resolve_pool(user, project), tags=tag or [])
    except OutOfScope as exc:
        if brokered_call():
            record_refusal(exc.kind, str(exc))
        fail(str(exc), error="out_of_scope")
    emit_entry(entry, verb="remembered")


def sync() -> None:
    """Synchronise local context with the aisquare cloud."""
    sync_service.sync()


def why() -> None:
    """Explain what context was injected last, and why."""
    emit_injection_record(diagnostics_service.last_injection())


def log() -> None:
    """Show recently captured user prompts for the active project."""
    emit_prompts(diagnostics_service.show_log())


def open_() -> None:
    """Open the aisquare home directory (or web dashboard)."""
    diagnostics_service.open_home()


def register(app: typer.Typer) -> None:
    """Attach the top-level commands to ``app`` in display order.

    Roadmap commands are registered ``hidden=True``: they still run (and still
    report the not-implemented contract) but stay out of ``--help``, so the
    listed surface is only what actually works. Un-hide one as it graduates.
    """
    app.command("init")(init)
    app.command("status")(status)
    app.command("doctor")(doctor)
    app.command("inject")(inject)
    app.command("remember")(remember)
    app.command("sync", hidden=True)(sync)
    app.command("why")(why)
    app.command("log")(log)
    app.command("open", hidden=True)(open_)
    # Sign-in lives in cli/auth.py; the same functions back `aisquare auth`.
    app.command("login")(auth_cli.login)
    app.command("logout")(auth_cli.logout)
    app.command("whoami")(auth_cli.whoami)
    app.command("upgrade")(install_cli.upgrade)
    app.command("uninstall")(install_cli.uninstall)
