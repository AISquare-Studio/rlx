"""Start the local AISquare Sky app."""

import signal
from pathlib import Path
from types import FrameType
from typing import Annotated

import typer

from aisquare.services.sky import close_sky, launch_sky

STOP_SIGNALS = [getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name)]


def _exit(number: int, _frame: FrameType | None) -> None:
    raise SystemExit(128 + number)


def sky(
    task: Annotated[Path | None, typer.Option("--task", help="Read this JSON task file.")] = None,
) -> None:
    """Open AISquare Sky."""
    try:
        process = launch_sky(task)
    except OSError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    previous = {number: signal.signal(number, _exit) for number in STOP_SIGNALS}
    try:
        process.wait()
    finally:
        close_sky(process)
        for number, handler in previous.items():
            signal.signal(number, handler)
        from aisquare.services.captain import actions

        actions.lock()
