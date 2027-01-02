"""``aisquare watch``: the fleet's one non-AI watcher (P2-W2, #284).

``cli/watch.py`` is the board's ``--watch``; this is the watcher. The work is
``services.watch``; this module parses, prints and honours ``--json``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

import typer

from aisquare.cli.common import AgentPath, fail
from aisquare.core import program as prog
from aisquare.core.console import stderr_console, stdout_console
from aisquare.core.state import get_state
from aisquare.services import store_broker
from aisquare.services import watch as watch_service

app = typer.Typer(
    help="Watch the fleet without a model: dialogs, limits, stalls and pull requests wake "
    "a manager only when something is new.",
    invoke_without_command=True,
)


def _print_tick(report: watch_service.TickReport) -> None:
    if get_state().json_output:
        typer.echo(json.dumps(report.as_json()))
        return
    console = stdout_console()
    stamp = report.at.strftime("%H:%M:%S")
    if not report.new:
        console.print(f"{stamp} nothing new ({len(report.items)} open)", markup=False)
    for item in report.new:
        console.print(f"{stamp} {item.project_name} {item.kind}: {item.summary}", markup=False)
    for path in report.files.values():
        console.print(f"  → {path}", markup=False)
    for label in report.stopped:
        console.print(f"  auto-stopped {label}", markup=False)
    for line in report.woken:
        console.print(f"  {line}", markup=False)
    if report.tidied is not None:
        from aisquare.services import tidy

        tidied = report.tidied
        console.print(
            f"  tidy freed {tidy.size_text(tidied.freed_bytes)} in {sum(tidied.freed.values())}"
            f" paths ({tidied.not_freed} not freed, {tidied.kept} kept)",
            markup=False,
        )
    for note in report.notes:
        stderr_console().print(f"{prog.word()} watch: {note}", markup=False)


@app.callback()
def watch(
    ctx: typer.Context,
    interval: Annotated[
        float | None,
        typer.Option(
            "--interval", help="Seconds between looks (default: \\[watch] interval_seconds)."
        ),
    ] = None,
    once: Annotated[bool, typer.Option("--once", help="Look once, deliver, and exit.")] = False,
    detach: Annotated[
        bool,
        typer.Option("--detach", help="Run in a window of the fleet's tmux server, and return."),
    ] = False,
    stop: Annotated[bool, typer.Option("--stop", help="Stop the running watcher.")] = False,
    restart: Annotated[
        bool,
        typer.Option(
            "--restart",
            help="Stop the running watcher, then start one as --detach does.",
        ),
    ] = False,
    status: Annotated[
        bool, typer.Option("--status", help="Whether a watcher runs, and its last look.")
    ] = False,
    take_over: Annotated[
        int | None,
        typer.Option("--take-over", metavar="PID", hidden=True),
    ] = None,
) -> None:
    """Look every interval; for each project with something new, write the details to a
    file (mode 600), put one ``watch`` line on its board for the manager with the counts
    and the path, and nudge the manager. One watcher per home."""
    if ctx.invoked_subcommand is not None:
        return
    if sum([once, detach, stop, restart, status]) > 1:
        fail(
            "--once, --detach, --stop, --restart and --status are one each",
            error="usage",
            exit_code=2,
        )
    if status:
        _print_watch_status()
        return
    if stop:
        pid = watch_service.stop_detached()
        _say({"stopped": pid}, f"stopped the watcher (pid {pid})" if pid else "no watcher runs")
        return
    if detach or restart:
        try:
            pid = watch_service.restart_detached() if restart else watch_service.detach()
        except watch_service.AlreadyWatching as exc:
            fail(str(exc), error="already_watching")
        except watch_service.EndedAsItStarted as exc:
            fail(f"no watcher runs: {exc}", error="watcher_ended")
        _say(
            {"pid": pid, "session": watch_service.DETACHED_SESSION},
            f"✓ watching (pid {pid}) in tmux session {watch_service.DETACHED_SESSION}; "
            f"`{prog.word()} watch --stop` ends it",
        )
        return
    if once:
        try:
            # A look and its news alone: tidy's job is the loop's, on a thread of its own, and
            # one look never waits on a pass, nor leaves one cut short as it exits (#59).
            looked = watch_service.Watcher(tidy=False).tick()
        except TimeoutError:  # a running watcher's tick holds the state lock
            fail("another look is running; try again in a moment", error="busy")
        _print_tick(looked)
        return
    try:
        watch_service.run(
            interval=interval,
            after=take_over,
            on_tick=_print_tick,
            on_error=lambda said: stderr_console().print(
                f"{prog.word()} watch: {said}", markup=False
            ),
        )
    except watch_service.AlreadyWatching as exc:
        fail(str(exc), error="already_watching")
    except watch_service.HomeLeft:
        _go_on_with_the_home(interval)


def _go_on_with_the_home(interval: float | None) -> None:
    """Once the home is there again, this process from the start, with nothing of what it had: as
    the service goes on (``service run``)."""
    from aisquare.core import selfcli
    from aisquare.services import service_host

    if service_host.wait_for_the_home(who="watcher"):
        every = [] if interval is None else ["--interval", str(interval)]
        selfcli.exec_self(["watch", *every])


def _say(payload: Mapping[str, object], line: str) -> None:
    if get_state().json_output:
        typer.echo(json.dumps(payload))
    else:
        stdout_console().print(line, markup=False)


def _print_watch_status() -> None:
    found = watch_service.watch_status()
    age = found.age()
    payload = {
        "running": found.pid is not None,
        "pid": found.pid,
        "release": found.release,
        "last_scan_at": found.last_scan_at.isoformat() if found.last_scan_at else None,
        "last_scan_age_seconds": int(age.total_seconds()) if age is not None else None,
    }
    if found.pid is None:
        line = f"no watcher runs: `{prog.word()} watch --detach` starts one"
    else:
        line = f"watching (pid {found.pid})"
    if age is not None:
        line += f"; last look {int(age.total_seconds())} s ago"
    _say(payload, line)


@app.command("show")
def show(
    path: Annotated[
        Path | None,
        typer.Argument(help="A detail file a watch line named.", parser=AgentPath()),
    ] = None,
    last: Annotated[bool, typer.Option("--last", help="The newest detail file.")] = False,
) -> None:
    """Print the items a ``watch`` board line counted, from the file it names."""
    if path is not None and last:
        fail("give a path or --last, not both", error="usage", exit_code=2)
    try:
        data = watch_service.show(path)
    except store_broker.OutOfScope as exc:
        # Only a command a sandboxed agent's broker runs is refused here: recorded, as
        # every scope refusal of one is (`cli.team._fail_team`).
        store_broker.record_refusal(exc.kind, str(exc))
        fail(str(exc), error="out_of_scope")
    except (FileNotFoundError, ValueError) as exc:
        fail(str(exc), error="no_such_file")
    if get_state().json_output:
        typer.echo(json.dumps(data))
        return
    console = stdout_console()
    console.print(f"{data['path']} · {data.get('at')}", markup=False)
    for item in data.get("items") or []:
        console.print(f"- {item.get('kind')}: {item.get('summary')}", markup=False)
        detail = item.get("detail") or {}
        excerpt = detail.get("excerpt") if isinstance(detail, dict) else None
        url = detail.get("url") if isinstance(detail, dict) else None
        for extra in (excerpt, url):
            if extra:
                console.print(f"    {extra}", markup=False)
