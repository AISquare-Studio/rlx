from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated

import typer

from aisquare.cli.common import fail
from aisquare.core import experimental
from aisquare.core.console import stdout_console
from aisquare.core.orchestrator import team_project
from aisquare.core.state import get_state
from aisquare.core.store import AmbiguousIdError, AskClosedError
from aisquare.services import asks as ask_service


def _on() -> None:
    if not experimental.asks_enabled():
        fail(experimental.asks_off(), error="experimental_off", exit_code=2)


def asks(
    json_output: Annotated[bool, typer.Option("--json", help="Emit the ask list as JSON.")] = False,
) -> None:
    """List explicitly linked board asks and their state."""
    _on()
    project = team_project(None)
    rows = ask_service.list_asks(project.id)
    if json_output or get_state().json_output:
        typer.echo(json.dumps([row.as_dict() for row in rows]))
        return
    if not rows:
        stdout_console().print("No asks on this board.")
        return
    for row in rows:
        stdout_console().print(f"{row.id}  {row.state}  {row.owner}  {row.title}", markup=False)


def answer(
    ref: Annotated[str, typer.Argument(help="The ask id, for example ask-a1b2c3.")],
    response: Annotated[
        str | None, typer.Argument(help="An option number, answer text, or drop reason.")
    ] = None,
    drop: Annotated[bool, typer.Option("--drop", help="Close the ask with a reason.")] = False,
    later: Annotated[
        str | None, typer.Option("--later", help="Hide until a duration or ISO time.")
    ] = None,
    hand: Annotated[
        str | None, typer.Option("--hand", help="Hand the open ask to another owner.")
    ] = None,
) -> None:
    """Record an ask move first, then deliver it to the asker."""
    _on()
    actions = sum((drop, later is not None, hand is not None))
    if actions > 1:
        fail("choose only one of --drop, --later and --hand", error="invalid_move", exit_code=2)
    if hand is not None and response is not None:
        fail("--hand takes its owner as the option value", error="invalid_move", exit_code=2)
    if later is not None and response is not None:
        fail("--later takes its time as the option value", error="invalid_move", exit_code=2)
    if drop and not (response or "").strip():
        fail("--drop needs a reason", error="invalid_move", exit_code=2)
    if not actions and not (response or "").strip():
        fail("give an option number or an answer", error="invalid_move", exit_code=2)

    try:
        if hand is not None:
            result = ask_service.write_move(ref, move="handed", owner=hand)
        elif later is not None:
            result = ask_service.write_move(ref, move="deferred", until=_later(later))
        elif drop:
            result = ask_service.write_move(ref, move="dropped", text=response)
        else:
            project = team_project(None)
            asked = ask_service.find_ask(ref, project.id)
            option = int(response) if response and response.isdecimal() and asked.options else None
            result = ask_service.write_move(
                ref, move="answered", text=None if option is not None else response, option=option
            )
    except AskClosedError as exc:
        fail(str(exc), error="ask_closed", ref=ref)
    except (KeyError, AmbiguousIdError) as exc:
        fail(f"no one ask matches {ref!r}: {exc}", error="ask_not_found", ref=ref)
    except (ValueError, experimental.ExperimentalAgentOff) as exc:
        fail(str(exc), error="invalid_move", ref=ref)

    row = result.ask.as_dict()
    if get_state().json_output:
        typer.echo(
            json.dumps(
                {
                    "ask": row,
                    "answer_event": result.event.as_envelope().model_dump(mode="json"),
                    "delivered": result.delivered,
                    "delivery": result.delivery,
                }
            )
        )
        return
    stdout_console().print(
        f"✓ {result.ask.id} {result.event.meta.get('move') if result.event.meta else 'moved'}: "
        f"{result.event.text} · {result.delivery}",
        markup=False,
    )


def _later(value: str) -> datetime:
    found = re.fullmatch(r"(\d+)([smhd])", value.strip().lower())
    if found is not None:
        seconds = int(found.group(1)) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[found.group(2)]
        if seconds:
            return datetime.now(UTC) + timedelta(seconds=seconds)
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        fail("--later takes 30m, 2h, 1d, or an ISO timestamp", error="invalid_move")
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(UTC)
