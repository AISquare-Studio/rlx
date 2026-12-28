"""``rlx pending``: what waits for you on this laptop, on one screen.

Every rule is ``services.pending``'s; this prints it. The counts come first, counted from the
list that follows; each group shows its :data:`SHOWN` newest and how many more ``--all``
prints, so a real day fits 23 rows of 80 letters. Each row starts with the number to type
(the line's own number on its board, or ``d1`` for a dialog), then its project.

``show N`` prints one whole, and where to answer it; ``mine N`` says a note waits for you;
``close N [N …]`` says it is done or not for you (``--older``: every older question at once);
``iam NAME`` keeps who you are on this laptop. ``--json`` (here or global) prints the whole
list, every item whole.

A look writes nothing, except a person's first look: in a terminal, not inside an agent's
session, not ``--json``. Only that one stores when the first look was (from it, OLDER counts)
and asks "Who are you on this laptop?", once.
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from typing import Annotated

import typer

from aisquare.cli.common import fail
from aisquare.core.state import get_state
from aisquare.services import pending as pending_service

app = typer.Typer(
    help="What waits for you on this laptop: questions, notes that name you, dialogs.",
    no_args_is_help=False,
    invoke_without_command=True,
)

SHOWN = 5
"""How many items of each group the screen shows; ``--all`` shows every one."""

WIDEST = 80
"""The widest row, in letters: a terminal of 80 by 24 shows the whole screen."""

HEADS: dict[pending_service.Group, str] = {
    "now": "NOW",
    "not_sure": "A NOTE NAMES YOU: DOES IT WAIT FOR YOU?",
    "older": "OLDER: ASKED A DAY BEFORE YOUR FIRST LOOK",
}
"""Each group's head, in the order the screen prints them."""

WAYS_OUT = "rlx pending show N · mine N: it waits for me · close N: done, or not for me"
ASK = "Who are you on this laptop? Your first name (Enter skips)"
NO_NAME = "who are you? rlx pending iam NAME"

AllOpt = Annotated[bool, typer.Option("--all", help="Every item, not the 5 newest of each group.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="The whole list as JSON.")]
Ref = Annotated[
    str, typer.Argument(help="The number of the line (as the list shows it), or its id.")
]


def _interactive() -> bool:
    """Whether this runs in a terminal, both ways."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _in_agent_session() -> bool:
    """Whether an agent runs this command (its pane is a terminal too): rlx's own sign of it,
    the fleet's variable, each agent's mark in the processes it starts (Claude Code's
    ``CLAUDECODE``, Codex's ``CODEX_THREAD_ID``) and rlx's launch marks."""
    from aisquare.core import prompt_origin

    return prompt_origin.origin_sender() != prompt_origin.HUMAN


def _a_person_looks() -> bool:
    """Only a person's look in a terminal may store the first look and ask the name."""
    return _interactive() and not _in_agent_session()


def _width() -> int:
    return max(40, min(WIDEST, shutil.get_terminal_size((WIDEST, 24)).columns))


def _json_wanted(flag: bool) -> bool:
    return flag or get_state().json_output


def _age(created: datetime, now: datetime) -> str:
    seconds = max(0, int((now - created).total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _fit(text: str, width: int) -> str:
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def _row(item: pending_service.WaitingItem, now: datetime, width: int) -> str:
    who = f"a dialog in {item.asker}'s terminal" if item.source.type == "dialog" else item.asker
    team = " · for the team" if item.audience == "team" else ""
    words = " ".join(item.text.split())
    age = _age(item.created, now)
    return _fit(f" {item.number:<6} {item.project_name} · {who}{team} · {age} · {words}", width)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _counts_row(read: pending_service.PendingRead) -> str:
    counts = read.counts()
    return (
        f"{_plural(counts['now'], 'waits', 'wait')} for you now · "
        f"{_plural(counts['not_sure'], 'note names', 'notes name')} you · "
        f"{counts['older']} older · {len(read.items)} in all"
    )


def _older_head(read: pending_service.PendingRead) -> str:
    return f"OLDER: ASKED BEFORE {read.older_before.astimezone():%d %b, %H:%M}".upper()


def screen(read: pending_service.PendingRead, now: datetime, *, every: bool, width: int) -> str:
    """The list as a person reads it: the head, the counts, then each group, at most 23 rows."""
    who = f" · {read.person}" if read.person else f" · {NO_NAME}"
    rows = [_fit(f"What waits for you on this laptop · {now.astimezone():%H:%M}{who}", width)]
    rows.append(_fit(_counts_row(read), width))
    if read.stale:
        rows.append(_fit(f"Could not read the {', '.join(read.stale)} now.", width))
    heads = {**HEADS, "older": _older_head(read)}
    for group in pending_service.GROUPS:
        items = [item for item in read.items if item.group == group]  # in the service's order
        shown = items if every else items[:SHOWN]
        more = len(items) - len(shown)
        head = heads[group]
        if not items:
            head = f"{head.split(':')[0]} · nothing waits"
        else:
            head = f"{head} · {len(items)}"
            if more:
                head = f"{head} · {more} more: rlx pending --all"
        if group == "not_sure":
            rows.append("")  # one blank row, above the notes: 23 rows at most
        rows.append(_fit(head, width))
        rows.extend(_row(item, now, width) for item in shown)
    if read.earlier:
        earlier = _plural(read.earlier, "earlier note names", "earlier notes name")
        rows.append(_fit(f"{earlier} you: rlx pending --earlier", width))
    rows.append(_fit(WAYS_OUT, width))
    return "\n".join(rows)


def _ask_name() -> None:
    """Ask a person once, in a terminal, who they are; Enter keeps "" so it is not asked
    again. Never an agent, whose pane is a terminal too."""
    if pending_service.get_person() is not None or not _a_person_looks():
        return
    name = typer.prompt(ASK, default="", show_default=False)
    pending_service.set_person(name.strip())


@app.callback(invoke_without_command=True)
def pending(
    ctx: typer.Context,
    every: AllOpt = False,
    as_json: JsonOpt = False,
    earlier: Annotated[
        bool, typer.Option("--earlier", help="Also the notes from before OLDER's line.")
    ] = False,
) -> None:
    """What waits for you on this laptop: questions, notes that name you, dialogs."""
    if ctx.invoked_subcommand is not None:
        return
    now = datetime.now().astimezone()
    person = not _json_wanted(as_json) and _a_person_looks()
    if person:
        _ask_name()
    read = pending_service.list_local_waiting(now=now, first_look=person, with_earlier=earlier)
    if _json_wanted(as_json):
        typer.echo(
            json.dumps(
                {
                    "version": 1,
                    "person": read.person,
                    "first_open": read.first_open.isoformat(),
                    "first_look_kept": read.first_look_kept,
                    "older_before": read.older_before.isoformat(),
                    "counts": read.counts(),
                    "earlier": read.earlier,
                    "seq": read.seq,
                    "stale": list(read.stale),
                    "items": [item.as_json() for item in read.items],
                },
                ensure_ascii=False,
            )
        )
        return
    typer.echo(screen(read, now, every=every or earlier, width=_width()))


def _found(ref: str) -> pending_service.WaitingItem:
    try:
        return pending_service.find(ref)
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=ref)


@app.command("show")
def show(ref: Ref) -> None:
    """Print one item whole, and where to answer it."""
    item = _found(ref)
    if get_state().json_output:
        typer.echo(json.dumps(item.as_json(), ensure_ascii=False))
        return
    now = datetime.now().astimezone()
    typer.echo(
        f"{item.number} · {item.project_name} · {item.asker} · {_age(item.created, now)} ago"
    )
    if item.task_id:
        typer.echo(f"task: {item.task_id}")
    typer.echo("")
    typer.echo(item.text)
    typer.echo("")
    if item.source.type == "dialog":
        typer.echo(f"Answer in {item.asker}'s terminal: rlx ui")
        return
    typer.echo(f'To answer: rlx note "…" --to {item.asker}')
    typer.echo(f"Answered there already? rlx pending close {item.number}")
    if item.group == "not_sure":
        typer.echo(f"It waits for you: rlx pending mine {item.number}")


@app.command("close")
def close(
    refs: Annotated[
        list[str] | None,
        typer.Argument(help="The numbers of the lines (as the list shows them), or their ids."),
    ] = None,
    why: Annotated[str, typer.Option("--why", help="Why it no longer waits; kept with it.")] = "",
    older: Annotated[
        bool, typer.Option("--older", help="Every question in OLDER at once; says how many.")
    ] = False,
) -> None:
    """Say that lines no longer wait for you: done, or not for you. Each stays on its board,
    with one more line that says so; nothing is deleted. Every number is checked first: if
    one does not wait, none is closed."""
    if older == bool(refs):
        fail("give the numbers to close, or --older", error="usage")
    if older and _in_agent_session():
        fail("only a person closes every older question at once", error="not_a_person")
    try:
        items = (
            pending_service.close_older(why)
            if older
            else pending_service.close_many(refs or [], why)
        )
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=" ".join(refs or []))
    if older:
        count = _plural(len(items), "older question", "older questions")
        typer.echo(f"✓ {count} no longer wait; nothing is deleted")
        return
    for item in items:
        typer.echo(f"✓ {item.number} no longer waits: {_fit(' '.join(item.text.split()), 60)}")


@app.command("mine")
def mine(ref: Ref) -> None:
    """Say that a note waits for you: it moves to NOW."""
    try:
        item = pending_service.mine(ref)
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=ref)
    typer.echo(f"✓ {item.number} waits for you now: {_fit(' '.join(item.text.split()), 56)}")


@app.command("iam")
def iam(name: Annotated[str, typer.Argument(help="Your first name, as agents write it.")]) -> None:
    """Keep who you are on this laptop: notes that name you wait for you."""
    kept = pending_service.set_person(name.strip())
    typer.echo(f"✓ on this laptop you are {kept}" if kept else "✓ no name is kept")
