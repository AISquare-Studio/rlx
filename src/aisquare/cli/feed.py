"""``rlx feed``: the feeds and their items, for a person and for any agent.

The work is ``services.feeds``; this module turns flags into its filter and prints. ``--json``
prints what the functions return, so an agent reads what a page reads.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated

import typer
from pydantic import ValidationError

from aisquare.cli.common import fail
from aisquare.core import experimental
from aisquare.core import program as prog
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.services import feeds as feeds_service

app = typer.Typer(
    help="Every source of news as one list (experimental). What waits for you: "
    "`items --owner me --state open --project all`.",
    no_args_is_help=True,
)


def _require_on() -> None:
    if not experimental.feeds_enabled():
        fail(experimental.feeds_off(), error="feeds_off", exit_code=2)


def _age(since: datetime, now: datetime) -> str:
    seconds = max(0, int((now - since).total_seconds()))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def _feed_line(feed: feeds_service.Feed, now: datetime) -> str:
    """One feed in one line: its state and why, when it was read, and what it covers."""
    state = feed.state + (f" ({feed.why})" if feed.why else "")
    read = f", read {_age(feed.as_of, now)} ago" if feed.as_of is not None else ""
    return f"{feed.id}: {state}{read}. {feed.said}"


def _opens(item: feeds_service.Item) -> str:
    """What a person types to open ``item``: a link into rlx as its command, a URL as it is."""
    own = item.link.rpartition("/")[2]
    if item.link.startswith("rlx:event/"):
        return f"{prog.word()} team show {own}"
    if item.link.startswith("rlx:agent/"):
        return f"{prog.word()} fleet peek {item.from_} --project {item.project}"
    return item.link


@app.command("ls")
def ls() -> None:
    """List the feeds, each with its state, when it was read and what it covers."""
    _require_on()
    found = feeds_service.feeds()
    if get_state().json_output:
        typer.echo(json.dumps({"feeds": [feed.as_json() for feed in found]}))
        return
    now = datetime.now(UTC)
    for feed in found:
        stdout_console().print(_feed_line(feed, now), markup=False, highlight=False, soft_wrap=True)


@app.command("items")
def items(
    feed: Annotated[
        list[str] | None, typer.Option("--feed", "-f", help="Only this feed. Repeatable.")
    ] = None,
    project: Annotated[
        list[str] | None,
        typer.Option(
            "--project",
            "-P",
            help="Only this project (id, name or codename), 'this', or 'all'. Repeatable. "
            "Left out: this board's asks, and every project's dialogs.",
        ),
    ] = None,
    kind: Annotated[
        list[str] | None,
        typer.Option(
            "--kind",
            "-k",
            help="ask, decision, blocker, dialog, review, result, change or note. Repeatable.",
        ),
    ] = None,
    owner: Annotated[
        str,
        typer.Option(
            "--owner",
            help="Whom it waits for: me, nobody (no owner yet), @handle, a label or a role. "
            "Left out: everybody's.",
        ),
    ] = "",
    state: Annotated[
        str,
        typer.Option(
            "--state",
            help="open (with replied), unreplied (open with no reply), replied, deferred or "
            "closed. Left out: every state.",
        ),
    ] = "",
    older_than: Annotated[
        str | None, typer.Option("--older-than", help="Only what is older: 30m, 2h, 3d.")
    ] = None,
    maybe: Annotated[
        bool | None,
        typer.Option("--maybe/--no-maybe", help="Only the guesses, or none of them."),
    ] = None,
    since: Annotated[
        str,
        typer.Option("--since", help="The cursor of your last read: 'unchanged' when it stands."),
    ] = "",
) -> None:
    """Show the items of your feeds, the oldest first, and which feeds could not be read."""
    _require_on()
    try:
        wanted = feeds_service.Filter.model_validate(
            {
                "feeds": feed or (),
                "projects": project or (),
                "kinds": kind or (),
                "owner": owner,
                "state": state,
                "older_than": older_than,
                "maybe": maybe,
            }
        )
    except ValidationError as exc:
        wrong = exc.errors(include_url=False)[0]
        flag = str(wrong["loc"][0]).rstrip("s") if wrong["loc"][0] != "older_than" else "older-than"
        fail(f"--{flag}: {wrong['msg']}", error="usage", exit_code=2)
    reading = feeds_service.items(wanted, since)
    if get_state().json_output:
        typer.echo(json.dumps(reading.as_json()))
        return
    now = datetime.now(UTC)
    console = stdout_console()
    if reading.items is None:
        console.print("Nothing changed since that cursor.", markup=False)
    for item in reading.items or ():
        guess = " (maybe)" if item.maybe else ""
        said = f"{_age(item.at, now)} {item.kind}{guess} {item.state}: {item.title}"
        console.print(
            f"{said}  [{item.from_ or '?'} → {item.owner or 'nobody yet'}] {_opens(item)}",
            markup=False,
            highlight=False,
            soft_wrap=True,
        )
    unread = [one for one in reading.feeds if one.state != "ok"]
    good = len(reading.feeds) - len(unread)
    if reading.items == ():
        console.print(f"0 items from {good} of {len(reading.feeds)} feeds.", markup=False)
    for one in unread:
        console.print(_feed_line(one, now), markup=False, highlight=False, soft_wrap=True)
