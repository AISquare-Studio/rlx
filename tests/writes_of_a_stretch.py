"""What rlx writes into its home over a stretch of minutes (FS2): a program, not a test.

``tests/test_idle_costs_no_file_events.py`` runs it in a process of its own, for the audit hook
that counts, which cannot be taken away again. A service and an open window beat and write their
status by the clock the program steps, five seconds a step, and with ``turns`` more than 0 five
sessions take a turn a minute, through rlx's own hooks. It prints, as JSON, how often each file of
the home was changed. One change is what costs macOS's file-event service a batch: a file opened to
be written, a temp file renamed into place, a file removed, a database connection that wrote.
"""

from __future__ import annotations

import collections
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

STEP_SECONDS = 5.0
SESSIONS = [f"0000000{n}-0000-4000-8000-000000000000" for n in range(5)]

changes: collections.Counter[str] = collections.Counter()
counting = False
home = ""


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not counting or event not in ("open", "os.rename", "os.remove", "os.mkdir"):
        return
    path = args[1] if event == "os.rename" else args[0]
    if not isinstance(path, str | bytes | os.PathLike):
        return  # a descriptor
    name = os.fsdecode(path)
    if not name.startswith(home + os.sep):
        return
    if event == "open":
        writes = isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR)
        # A lock is opened to be held and never written; a temp counts as it is renamed.
        if not writes or name.endswith((".lock", ".tmp")):
            return
    if event == "os.mkdir" and os.path.lexists(name):
        return  # asked for and there already: nothing is made
    if event == "os.remove" and not os.path.lexists(name):
        return
    changes[os.path.relpath(name, home)] += 1


class _Counted(sqlite3.Connection):
    def close(self) -> None:
        if counting and self.total_changes:
            changes["rlx.db"] += 1
        super().close()


_connect = sqlite3.connect


def _counted_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    kwargs.setdefault("factory", _Counted)
    found: sqlite3.Connection = _connect(*args, **kwargs)
    return found


def main(minutes: int, turns: int, work: Path) -> None:
    global counting, home
    setattr(sqlite3, "connect", _counted_connect)  # noqa: B010 — its overloads are no matter
    sys.addaudithook(_audit)

    from typer.testing import CliRunner

    from aisquare.cli.app import app
    from aisquare.core import instances, paths
    from aisquare.core.store import KeptOpen, store_session
    from aisquare.services import service_host

    home = str(paths.aisquare_home())
    now = [1000.0]

    class Steady:
        first = 0.0

        def __init__(self, name: str, every: float) -> None:
            self.name, self.every = name, every

        def start_part(self) -> None: ...

        def stop_part(self) -> None: ...

        def tick_part(self) -> service_host.PartHealth:
            return service_host.PartHealth("ok", "as before")

    def rlx(*argv: str, said: dict[str, Any] | None = None) -> None:
        done = CliRunner().invoke(app, list(argv), input=json.dumps(said) if said else None)
        if done.exit_code:
            raise SystemExit(f"rlx {' '.join(argv)}: {done.output}")

    os.chdir(work)
    rlx("project", "onboard")
    rlx("team", "on")
    for session in SESSIONS:
        rlx("hook", "session-start", said={"session_id": session, "cwd": str(work)})
    with store_session():
        pass
    kept = KeptOpen()
    kept.keep()
    live = []
    for kind in ("service", "native"):
        me = instances.describe_this_process(kind="service" if kind == "service" else "native")
        with instances.gate():
            live.append(instances.register(me))
    host = service_host.ServiceHost(
        [Steady("remote", 2.0), Steady("nudges", 5.0), Steady("usage", 60.0)],
        clock=lambda: now[0],
        status_path=service_host.status_path(),
        describe=lambda: {"instance": live[0].instance.id},
    )
    host.start_parts()

    def step() -> None:
        until = now[0] + STEP_SECONDS
        while now[0] < until:
            now[0] += max(host.tick_parts(), 0.1)
        for each in live:
            each.beat()
        instances.live_instances()

    step()  # the start of it all, which is not the stretch
    counting = True
    for _minute in range(minutes):
        for _ in range(turns):
            for session in SESSIONS:
                said = {"session_id": session, "cwd": str(work), "prompt": "go on"}
                rlx("hook", "user-prompt-submit", said=said)
                rlx("hook", "stop", said=said)
        for _ in range(int(60 / STEP_SECONDS)):
            step()
    counting = False
    beats = [instances.live_instances(prune=False)]
    print(json.dumps({"changes": dict(changes), "live": len(beats[0])}))
    kept.close()
    for each in live:
        each.deregister()


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))
