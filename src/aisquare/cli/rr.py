"""``rlx rr``: the rail. Alone, it opens the rail: what waits for you on this laptop, and the
posts of each project (``cli.ui.rr``). The writer's commands (``rlx rr ask`` and the rest) are
added to this group at the end of this file.

Experimental and hidden from the top-level help. Typing ``rlx rr`` is a yes by itself; inside
rlx, F3 opens the same rail once ``[experimental] rr`` is on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import typer

from aisquare.cli.common import fail
from aisquare.core import program as prog
from aisquare.core.state import get_state

if TYPE_CHECKING:
    from aisquare.cli.ui.rr import Ways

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

    run_rail(os.getcwd(), shell_ways())  # open on the studio of the folder it starts in


def shell_ways() -> Ways:
    """The rail's words at the shell's door: the person started ``rlx rr`` from a shell and is
    at one when they leave it, so the rail names the commands. At F3, inside rlx, it names
    places instead (``cli.ui.rr.Ways``), as the app never points to the command line."""
    from aisquare.cli.ui.rr import Ways
    from aisquare.services.rr_source import Need

    word = prog.word()

    class ShellWays(Ways):
        dialogs = f"dialogs: {word} pending"
        help_close = (
            "A note does not close a question;",
            f"an answer with {word} rr answer does",
            f"(the whole line: {word} pending show N),",
            f"and {word} pending close N does.",
        )

        def answer_row(self, need: Need) -> str:
            if need.to:
                return f'to answer: {word} note "…" --to {need.to}'
            if need.by == "you":
                return "asked by you: the team answers" if need.group == "team" else "asked by you"
            if not need.pane:  # no session wrote it: this prints the line to answer with
                return f"to answer: {word} pending show {need.seq}"
            return "to answer: in the asker's pane, in rlx"

        def close_row(self, need: Need) -> str:
            return f"then: {word} pending close {need.seq}"

        def ends(self, need: Need) -> tuple[str, ...]:
            where = (
                (f'To answer: {word} note "…" --to {need.to}, in the folder of the project',)
                if need.to
                else ()
            )
            close = f"{word} pending close {need.seq}"
            return (
                *where,
                "A note does not close it.",
                f"An answer with {word} rr answer does:",
                f"{word} pending show {need.seq} prints it whole.",
                f"Or close it: {close}",
            )

    return ShellWays()


from aisquare.cli import rr_write  # noqa: E402

rr_write.register(app)
