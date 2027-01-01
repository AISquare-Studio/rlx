"""``aisquare config`` — read and write configuration."""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from typing import Annotated

import typer

from aisquare.cli.common import (
    emit_config,
    emit_config_overrides,
    emit_config_reset,
    emit_config_value,
    expected_config_write_errors,
    fail,
)
from aisquare.core import experimental
from aisquare.core import program as prog
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.models import ClaudeAccount, RedactionLevel
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import settings as settings_service

app = typer.Typer(help="Read and write rlx configuration.", no_args_is_help=True)


def _outgrown(key: str) -> bool:
    """Whether ``key`` is the switch of an agent that needs none any more
    (``experimental.OUTGROWN``: Kimi Code's), and then the line that says so: a step an older
    guide names reads, writes and fails nothing. An account that an earlier rlx enabled may still
    go by it, and is named then, with the step that ends that."""
    said = experimental.OUTGROWN.get(key)
    if said is None:
        return False
    if picked := settings_service.picked_by(key):
        said += (
            f", but for {_accounts(picked)}, enabled in an earlier rlx: rlx picks {_it(picked)} by "
            f"itself as long as this is on. To keep that without it: {_enable(picked)}"
        )
    _say(key, said)
    return True


def _say(key: str, said: str) -> None:
    if get_state().json_output:
        typer.echo(json.dumps({key: None}))
    typer.echo(f"{key}: {said}", err=get_state().json_output)


def _it(accounts: Sequence[ClaudeAccount]) -> str:
    return "it" if len(accounts) == 1 else "them"


def _accounts(accounts: Sequence[ClaudeAccount]) -> str:
    """``account 4``, ``accounts 4 and 5``."""
    slots = [str(account.slot) for account in accounts]
    return f"account{'s' if len(slots) > 1 else ''} {' and '.join(slots)}"


def _enable(accounts: Sequence[ClaudeAccount]) -> str:
    """The command that enables each, as a shell runs them one after another."""
    return " && ".join(
        prog.words("accounts", "enable", accounts_service.ref_for(account)) for account in accounts
    )


@app.command("list")
def list_(
    overrides: Annotated[
        bool,
        typer.Option(
            "--overrides", help="Only the settings you set; every other is the system default."
        ),
    ] = False,
) -> None:
    """Print the fully-resolved configuration: the system defaults with your settings on top.

    The TOML ends with a comment naming the settings that are yours (set in your config
    file); every other value is the system default's.
    """
    if overrides:
        emit_config_overrides(settings_service.overrides())
        return
    emit_config(settings_service.list_values(), yours=settings_service.overrides())


@app.command("get")
def get(
    key: Annotated[str, typer.Argument(help="Dotted key, e.g. 'redaction.level'.")],
) -> None:
    """Print a single configuration value."""
    if _outgrown(key):
        return
    try:
        value = settings_service.get_value(key)
    except KeyError:
        fail(f"unknown config key: {key}", error="unknown_key", ref=key)
    emit_config_value(key, value)


@app.command("set")
def set_(
    key: Annotated[str, typer.Argument(help="Dotted key, e.g. 'capture.enabled'.")],
    value: Annotated[str, typer.Argument(help="New value; comma-separated items for a list key.")],
) -> None:
    """Set a configuration value and save it."""
    if _outgrown(key):
        return
    try:
        with expected_config_write_errors():
            stored = settings_service.set_value(key, value)
    except KeyError:
        fail(f"unknown config key: {key}", error="unknown_key", ref=key)
    except settings_service.NotTheOwners as exc:  # power saver's, from an agent (PS1)
        fail(str(exc), error="owner_only", ref=key, detail=str(exc))
    except ValueError as exc:
        fail(str(exc), error="invalid_value", ref=key)
    emit_config_value(key, stored)
    note = settings_service.what_it_changes(key, stored)
    if note and not get_state().json_output:
        stdout_console().print(note, style="dim")
    moved = settings_service.clamped_on_set(key, value, stored)
    if moved:  # said under --json too, on stderr: stdout's one object holds the stored value
        typer.echo(f"note: {moved}", err=True)


@app.command("unset")
def config_unset(
    key: Annotated[str, typer.Argument(help="Dotted key, e.g. 'ui.icons'.")],
) -> None:
    """Take a setting out of your config file, so it follows the system default again."""
    if (said := experimental.OUTGROWN.get(key)) is not None:
        picked = settings_service.picked_by(key)
        with expected_config_write_errors():
            settings_service.drop_outgrown(key)
        if picked:
            said = (
                f"taken out of your config. rlx no longer picks {_accounts(picked)} by itself: "
                f"{'it was' if len(picked) == 1 else 'they were'} enabled in an earlier rlx, under "
                f"this setting. To have {_it(picked)} picked again: {_enable(picked)}"
            )
        _say(key, said)
        return
    try:
        with expected_config_write_errors():
            stored = settings_service.unset_value(key)
    except KeyError:
        fail(f"unknown config key: {key}", error="unknown_key", ref=key)
    except settings_service.NotTheOwners as exc:  # power saver's, from an agent (PS1)
        fail(str(exc), error="owner_only", ref=key, detail=str(exc))
    except ValueError as exc:
        fail(str(exc), error="written_whole", ref=key)
    emit_config_value(key, stored)
    # Said only when it is so: a key the file still says another way (one of a pair the
    # model ties) would read back unchanged under a line saying it follows the default.
    if not get_state().json_output and settings_service.reads_the_default(key):
        stdout_console().print(f"{key} is the system default's now, and follows it", style="dim")
    if key == settings_service.KILL_GUARD and not get_state().json_output:  # as `config set` says
        stdout_console().print(settings_service.what_it_changes(key, stored), style="dim")


@app.command("redaction")
def redaction(
    level: Annotated[RedactionLevel, typer.Argument(help="Redaction level.")],
) -> None:
    """Set how aggressively captured data is scrubbed."""
    with expected_config_write_errors():
        stored = settings_service.set_redaction(level)
    emit_config_value("redaction.level", stored)
    note = settings_service.what_it_changes("redaction.level", stored)
    if note and not get_state().json_output:
        stdout_console().print(note, style="dim")


def _stdin_is_a_terminal() -> bool:
    """Whether there is somebody to ask: behind a name, as ``fleet down``'s is, because
    ``CliRunner`` replaces ``sys.stdin`` and a test could not reach the question."""
    return sys.stdin.isatty()


@app.command("reset")
def config_reset(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Reset without asking; required off a terminal.")
    ] = False,
) -> None:
    """Put every setting back to its system default.

    Your config file moves aside to config.toml.bak-<stamp> beside it, so moving it
    back undoes the reset. Asks first at a terminal; off a terminal it is a dry run
    unless --yes, and under --json without --yes it changes nothing.
    """
    config = settings_service.config_path()
    if not settings_service.anything_to_reset():
        emit_config_reset(config, None)  # nothing to ask about, and nothing to back up
        return
    if not yes:
        if get_state().json_output:
            emit_config_reset(config, None)
            return
        if not _stdin_is_a_terminal():
            stdout_console().print(
                f"dry run: nothing reset — re-run with --yes to move {config} aside "
                "and put every setting back to its system default"
            )
            return
        question = f"Move {config} aside and put every setting back to its system default?"
        if not typer.confirm(question, default=False):
            stdout_console().print("nothing reset")
            return
    kept = settings_service.kept_by_a_reset()
    with expected_config_write_errors():
        backup = settings_service.reset_settings()
    emit_config_reset(config, backup, kept=kept if backup is not None else ())
