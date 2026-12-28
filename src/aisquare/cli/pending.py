"""``rlx pending``: what waits for you on this laptop, on one screen.

Every rule is ``services.pending``'s; this prints it. The counts come first, counted from the
list that follows; each group shows its :data:`SHOWN` newest and how many more ``--all``
prints, so a real day fits 23 rows of 80 letters. Each row starts with the number to type
(the line's own number on its board, or ``d1`` for a dialog), then its project.

``show N`` prints one whole, and where to answer it; ``mine N`` says a note waits for you;
``close N`` says it does not, or that a question is settled; ``iam NAME`` keeps who you are on
this laptop, which the list asks once, in a terminal. ``--json`` (here or global) prints the
whole list, every item whole.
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

WAYS_OUT = "show N: all of it · mine N: it waits for me · close N: not for me"
ASK = "Who are you on this laptop? Your first name (Enter skips)"
NO_NAME = "who are you? rlx pending iam NAME"

AllOpt = Annotated[bool, typer.Option("--all", help="Every item, not the 5 newest of each group.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="The whole list as JSON.")]
Ref = Annotated[
    str, typer.Argument(help="The number of the line (as the list shows it), or its id.")
]


def _interactive() -> bool:
    """Whether a person types at this terminal: only then is the name asked."""
    return sys.stdin.isatty() and sys.stdout.isatty()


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
    return _fit(
        f" {item.number:<6} {item.project_name} · {who}{team} · {_age(item.created, now)} · {words}",
        width,
    )


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _counts_row(read: pending_service.PendingRead) -> str:
    counts = read.counts()
    return (
        f"{_plural(counts['now'], 'waits', 'wait')} for you now · "
        f"{_plural(counts['not_sure'], 'note names', 'notes name')} you · "
        f"{counts['older']} older · {len(read.items)} in all"
    )


def screen(read: pending_service.PendingRead, now: datetime, *, every: bool, width: int) -> str:
    """The list as a person reads it: the head, the counts, then each group."""
    who = f" · {read.person}" if read.person else f" · {NO_NAME}"
    rows = [_fit(f"What waits for you on this laptop · {now.astimezone():%H:%M}{who}", width)]
    rows.append(_fit(_counts_row(read), width))
    if read.stale:
        rows.append(
            _fit(
                f"Could not read the {', '.join(read.stale)} now: the last good ones are shown.",
                width,
            )
        )
    for group in pending_service.GROUPS:
        items = sorted(
            (item for item in read.items if item.group == group),
            key=lambda item: item.created,
            reverse=True,
        )
        shown = items if every else items[:SHOWN]
        more = len(items) - len(shown)
        head = HEADS[group]
        if not items:
            head = f"{head.split(':')[0]} · nothing waits"
        else:
            head = f"{head} · {len(items)}"
            if more:
                head = f"{head} · {more} more: rlx pending --all"
        if group != "older" and not (group == "now" and read.stale):
            rows.append("")  # one blank above NOW and the notes: 23 rows at most
        rows.append(_fit(head, width))
        rows.extend(_row(item, now, width) for item in shown)
    rows.append(_fit(WAYS_OUT, width))
    return "\n".join(rows)


def _ask_name() -> None:
    """Ask once, in a terminal, who the person is; Enter keeps "" so it is not asked again."""
    if pending_service.get_person() is not None or not _interactive():
        return
    name = typer.prompt(ASK, default="", show_default=False)
    pending_service.set_person(name.strip())


@app.callback(invoke_without_command=True)
def pending(ctx: typer.Context, every: AllOpt = False, as_json: JsonOpt = False) -> None:
    """What waits for you on this laptop: questions, notes that name you, dialogs."""
    if ctx.invoked_subcommand is not None:
        return
    now = datetime.now().astimezone()
    if not _json_wanted(as_json):
        _ask_name()
    read = pending_service.list_local_waiting(now=now)
    if _json_wanted(as_json):
        typer.echo(
            json.dumps(
                {
                    "version": 1,
                    "person": read.person,
                    "first_open": read.first_open.isoformat(),
                    "counts": read.counts(),
                    "seq": read.seq,
                    "stale": list(read.stale),
                    "items": [item.as_json() for item in read.items],
                },
                ensure_ascii=False,
            )
        )
        return
    typer.echo(screen(read, now, every=every, width=_width()))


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
    if item.group == "not_sure":
        typer.echo(f"It waits for you: rlx pending mine {item.number}")
    typer.echo(f"Not for you, or settled: rlx pending close {item.number}")


@app.command("close")
def close(
    ref: Ref,
    why: Annotated[str, typer.Option("--why", help="Why it no longer waits; kept with it.")] = "",
) -> None:
    """Say that a line no longer waits for you. It stays on its board; nothing is deleted."""
    try:
        item = pending_service.close(ref, why)
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=ref)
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
