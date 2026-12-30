"""``rlx share``: what the agent of *Your week* ▸ *Make it your own* runs
(``services.share.maker``). Hidden from help, as ``rlx star`` is: a person does all of this in the
app.

``draft`` hands in what it wrote, checked whole, with everything to fix said at once. ``open`` opens
LinkedIn, X or Instagram with a version of it, and refuses unless the person told it to, in a
message of its own typed in the agent's pane, just now.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from aisquare.core.console import stdout_console
from aisquare.core.state import get_state

app = typer.Typer(
    help="Your week's card, for the agent that makes it.",
    no_args_is_help=True,
    add_completion=False,
)


def _refused(why: str) -> typer.Exit:
    if get_state().json_output:
        typer.echo(json.dumps({"ok": False, "error": why}))
    else:
        typer.echo(f"not done: {why}", err=True)
    return typer.Exit(1)


@app.command("draft")
def share_draft(
    file: Annotated[Path, typer.Argument(help="draft.json, in the agent's own folder.")],
) -> None:
    """Hand in the card and its words: checked, then shown in Your week."""
    from aisquare.services.share import maker

    try:
        made = maker.hand_in(file)
    except (maker.MakerError, OSError) as exc:
        raise _refused(str(exc)) from exc
    if get_state().json_output:
        typer.echo(json.dumps({"ok": True, "period": made.key, "check": list(made.check)}))
        return
    for line in maker.summary_of(made):
        stdout_console().print(line, markup=False, highlight=False, soft_wrap=True)


@app.command("open")
def share_open(
    place: Annotated[str, typer.Argument(help="linkedin, x or instagram.")],
    version: Annotated[int, typer.Option("--version", help="Which version of the words.")] = 1,
) -> None:
    """Open a place with the words, only when the person has just asked for it in this pane."""
    from aisquare.services.share import maker

    network = maker.place_named(place)
    if network is None:
        raise _refused("the place is linkedin, x or instagram")
    try:
        done = maker.open_for_person(network, version)
    except (maker.MakerError, OSError) as exc:
        raise _refused(str(exc)) from exc
    copied = done.words_wanted and _copy_words(network, version)
    said = done.said(network)
    if done.words_wanted and not copied:
        said = said.replace("copied too", "which are in Your week").replace(
            "Your words are copied", "Your words are in Your week"
        )
    if get_state().json_output:
        typer.echo(json.dumps({"ok": done.opened, "said": said}))
    else:
        stdout_console().print(said, markup=False, highlight=False, soft_wrap=True)
    if not done.opened:
        raise typer.Exit(1)


def _copy_words(network: str, version: int) -> bool:
    """The words on the clipboard, where the picture is not on it."""
    from aisquare.core import clipboard
    from aisquare.services.share import maker

    place = maker.place_named(network)
    text = maker.words_of(place, version) if place is not None else None
    return text is not None and clipboard.copy_and_wait(text)
