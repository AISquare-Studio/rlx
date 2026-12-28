"""The writer commands registered on the ``rlx rr`` group."""

from __future__ import annotations

import json
from typing import Annotated

import typer

from aisquare.cli.common import fail
from aisquare.core.console import stdout_console
from aisquare.core.state import get_state
from aisquare.models import TeamEvent
from aisquare.services import project as project_service
from aisquare.services import rr_write

SessionRef = Annotated[
    str | None,
    typer.Option("--as", help="Act as this team session (id prefix, from your board)."),
]


def _said(event: TeamEvent) -> None:
    if get_state().json_output:
        typer.echo(json.dumps(event.model_dump(mode="json")))
        return
    if event.kind == "question":
        version = (event.meta or {}).get("version", 1)
        message = f"question {event.id} · version {version} · for {event.to_role}"
    elif event.kind == "answer":
        message = f"answer {event.id} · question {(event.meta or {}).get('reply_to')}"
    elif event.kind == "result":
        message = f"done {event.id} · {event.text}"
    else:
        message = f"{event.kind} {event.id} · {event.text}"
    stdout_console().print(message, markup=False, highlight=False)


def register(app: typer.Typer) -> None:
    """Add the writer commands without owning the rail's command group."""

    @app.command("ask")
    def ask_command(
        for_: Annotated[str | None, typer.Argument(help="A person's name, or 'team'.")] = None,
        text: Annotated[
            str | None,
            typer.Argument(help="The question itself, with details below if needed."),
        ] = None,
        ends_with: Annotated[
            str | None,
            typer.Option(
                "--ends-with", help="What ends it: answer, a pull request, issue, or task."
            ),
        ] = None,
        summary: Annotated[
            str | None,
            typer.Option(
                "--summary", help="The question itself; omit it when the first line fits."
            ),
        ] = None,
        replaces: Annotated[
            str | None, typer.Option("--replaces", help="The older question this one replaces.")
        ] = None,
        choices: Annotated[
            list[str] | None,
            typer.Option("--choice", help="One answer choice; repeat up to five times."),
        ] = None,
        agent_may: Annotated[
            bool,
            typer.Option(
                "--agent-may", help="Allow an agent to answer; a person answers by default."
            ),
        ] = False,
        as_session: SessionRef = None,
    ) -> None:
        """Ask one person or the team a short question."""
        try:
            question = text if text is not None else (for_ or "")
            audience = for_ if text is not None else ""
            event = rr_write.ask(
                audience or "",
                question,
                ends_with=ends_with,
                summary=summary,
                replaces=replaces,
                choices=choices,
                agent_may=agent_may,
                session_ref=as_session,
            )
        except rr_write.WriteRefused as exc:
            fail(str(exc), error=exc.code, exit_code=2)
        except project_service.NotAdded as exc:
            fail(str(exc), error="not_added", exit_code=2)
        _said(event)

    @app.command("answer")
    def answer_command(
        text: Annotated[str, typer.Argument(help="The answer to keep under its question.")],
        in_reply_to: Annotated[str, typer.Option("--in-reply-to", help="The question ID.")],
        to_version: Annotated[
            int, typer.Option("--to-version", help="The question version that was read.")
        ],
        as_session: SessionRef = None,
    ) -> None:
        """Answer under a question, at the version that was read.

        'Only you' means: rlx takes this only from a command that a person runs in a terminal,
        outside an agent's session. This guards against mistakes and against honest agents.
        It does not stop a program that runs as you on this laptop and makes a terminal of its own.
        """
        try:
            event = rr_write.answer(
                text,
                in_reply_to=in_reply_to,
                to_version=to_version,
                session_ref=as_session,
            )
        except rr_write.WriteRefused as exc:
            fail(str(exc), error=exc.code, exit_code=2)
        except project_service.NotAdded as exc:
            fail(str(exc), error="not_added", exit_code=2)
        _said(event)

    @app.command("note")
    def note_command(
        text: Annotated[str, typer.Argument(help="Information that asks nobody to act.")],
        fyi: Annotated[
            bool, typer.Option("--fyi", help="Confirm that a named person needs no action.")
        ] = False,
        as_session: SessionRef = None,
    ) -> None:
        """Write information; a person's name calls nobody."""
        try:
            event = rr_write.note(text, fyi=fyi, session_ref=as_session)
        except rr_write.WriteRefused as exc:
            fail(str(exc), error=exc.code, exit_code=2)
        except project_service.NotAdded as exc:
            fail(str(exc), error="not_added", exit_code=2)
        _said(event)

    @app.command("done")
    def done_command(
        text: Annotated[str, typer.Argument(help="What is true and finished now.")],
        as_session: SessionRef = None,
    ) -> None:
        """Add a new current result and attach its run; rlx names the earlier one."""
        try:
            event = rr_write.done(text, session_ref=as_session)
        except rr_write.WriteRefused as exc:
            fail(str(exc), error=exc.code, exit_code=2)
        except project_service.NotAdded as exc:
            fail(str(exc), error="not_added", exit_code=2)
        _said(event)
