"""``rlx pending``: what waits for you on this laptop, on one screen.

Every rule is ``services.pending``'s; this prints it. The counts come first, counted from the
list that follows; each group shows its :data:`SHOWN` newest and how many more ``--all``
prints, so a real day fits 23 rows of 80 letters. Each row starts with the number to type
(the line's own number on its board, or ``d1`` for a dialog), then its project.

``show N`` prints one whole, and where to answer it; ``mine N`` says a note waits for you;
``close N [N …]`` says it is done or not for you;
``iam NAME`` keeps who you are on this laptop. ``--json`` (here or global) prints the whole
list, every item whole.

A look writes nothing to the store, except a person's first look: in a terminal, not inside
an agent's session, not ``--json``. Only that one stores when the first look was (from it,
OLDER counts) and asks "Who are you on this laptop?", once. Its dialogs are a fleet read like
any other: in a home whose agents have no census yet (one from before the census, or a copy
of the store), the first fleet read takes it, and a look can be that read.
"""

from __future__ import annotations

import json
import shutil
import unicodedata
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated

import typer

from aisquare.cli.common import fail
from aisquare.core import program as prog
from aisquare.core.state import get_state
from aisquare.services import pending as pending_service

app = typer.Typer(
    help="What waits for you on this laptop: your questions and dialogs; --notes for notes.",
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

ASK = "Who are you on this laptop? Your first name (Enter skips)"
NOT_A_NAME = "looks like a command, not a name"
A_NUMBER = "is a number, not a name"
TOO_LONG = f"is longer than a name: up to four words and {pending_service.NAME_LETTERS} letters"


def _pending() -> str:
    """The command as this install spells it (``prog.words``): ``rlx pending``."""
    return prog.words("pending")


def _ways_out(notes: bool) -> str:
    """The last row: what to type next."""
    mine = " · mine N: it waits for me" if notes else ""
    return f"{_pending()} show N{mine} · close N: done, or not for me"


def _notes_hint() -> str:
    """The one row the look shows of the notes: where they are, with no number. On a real
    laptop almost none of them waits for the person, and their count is noise."""
    return f"Notes that name you: {_pending()} --notes (older ones: --earlier)"


def _no_name() -> str:
    return f"your name? {_pending()} iam NAME"


AllOpt = Annotated[bool, typer.Option("--all", help="Every item, not the 5 newest of each group.")]
Ref = Annotated[
    str, typer.Argument(help="The number of the line (as the list shows it), or its id.")
]


def _live_pane_sources() -> pending_service.PendingSources:
    """The dialogs of the live fleet, through the phone's needs scan (its dialogs only). The
    only place that builds them: a person's command reads the panes; the reader by itself,
    the rail and every other caller read none."""

    def scan_the_panes_for_dialogs(now: datetime) -> Sequence[pending_service.Dialog]:
        from aisquare.services import remote_needs

        found = remote_needs.scan_needs_you(
            remote_needs.live_needs_sources(), now=now, dismissed=()
        )
        return [
            pending_service.Dialog(
                id=item.id,
                project=item.project_id,
                project_name=item.project_name,
                agent=item.agent or "an agent",
                text=item.excerpt or item.reason,
                since=item.since,
                kind=item.kind,
            )
            for item in found
            if item.kind in pending_service.DIALOG_KINDS
        ]

    return pending_service.PendingSources(dialogs=scan_the_panes_for_dialogs)


def _interactive() -> bool:
    """Whether this runs in a terminal, both ways (``pending.in_a_terminal``)."""
    return pending_service.in_a_terminal()


def _in_agent_session() -> bool:
    """Whether an agent runs this command (``pending.in_agent_session``)."""
    return pending_service.in_agent_session()


def _a_person_looks() -> bool:
    """Only a person may store the first look, be asked the name, or write: the rule of
    ``pending.a_person_runs_this``, read through the two checks above (which tests replace)."""
    return _interactive() and not _in_agent_session()


def _a_person_writes(command: str) -> None:
    """A write (close, mine, iam) is a person's act: from no terminal, or inside an agent's
    session, it writes nothing and says why. No flag lets it through."""
    if _a_person_looks():
        return
    if _interactive():
        said = "it ran inside an agent's session; the person runs it in a terminal of their own"
    else:
        said = "it ran with no terminal; run it in a terminal"
    fail(
        f"nothing is written: {_pending()} {command} is a person's act, and {said}",
        error="not_a_person",
    )


def _width() -> int:
    return max(40, min(WIDEST, shutil.get_terminal_size((WIDEST, 24)).columns))


def _json_wanted() -> bool:
    """``--json``, anywhere on the line: rlx's global flag (``cli.global_flags``)."""
    return get_state().json_output


def _age(created: datetime, now: datetime) -> str:
    seconds = max(0, int((now - created).total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _shown(text: str) -> str:
    """``text`` as it may be printed back to the person: a control character (a pasted
    terminal escape) is shown as ``\\x1b``, never sent to the terminal."""
    return "".join(
        f"\\x{ord(letter):02x}" if unicodedata.category(letter) == "Cc" else letter
        for letter in text
    )


def _refused(refusal: pending_service.NameRefusal) -> str:
    return {"command": NOT_A_NAME, "number": A_NUMBER, "long": TOO_LONG}[refusal]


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


def _dialogs_read(read: pending_service.PendingRead) -> bool:
    return "dialogs" not in read.stale


def _no_dialog_counted(read: pending_service.PendingRead) -> bool:
    """The dialogs were not read, and the counts hold none: a short command has no earlier
    good read. A long-lived caller keeps the last good dialogs and counts them, and for it
    the words say so instead (a test holds both)."""
    return not _dialogs_read(read) and not any(i.source.type == "dialog" for i in read.items)


def _counts_row(read: pending_service.PendingRead, *, notes: bool) -> str:
    counts = read.counts()
    said = f"{_plural(counts['not_sure'], 'note names', 'notes name')} you · " if notes else ""
    return (
        f"{_plural(counts['now'], 'waits', 'wait')} for you now · {said}"
        f"{counts['older']} older · {len(read.items)} in all"
    )


def _older_head(read: pending_service.PendingRead) -> str:
    return f"OLDER: ASKED BEFORE {read.older_before.astimezone():%d %b, %H:%M}".upper()


def screen(
    read: pending_service.PendingRead,
    now: datetime,
    *,
    every: bool,
    width: int,
    notes: bool = False,
) -> str:
    """The list as a person reads it: the head, the counts, then NOW and OLDER, at most 23 rows;
    with ``notes`` the notes that name the person between them."""
    who = f" · {read.person}" if read.person else f" · {_no_name()}"
    rows = [_fit(f"What waits for you on this laptop · {now.astimezone():%H:%M}{who}", width)]
    rows.append(_fit(_counts_row(read, notes=notes), width))
    if read.stale:
        said = (
            f"Dialogs not read in time, not in these counts: {prog.words('ui')} shows them."
            if _no_dialog_counted(read)
            else f"The dialogs are the last ones read well: {prog.words('ui')} shows them now."
        )
        rows.append(_fit(said, width))
    heads = {**HEADS, "older": _older_head(read)}
    for group in pending_service.GROUPS:
        if group == "not_sure" and not notes:
            continue
        items = [item for item in read.items if item.group == group]  # in the service's order
        shown = items if every else items[:SHOWN]
        more = len(items) - len(shown)
        head = heads[group]
        unread = group == "now" and _no_dialog_counted(read)
        if not items and unread:
            head = "NOW · no question waits; the dialogs were not read"
        elif not items:
            head = f"{head.split(':')[0]} · nothing waits"
        else:
            head = f"{head} · {len(items)}" + (" · the dialogs were not read" if unread else "")
            if more:
                head = f"{head} · {more} more: {_pending()} --all"
        if group != "now":
            rows.append("")  # one blank row above each group after NOW: 23 rows at most
        rows.append(_fit(head, width))
        rows.extend(_row(item, now, width) for item in shown)
    if not notes:
        rows.append(_fit(_notes_hint(), width))
    rows.append(_fit(_ways_out(notes), width))
    return "\n".join(rows)


def _ask_name() -> None:
    """Ask a person once, in a terminal, who they are; Enter keeps "" so it is not asked
    again. Never an agent, whose pane is a terminal too."""
    if pending_service.get_person() is not None or not _a_person_looks():
        return
    for _ in range(3):
        name = " ".join(typer.prompt(ASK, default="", show_default=False).split())
        refusal = pending_service.name_refusal(name)
        if refusal is None:
            pending_service.set_person(name)
            return
        typer.echo(f'"{_fit(_shown(name), 60)}" {_refused(refusal)}. Your first name, or Enter.')
    pending_service.set_person("")  # asked enough: kept as skipped, and not asked again


@app.callback(invoke_without_command=True)
def pending_list(
    ctx: typer.Context,
    every: AllOpt = False,
    notes: Annotated[
        bool, typer.Option("--notes", help="Also the notes of the last day that name you.")
    ] = False,
    earlier: Annotated[
        bool,
        typer.Option(
            "--earlier",
            help="Also the notes that name you from before OLDER's line (not counted otherwise).",
        ),
    ] = False,
) -> None:
    """What waits for you on this laptop: the questions for you and the dialogs; with --notes,
    the notes that name you."""
    if ctx.invoked_subcommand is not None:
        return
    now = datetime.now().astimezone()
    person = not _json_wanted() and _a_person_looks()
    if person:
        _ask_name()
    notes = notes or earlier
    read = pending_service.list_local_waiting(
        sources=_live_pane_sources(),
        now=now,
        first_look=person,
        notes=notes,
        with_earlier=earlier,
    )
    if _json_wanted():
        typer.echo(
            json.dumps(
                {
                    "version": 1,
                    "person": read.person,
                    "first_open": read.first_open.isoformat(),
                    "first_look_kept": read.first_look_kept,
                    "older_before": read.older_before.isoformat(),
                    "counts": read.counts(),
                    "notes_read": notes,
                    "earlier": read.earlier,
                    "seq": read.seq,
                    "stale": list(read.stale),
                    "dialogs_read": _dialogs_read(read),
                    "items": [item.as_json() for item in read.items],
                },
                ensure_ascii=False,
            )
        )
        return
    typer.echo(screen(read, now, every=every or earlier, width=_width(), notes=notes))


def _found(ref: str) -> pending_service.WaitingItem:
    try:
        return pending_service.find_waiting(ref, sources=_live_pane_sources())
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=ref)


@app.command("show")
def show_one(ref: Ref) -> None:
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
        typer.echo(f"Answer in {item.asker}'s terminal: {prog.words('ui')}")
        return
    if item.asker in (pending_service.NO_NAME, pending_service.NO_AGENT):
        typer.echo(f"To answer: in its agent's terminal: {prog.words('ui')}")
    else:
        typer.echo(f'To answer: {prog.words("note")} "…" --to {item.asker}')
    typer.echo(f"Answered there already? {_pending()} close {item.number}")
    if item.group == "not_sure":
        typer.echo(f"It waits for you: {_pending()} mine {item.number}")


@app.command("close")
def close_lines(
    refs: Annotated[
        list[str] | None,
        typer.Argument(help="The numbers of the lines (as the list shows them), or their ids."),
    ] = None,
    why: Annotated[str, typer.Option("--why", help="Why it no longer waits; kept with it.")] = "",
) -> None:
    """Say that lines no longer wait for you: done, or not for you. Each stays on its board,
    with one more line that says so; nothing is deleted. Every number is checked first: if
    one does not wait, none is closed."""
    if not refs:
        fail(f"give the numbers to close: {_pending()} close N [N …]", error="usage")
    _a_person_writes("close")
    try:
        items = pending_service.close_many(refs, why, sources=_live_pane_sources())
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=" ".join(refs))
    for item in items:
        typer.echo(f"✓ {item.number} no longer waits: {_fit(' '.join(item.text.split()), 60)}")


@app.command("mine")
def mine_note(ref: Ref) -> None:
    """Say that a note waits for you: it moves to NOW."""
    _a_person_writes("mine")
    try:
        item = pending_service.take_note(ref, sources=_live_pane_sources())
    except pending_service.NotWaiting as exc:
        fail(str(exc), error="not_waiting", ref=ref)
    typer.echo(f"✓ {item.number} waits for you now: {_fit(' '.join(item.text.split()), 56)}")


@app.command("iam")
def iam_name(
    name: Annotated[str, typer.Argument(help="Your first name, as agents write it.")],
) -> None:
    """Keep who you are on this laptop: notes that name you wait for you."""
    _a_person_writes("iam")
    refusal = pending_service.name_refusal(name)
    if refusal is not None:
        fail(
            f'"{_fit(_shown(" ".join(name.split())), 60)}" {_refused(refusal)}', error="not_a_name"
        )
    kept = pending_service.set_person(name.strip())
    typer.echo(f"✓ on this laptop you are {kept}" if kept else "✓ no name is kept")
