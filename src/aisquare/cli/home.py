"""``rlx move-home``: move a home from before 0.10.2 to ``~/.rlx``, in the new layout (#31).

The one way to move such a home: no update does it unasked (0.10.8). ``rlx upgrade`` runs it in
the new install, detached (``services.lifecycle._run_the_mover``), only to finish a move that
began. Hidden in the help. The work is ``services.home_migration``; this module parses, asks,
prints and honours ``--json``.

Since 0.10.2.1 a busy home is not refused: what runs on it is paused, the home moved, and all
of it resumed. It is said first, and asked at a terminal (``--yes`` skips the question); off a
terminal, without ``--yes``, a home with anything to pause is refused, in plain words.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from typing import Annotated, Any, NoReturn

import typer

from aisquare.cli.common import fail
from aisquare.core import home_away, paths
from aisquare.core import program as prog
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.state import get_state
from aisquare.services import home_change, home_migration, home_place

PAUSE_QUESTION = "Pause them, move the home, and resume them after?"
"""The one question a terminal is asked before what runs is paused."""


def _echo_home_json(payload: dict[str, Any]) -> None:
    typer.echo(json.dumps(payload, separators=(",", ":")))


def _say_home(line: str) -> None:
    stdout_console().print(line, markup=False, highlight=False)


def _say_progress(line: str) -> None:
    """A line of what the move does, under ``--json --progress``: on stderr, which the run
    that started this detached follows (``services.lifecycle``), the JSON alone on stdout."""
    stderr_console().print(line, markup=False, highlight=False)


def _stdin_is_a_terminal() -> bool:
    """Whether there is somebody to ask (indirection so tests can intercept)."""
    return sys.stdin.isatty()


def unconfirmed(what: home_migration.WhatPauses) -> str:
    """Why a move with something to pause is refused off a terminal without ``--yes``, in plain
    words, naming what it would pause."""
    return (
        f"the home was not moved: rlx pauses what runs on it for the move "
        f"({'; '.join(what.lines())}), and asks first. Run it at a terminal to be asked, or "
        "with --yes"
    )


def migrate_home(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Say what would move, and move nothing.")
    ] = False,
    rollback: Annotated[
        bool,
        typer.Option("--rollback", help="Put the home back as it was before an unfinished move."),
    ] = False,
    drop_cache: Annotated[
        bool,
        typer.Option("--drop-cache", help="Drop the regenerable cache once the home has moved."),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes", "-y", help="Pause what runs without asking; required off a terminal."
        ),
    ] = False,
    to: Annotated[
        str | None,
        typer.Option(
            "--to",
            metavar="FOLDER",
            help="Keep rlx's files in FOLDER, on another disk for one, with ~/.rlx leading "
            "there; ~/.rlx brings them back.",
        ),
    ] = None,
    tidy_first: Annotated[
        bool,
        typer.Option(
            "--tidy",
            help="With --to: free what rlx tidy would, before the copy. rlx tidy --dry-run lists "
            "it.",
        ),
    ] = False,
    reopen: Annotated[
        bool, typer.Option("--reopen", hidden=True, help="Open the app again after it.")
    ] = False,
    progress: Annotated[
        bool,
        typer.Option("--progress", hidden=True, help="Say each step on stderr under --json."),
    ] = False,
) -> None:
    """Move a home from before 0.10.2 (~/.aisquare) to ~/.rlx, pausing what runs on it.

    What runs on the home (fleet agents, the watcher, Remote, other rlx windows, the service)
    is paused, the home moved to ~/.rlx in the new layout, and all of it resumed, each agent
    under its own name with its conversation resumed. Asked first at a terminal. A crash at
    any step is resumed by the next run, or rolled back with --rollback, until the old
    Keychain logins are deleted.
    """
    json_output = get_state().json_output
    if to is not None:
        from aisquare.cli import home_to

        if home_to.has_a_home() and not home_to.target_is_home(to):
            home_to.move_to(
                to,
                yes=yes,
                dry_run=dry_run,
                tidy_first=tidy_first,
                reopen=reopen,
                asks=_stdin_is_a_terminal(),
            )
            return
        if home_to.has_a_home() and not dry_run and _a_move_left_something_paused():
            # The same move given again after a run that stopped behind its switch: what it
            # paused is resumed, as without a folder.
            _move(drop_cache=False, say=_says(json_output, progress))
            return
        _start_in(to, sure=yes)
        return
    away = home_away.why_no_home()
    if away is not None:  # there is nothing here to lay out, finish or put back
        fail(away.said, error=f"home_{away.kind}", detail=away.said)
    if rollback:
        try:
            undone = home_migration.roll_back_move()
        except home_migration.MigrationRefused as exc:
            named = "; ".join(exc.running)
            fail(
                f"the home's move was not rolled back: {exc.reason}"
                + (f": {named}" if named else ""),
                error="home_move_refused",
                detail=named or None,
            )
        except home_migration.MigrationFailed as exc:
            fail(exc.reason, error="home_move_forward_only")
        if json_output:
            _echo_home_json({"rolled_back": undone})
        else:
            _say_home("the home is as it was before the move" if undone else "no move to roll back")
        return
    try:
        found = home_migration.planned_move()
    except home_migration.MigrationRefused as exc:
        fail(f"the home was not moved: {exc.reason}", error="home_move_refused")
    say = _says(json_output, progress)
    if found is None and not dry_run and _a_move_left_something_paused():
        # The move was made by a run that stopped before it resumed what it paused: resumed
        # now, as the person agreed to when that run began.
        _move(drop_cache=drop_cache, say=say)
        return
    if found is None:
        dropped = None
        if drop_cache and not dry_run:
            # The offer after a move says this (the owner's brief, must-handle 5). Only on a
            # quiet home: the cache holds each slot's scratch.
            size = home_migration.cache_size()
            try:
                home_migration.drop_cache()
            except home_migration.MigrationRefused as exc:
                named = "; ".join(exc.running)
                _stopped(
                    f"the cache was not dropped: {exc.reason}" + (f": {named}" if named else ""),
                    error="cache_in_use",
                    running=exc.running,
                    rolled_back=True,
                )
            dropped = home_migration.shown_size(size)
        if json_output:
            _echo_home_json(
                {"moved": False, "home": str(paths.aisquare_home()), "cache_dropped": dropped}
            )
        else:
            _say_home(
                f"the home is laid out as {home_migration.FIRST_RELEASE} lays it out: "
                f"{paths.shown(paths.aisquare_home())}"
            )
            if dropped is not None:
                _say_home(f"the cache was dropped ({dropped}): rlx makes it again as it needs it")
        return
    # A move part-way is read no further than its journal (``_pause_move_resume``).
    what = home_migration.what_pauses() if found.journal is None else home_migration.WhatPauses()
    if dry_run:
        if json_output:
            _echo_home_json(
                {
                    "dry_run": True,
                    "old_home": str(found.old_root),
                    "home": str(found.new_root),
                    "in_place": found.named,
                    "resumes": found.journal is not None,
                    "running": what.lines(),
                    "pauses": what.said(),
                    "blocked": list(what.blocked),
                }
            )
            return
        if found.journal is not None:
            _say_home(f"the home's move is part-way (a run stopped): {found.shown}")
            word = prog.word()
            _say_home(
                f"  `{word} move-home` finishes it; `{word} move-home --rollback` puts it back"
            )
        else:
            _say_home(f"the home would move: {found.shown}")
        _say_pauses(what)
        return
    if what.blocked:
        _stopped(
            f"the home was not moved: {what.blocked[0]}",
            error="home_move_refused",
            running=what.blocked,
            rolled_back=True,
        )
    if what.anything and not yes:
        if json_output or not _stdin_is_a_terminal():
            _stopped(
                unconfirmed(what),
                error="home_move_unconfirmed",
                running=tuple(what.lines()),
                rolled_back=True,
            )
        _say_home(f"rlx moves its home: {found.shown}")
        _say_pauses(what)
        if not typer.confirm(PAUSE_QUESTION, default=False):
            _say_home("nothing changed")
            return
    _move(drop_cache=drop_cache, say=say)


def _says(json_output: bool, progress: bool) -> Callable[[str], None]:
    return (_say_progress if progress else _says_nothing) if json_output else _say_home


def _a_move_left_something_paused() -> bool:
    """Whether a run that moved the home stopped before it resumed what it had paused."""
    return home_migration.pause_left() is not None or home_change.left_by_a_crash() is not None


def _start_in(folder: str, *, sure: bool) -> None:
    """``--to``: a new home in the person's folder, which the installer asks for; or the home
    that is there, led to again."""
    try:
        try:
            started = home_place.start_home_in(folder, sure=sure)
        except home_place.PlaceUnsure as exc:
            asked = f"rlx's files are there, but {exc.changed}."
            if get_state().json_output or not _stdin_is_a_terminal():
                fail(f"{asked} If that is right, add --yes", error="home_place_unsure")
            if not typer.confirm(f"{asked} Use them here?", default=False):
                _say_home("nothing changed")
                return
            started = home_place.start_home_in(folder, sure=True)
    except home_place.PlaceRefused as exc:
        fail(exc.reason, error="home_place_refused")
    except OSError as exc:
        fail(f"rlx could not write in {folder} ({exc.strerror})", error="home_place_refused")
    if get_state().json_output:
        _echo_home_json(
            {
                "home": str(started.home),
                "folder": str(started.folder),
                "other_disk": started.other_disk,
            }
        )
        return
    _say_home(f"rlx keeps its files in {started.folder}. {paths.shown(started.home)} leads there.")
    for line in home_place.who_can_read(
        other_disk=started.other_disk, for_every_user=started.for_every_user
    ):
        _say_home(line)


def _say_pauses(what: home_migration.WhatPauses) -> None:
    """What the move pauses, said before it does, or that nothing runs."""
    lines = what.said()
    if lines:
        _say_home("To move it, rlx pauses everything that runs on it and resumes it after:")
        for line in lines:
            _say_home(f"  {line}")
    else:
        _say_home("Nothing runs on it.")
    if what.blocked:
        _say_home(f"  but it cannot pause this: {what.blocked[0]}")


def _move(*, drop_cache: bool, say: Any) -> None:
    """Pause, move, resume (``home_migration.move_home``), and say what came of it."""
    json_output = get_state().json_output
    try:
        moved = home_migration.move_home(drop_cache=drop_cache, say=say, pause=True)
    except home_migration.MigrationRefused as exc:
        named = "; ".join(exc.running)
        _stopped(
            f"the home was not moved: {exc.reason}" + (f": {named}" if named else ""),
            error="home_move_refused",
            running=exc.running,
            rolled_back=True,
            resumed=exc.resumed,
        )
    except home_migration.MigrationFailed as exc:
        then = (
            "it was rolled back, and the home is as it was"
            if exc.rolled_back
            else "run it again to finish it"
        )
        _stopped(
            f"the home's move stopped: {exc.reason} ({then})",
            error="home_move_failed",
            rolled_back=exc.rolled_back,
            resumed=exc.resumed,
        )
    if moved is None:
        if json_output:
            _echo_home_json({"moved": False, "home": str(paths.aisquare_home())})
        return
    if json_output:
        _echo_home_json(moved.as_json())
        return
    for line in home_migration.said_of_move(moved):
        _say_home(line)


def _stopped(
    message: str,
    *,
    error: str,
    rolled_back: bool,
    running: tuple[str, ...] = (),
    resumed: list[str] | None = None,
) -> NoReturn:
    """The move refused or stopped: said whole under ``--json`` too, its words, what runs,
    what it resumed and whether the home is as it was, which ``rlx upgrade`` reads back from
    the new install (``fail`` puts only the error's name there)."""
    if get_state().json_output:
        _echo_home_json(
            {
                "error": error,
                "message": message,
                "running": list(running),
                "rolled_back": rolled_back,
                "resumed": list(resumed or []),
            }
        )
        raise typer.Exit(1)
    for line in resumed or []:
        _say_home(line)
    fail(message, error=error)


def _says_nothing(_line: str) -> None:
    """``--json`` prints one object and nothing beside it."""
