"""``rlx star``: the star engine's state, for testers and the owner's sandbox (ST1). Hidden from
help, as ``service install --if-undecided`` is: nobody needs it to use rlx.

``status`` prints what ``star.json`` holds and whether rlx may ask now, and why not, from the
file, the settings and CI alone (with the global ``--json``, one object). ``reset`` clears it;
``--now`` also takes rlx's first look at this home 3 days back and lifts the 2 minutes after the
open, so the next good moment shows the ask. Neither asks ``gh`` anything.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

import typer

from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.services import star as star_service

app = typer.Typer(
    help="The GitHub star ask's state (for testers).",
    no_args_is_help=True,
    add_completion=False,
)


def _star_settings() -> tuple[bool, bool]:
    """``[ui] ask_for_star`` and silence mode as the file says; the defaults when it cannot be
    read (the app would ask from them)."""
    from aisquare.core.config import load_config

    try:
        ui = load_config().ui
    except Exception:
        return True, False
    return ui.ask_for_star, ui.silenced


def _print_star(said: dict[str, Any]) -> None:
    console = stdout_console()
    for key in (
        "starred",
        "checked_at",
        "answer",
        "first_seen",
        "snoozed_until",
        "asks",
        "last_ask_at",
        "opened_page_at",
    ):
        value = said[key]
        console.print(f"{key}: {'-' if value is None else value}", markup=False, highlight=False)
    console.print(f"open_days: {', '.join(said['open_days']) or '-'}", markup=False)
    if said["eligible"]:
        console.print("eligible now: yes (at the app's next good moment)", markup=False)
    else:
        console.print("eligible now: no", markup=False)
        for reason in said["why_not"]:
            console.print(f"  - {reason}", markup=False, highlight=False)
    console.print(f"file: {said['path']}", markup=False, highlight=False)


@app.command("status")
def star_status() -> None:
    """Whether rlx is starred, when it last asked, and whether it may ask now (and why not)."""
    setting_on, silenced = _star_settings()
    said = star_service.status_said(setting_on=setting_on, silenced=silenced)
    if get_state().json_output:
        typer.echo(json.dumps(said))
        return
    _print_star(said)


@app.command("reset")
def star_reset(
    now: Annotated[
        bool,
        typer.Option(
            "--now",
            help="Also take the first use 3 days back and lift the 2 minutes after the open.",
        ),
    ] = False,
) -> None:
    """Clear the star state; with --now, the next good moment shows the ask."""
    star_service.reset_state(now=now)
    setting_on, silenced = _star_settings()
    said = star_service.status_said(setting_on=setting_on, silenced=silenced)
    if get_state().json_output:
        typer.echo(json.dumps({"reset": True, "now": now, **said}))
        return
    stdout_console().print(
        "star state cleared" + (": the next good moment asks" if now else ""), markup=False
    )
    _print_star(said)
