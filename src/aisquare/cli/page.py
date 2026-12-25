"""``rlx page``: the page you shaped on the Page tab, with the rows it has now."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Annotated

import typer
from rich.text import Text

from aisquare.cli.common import fail
from aisquare.core import experimental
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.services import page_read, pages
from aisquare.services.page_source import one_line, page_source


def page(
    name: Annotated[
        str, typer.Argument(help="The page, by its file's name without .toml.")
    ] = pages.DEFAULT_PAGE,
) -> None:
    """Print your page: each box with its rows, and what no box shows.

    The page is the one on the Page tab of `rlx ui`, from its file in rlx's
    home (pages/<name>.toml). Reads it, and changes nothing. With --json: the
    page, its boxes, each box's rows and state, and the last line.
    """
    if not experimental.page_enabled():
        said = experimental.page_off()
        fail(said, error="page_off", hint=said, exit_code=2)
    if not pages.is_page_name(name):
        fail(
            f"{name!r} is no page's name: use letters, digits, - and _.",
            error="page_unknown",
            ref=name,
        )
    source = page_source()
    file = pages.open_page(name)
    if name != pages.DEFAULT_PAGE and not file.path.is_file():
        fail(f"there is no page {name!r} ({file.path})", error="page_unknown", ref=name)
    reader = page_read.PageReader(source)
    reader.read_now(pages.Page())  # which feeds there are, as the file is checked against them
    everything = reader.everything
    try:
        file.look([feed.id for feed in everything.feeds] if everything.read else None)
    except OSError as exc:
        fail(f"cannot read {file.path}: {exc}", error="page_unreadable", ref=name, detail=str(exc))
    if file.error is not None:
        said = str(file.error)
        fail(f"{file.path}, {said}", error="page_refused", ref=name, detail=said)
    reader.read_now(file.page)
    now = datetime.now(tz=UTC)
    answer = page_read.answer(reader, file.page, now, id=name, file=str(file.path))
    if get_state().json_output:
        typer.echo(json.dumps(answer.as_json(), ensure_ascii=False))
        return
    console = stdout_console()
    console.print(Text(file.page.name, style="bold"))
    if answer.sample:
        console.print(Text("sample rows, not your feeds yet", style="dim"))
    for key in file.page.order:
        box, state = file.page.boxes[key], answer.states[key]
        console.print(Text(f"\n{box.title}", style="bold"))
        for item in state.rows:
            aside = f"{item.kind} · {page_read.age(item.at, now)}"
            console.print(Text(f"  {one_line(item.title)} · {aside}"))
        for said in page_read.said_of(state, now):
            console.print(Text(f"  {said}", style="dim"))
    console.print(Text(f"\n{answer.last.said}"))
