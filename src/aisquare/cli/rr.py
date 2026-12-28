"""``rlx rr``: the rail. Alone, it opens the rail: what waits for you on this laptop, and the
posts of each project (``cli.ui.rr``). The writer's commands (``rlx rr ask`` and the rest) are
added to this group at the end of this file.

Experimental and hidden from the top-level help. Typing ``rlx rr`` is a yes by itself; inside
rlx, F3 opens the same rail once ``[experimental] rr`` is on.
"""

from __future__ import annotations

import typer

from aisquare.cli.common import fail
from aisquare.core import program as prog
from aisquare.core.state import get_state

app = typer.Typer(
    help="The rail: what waits for you on this laptop, and the posts of each project.",
    no_args_is_help=False,
    invoke_without_command=True,
)


@app.callback(invoke_without_command=True)
def rr(ctx: typer.Context) -> None:
    """Open the rail: what waits for you on this laptop, and the posts of each project, on the
    project of this folder. It reads the boards and writes nothing; q quits."""
    if ctx.invoked_subcommand is not None:
        return
    from aisquare.cli.fleet import interactive_terminal, not_interactive_reason

    if get_state().json_output:
        fail(
            f"the rail has no --json form — for what waits for you use `{prog.word()} board`",
            error="not_a_tty",
            detail="--json was given; a full-screen screen has no machine-readable output",
        )
    if not interactive_terminal():
        reason = not_interactive_reason() or "not an interactive terminal"
        fail(
            f"the rail needs an interactive terminal ({reason}) — run `{prog.word()} rr` in a "
            "terminal",
            error="not_a_tty",
            detail=reason,
        )
    import os

    from aisquare.cli.ui.rr import run_rail  # lazy: textual is heavy and only the screen needs it

    run_rail(os.getcwd())  # open on the studio of the folder it starts in


from aisquare.cli import rr_write  # noqa: E402

rr_write.register(app)
