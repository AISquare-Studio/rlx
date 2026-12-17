"""Start the local AISquare Sky app."""

from pathlib import Path
from typing import Annotated

import typer

from aisquare.services.sky import launch_sky


def sky(
    task: Annotated[Path | None, typer.Option("--task", help="Read this JSON task file.")] = None,
) -> None:
    """Open AISquare Sky."""
    try:
        launch_sky(task)
    except OSError as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
