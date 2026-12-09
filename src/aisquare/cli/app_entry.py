"""``rlx app-entry``: rlx in the installed apps, with its icon, opening rlx in your terminal (AE1).
The work is ``services.app_entry``; this parses, prints and honours ``--json``.

``install`` writes it (or refreshes it, for this install); ``remove`` takes away what rlx wrote,
and no update puts it back until ``install`` runs again; ``status`` says whether it is in place.
``open`` is what the entry itself runs, hidden.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from aisquare.cli.common import fail
from aisquare.core import paths
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state

app = typer.Typer(
    help="rlx in your installed apps, with its icon: choosing it opens rlx in your terminal.",
    no_args_is_help=True,
)


def _say_app_entry(lines: list[str], data: dict[str, object]) -> None:
    if get_state().json_output:
        typer.echo(json.dumps(data))
        return
    for line in lines:
        stdout_console().print(line, markup=False, highlight=False)


@app.command("install")
def app_entry_install(
    if_wanted: Annotated[
        bool,
        typer.Option(
            "--if-wanted",
            help="Only for the default home, and not when you removed it (what the installer "
            "and updates run).",
        ),
    ] = False,
) -> None:
    """Add rlx to your installed apps (or refresh it for this install)."""
    from aisquare.services import app_entry

    if if_wanted:
        said = app_entry.write_if_wanted()
        if said is None:
            # The installer's one line about it, also when init wrote it a moment before.
            found = app_entry.entry_status()
            if found.state == "in place" and found.where is not None:
                said = f"rlx is in your installed apps: {paths.shown(found.where)}"
        _say_app_entry([said] if said else [], {"said": said})
        return
    try:
        report = app_entry.write_entry()
    except app_entry.AppEntryError as exc:
        fail(str(exc), error="app_entry")
    except OSError as exc:  # never a traceback (RR1's MINOR 1)
        fail(f"rlx's app entry was not written: {_os_words(exc)}", error="app_entry")
    where = report.where or report.files[0]
    lines = [f"✓ rlx is in your installed apps: {paths.shown(where)}", *report.notes]
    left = app_entry.not_removed_words(report)
    if left is not None:
        # The entry is in place; an earlier one (a release candidate's ~/Applications/rlx.app)
        # could not be taken away, and stays in the apps beside it: said, and the run fails.
        if not get_state().json_output:
            _say_app_entry(lines, {})
        fail(
            f"an earlier rlx app entry is still in your apps: {left}; delete "
            f"{app_entry.entries_left(report)} yourself once you can change that folder",
            error="app_entry",
            detail=left,
        )
    _say_app_entry(lines, {"files": [str(p) for p in report.files], "notes": list(report.notes)})


@app.command("remove")
def app_entry_remove() -> None:
    """Take rlx out of your installed apps (only the files rlx wrote)."""
    from aisquare.services import app_entry

    try:
        report = app_entry.remove_entry()
    except OSError as exc:  # never a traceback (RR1's MINOR 1)
        fail(f"rlx's app entry was not removed: {_os_words(exc)}", error="app_entry")
    left = app_entry.not_removed_words(report)
    if left is not None:
        # What could not go stays rlx's (a bundle keeps its Info.plist): run again to take it.
        fail(
            f"rlx's app entry was not removed: {left}; once you can change that folder, run "
            f"this again, or delete {app_entry.entries_left(report)} yourself",
            error="app_entry",
            detail=left,
        )
    if report.files:
        lines = ["✓ removed rlx's app entry:", *(f"  {paths.shown(p)}" for p in report.files)]
    else:
        lines = ["rlx has no app entry here"]
    _say_app_entry([*lines, *report.notes], {"removed": [str(p) for p in report.files]})


def _os_words(exc: OSError) -> str:
    """An OSError as a person reads it: the path, and the OS's reason."""
    where = f"{paths.shown(Path(exc.filename))}: " if exc.filename else ""
    return f"{where}{exc.strerror or exc}"


@app.command("status")
def app_entry_status() -> None:
    """Whether rlx is in your installed apps."""
    from aisquare.services import app_entry

    found = app_entry.entry_status()
    where = f": {paths.shown(found.where)}" if found.where is not None else ""
    _say_app_entry(
        [f"app entry: {found.detail}{where}"],
        {
            "state": found.state,
            "where": str(found.where) if found.where else None,
            "detail": found.detail,
        },
    )
    if found.state in ("absent", "stale"):
        raise typer.Exit(3)


@app.command("open", hidden=True)
def app_entry_open() -> None:
    """What the app entry runs: rlx in your terminal app, as the tray's Open rlx opens it."""
    from aisquare.services import app_entry

    try:
        app_entry.open_from_entry()
    except app_entry.AppEntryError as exc:
        # Said where the person clicked (macOS's alert, a desktop notice), then ended well: the
        # entry's own fallback is for an rlx that cannot say why, and would say it twice.
        app_entry.say_on_the_desktop(str(exc))
        typer.echo(str(exc), err=True)
