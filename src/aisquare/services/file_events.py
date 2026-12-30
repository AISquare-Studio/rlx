"""What rlx does about macOS's file-event service: the watcher's line, from 1 GB on and again at
each doubling (#92, FS2), and the restart a person asks for in the app (FS1).

fseventsd keeps the memory it grows to until it restarts (:mod:`aisquare.core.file_events`).
When it holds 1 GB or more, the watcher says so: one line of its own (``team.watch_event``) to
the manager of the project running the most live agents (theirs is the work a busy hold stops),
the first of several, who passes it on to the person. Then again at 2 GB, 4, 8 and so on
(:func:`doublings`): the size counts, not the day. Until 0.10.6 the line came once a day, to
nobody: it said 1.2 GB early one morning, and nothing more was said until the person found
51 GB nine hours later. At those sizes a service that runs away is said six times, and one that
stays where it is, once.
What was last said is in the stamp ``~/.rlx/watch/file-events.json`` and in this process's memory,
so a stamp that cannot be written costs no line twice while the watcher runs. Once the service
has given its memory back both are forgotten (:func:`given_back`), and the next growth is said
from the start.

The line is in rlx's words and names no command (R13): it shows on the board in asq and on
the phone. The command is the Doctor's ``file events`` row's, for the shell. Nothing happens
off macOS, where :func:`aisquare.core.file_events.footprint_bytes` reads nothing.

**The restart** (:func:`free`) is the Doctor's *Free it* button and the row the app's sidebar
shows from the same size on (``cli.ui.free_memory``, FS2), and only those: no command of rlx's
runs it, nothing calls it on its own, and it refuses inside an agent's session. fseventsd
is root's, so macOS itself asks for an administrator, in its own dialog, every time
(AppleScript's ``do shell script … with administrator privileges``). rlx never sees, types or
keeps the password, and what is run as the administrator is one fixed line with nothing of
rlx's or the person's put into it (:data:`RESTART`). One question at a time, whichever of the
two asked, and none once the app quits. launchd starts the service again at once.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aisquare.core import atomic, paths
from aisquare.core import file_events as file_events_core

if TYPE_CHECKING:
    from aisquare.services import managers

LOOK_EVERY_S = 600.0
"""How often the watcher's tick looks at fseventsd (one ``ps``, one ``top``): every ten
minutes."""

RESTART = (
    'do shell script "/usr/bin/killall fseventsd" with prompt '
    '"rlx would like to restart macOS\'s file-event service, to free the memory it holds." '
    "with administrator privileges"
)
"""The whole of what *Free it* asks macOS to run: a constant, so nothing can be put into it."""

_OSASCRIPT = "/usr/bin/osascript"

ANSWER_WITHIN_S = 300.0
"""How long macOS's dialog waits for the person before *Free it* gives up and closes it."""

_asking: subprocess.Popen[str] | None = None
"""The ``osascript`` whose dialog is on the person's screen (:func:`stop_asking`)."""

_one_question = threading.Lock()
"""Held while macOS asks: the sidebar's row and the Doctor's button each run :func:`free` on a
thread of their own, and :data:`_asking` holds one dialog, which a quit closes."""

_closing = False
"""The app is quitting (:func:`stop_asking`): macOS is asked nothing more."""

GIVEN_BACK_BYTES = file_events_core.WARN_BYTES // 2
"""Under half a GB the memory is back: a size that wavers around 1 GB is no new growth."""

_last_said: int | None = None
"""The :func:`doublings` this process last said the line at, 0 once the memory was back; ``None``
before its first look that settled it, when the stamp says."""


def stamp_path() -> Path:
    """This home's record of the last line: when, and what fseventsd held then."""
    return paths.watch_dir() / "file-events.json"


def line(found: int) -> str:
    """The board's line for fseventsd holding ``found`` bytes (R13: no command). What to do
    comes first: the board's stream shows about the first 80 cells of a line."""
    return (
        f"macOS's file-event service holds {file_events_core.size_said(found)}. ⚠ in rlx's sidebar "
        "gives it back. Tell your person: macOS asks them for an administrator, so no agent can "
        "do it. It is a known macOS problem: after days of activity the service "
        f"({file_events_core.SERVICE}) keeps memory it no longer needs, and can take gigabytes an "
        "hour more until it restarts. This line comes again when it has doubled."
    )


def doublings(found: int) -> int:
    """Which size of 1, 2, 4, 8 … GB ``found`` has reached: 1 from 1 GB, 2 from 2 GB, 3 from
    4 GB; 0 under :data:`~aisquare.core.file_events.WARN_BYTES`."""
    return (found // file_events_core.WARN_BYTES).bit_length()


def given_back(found: int, said: int) -> bool:
    """Whether the memory last spoken of at the doubling ``said`` is back, now that the service
    holds ``found``: under :data:`GIVEN_BACK_BYTES`, or two doublings or more below it, a
    service that restarted between two looks. One step back is a size that wavers."""
    return found < GIVEN_BACK_BYTES or said - doublings(found) >= 2


def free() -> str | None:
    """Restart fseventsd, once the person has allowed it in macOS's own administrator dialog
    (see the module). ``None`` when it restarted; otherwise why not, in rlx's words (R13).
    Waits for the person, so never called on a UI's own thread. Never raises."""
    from aisquare.core import spawn

    if sys.platform != "darwin":
        return "only macOS has this service"
    if spawn.run_agents():  # a dialog on the person's screen is theirs to ask for, never an agent's
        return "an agent's session never asks for this: press it in your own rlx"
    if not _one_question.acquire(blocking=False):
        return "macOS is asking already, in the dialog that is up"
    try:
        status, said = _ask_macos()
    except subprocess.TimeoutExpired:
        return "macOS's dialog had no answer for 5 minutes, so nothing changed"
    except (OSError, subprocess.SubprocessError):
        return "this Mac could not show its administrator dialog"
    finally:
        _one_question.release()
    if status == 0:
        return None
    if _closing:
        return "rlx closed, so nothing changed"
    if "(-128)" in said:  # AppleScript's "User canceled."
        return "macOS's dialog was closed, so nothing changed"
    return "macOS did not restart it; restarting the Mac gives the memory back too"


def free_if_heavy() -> tuple[bool, str]:
    """The app's row pressed (``cli.ui.free_memory``, FS2): :func:`free`, unless the service
    holds little by now (another rlx on this home freed it, or it restarted). Whether the memory
    is back, and what to say. Waits for the person as :func:`free` does, and never raises."""
    held = file_events_core.footprint_bytes()
    if held is not None and not file_events_core.heavy(held):
        return True, f"macOS's file-event service holds {file_events_core.size_said(held)} now"
    why = free()
    if why is not None:
        return False, why
    if held is None:
        return True, "macOS's file-event service restarted"
    return True, f"macOS gave back {file_events_core.size_said(held)} of memory"


def _ask_macos() -> tuple[int, str]:
    """Run :data:`RESTART`: its exit status and what it said. No shell, no input of ours. Not
    once the app quits, which can be between the press and here (the size is read first, up to
    ten seconds on a Mac short of memory): asked before the dialog, and again once
    :func:`stop_asking` can find it."""
    global _asking
    from aisquare.core import spawn

    if _closing:
        return -1, ""
    asked = subprocess.Popen(
        [_OSASCRIPT, "-e", RESTART],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env={**spawn.untraced_env(), "LC_ALL": "C"},
    )
    _asking = asked
    if _closing:
        asked.kill()
    try:
        _out, said = asked.communicate(timeout=ANSWER_WITHIN_S)
    except BaseException:  # no answer in time, above all: its dialog goes too
        asked.kill()
        asked.wait()
        raise
    finally:
        _asking = None
        if asked.stderr is not None:
            asked.stderr.close()
    return asked.returncode, said


def stop_asking() -> None:
    """The app quits: close macOS's dialog, if one of ours is still up, by ending the
    ``osascript`` that asked for it. Python waits for the thread that reads its answer, so the
    terminal stayed blank until somebody answered, up to :data:`ANSWER_WITHIN_S`. A press whose
    dialog is not up yet shows none (:data:`_closing`, set before the look at what is up)."""
    global _closing
    _closing = True
    asked = _asking
    if asked is not None:
        with contextlib.suppress(OSError):
            asked.kill()


def may_ask() -> None:
    """The app starts: macOS may be asked again, whatever app of this process quit before."""
    global _closing
    _closing = False


def after_tick(now: datetime) -> str | None:
    """One look, from the watcher's tick: when fseventsd holds
    :data:`~aisquare.core.file_events.WARN_BYTES` or more and has doubled since the last line
    (:func:`doublings`), the line, to a manager of :func:`busiest_board`'s project. The line
    said, or ``None``: under the threshold, said at this size, off macOS, no live agent, or the
    team is off. A board that will not take it raises, and the next look tries again.

    A size that wavers around a doubling, 1 GB too, is said once (:func:`given_back`).

    Never a ``note``: one with no session addressed to the manager is the person's reply to it
    (``remote_needs.needs_from_board``), and closed the manager's own open question."""
    global _last_said
    found = file_events_core.footprint_bytes()
    if found is None:
        return None
    reached = doublings(found)
    last = _last_said if _last_said is not None else _said_at_size()
    if last and given_back(found, last):
        last = _last_said = 0
        with contextlib.suppress(OSError):
            stamp_path().unlink(missing_ok=True)
    if reached <= last:
        return None
    from aisquare.core import orchestrator

    if not orchestrator.team_enabled():
        return None
    project_id = busiest_board()
    if project_id is None:
        return None
    from aisquare.services import fleet as fleet_service
    from aisquare.services import team as team_service

    said = line(found)
    board, to = _its_manager(project_id)
    team_service.watch_event(board, said, project_id=project_id, to=to)
    with contextlib.suppress(Exception):  # the line is there: the manager reads it at its turn
        fleet_service.nudge_manager(project_id, reason="file events", board=board)
    _last_said = reached
    with contextlib.suppress(OSError):  # this process's memory still keeps it to once a doubling
        _write_stamp({"said_at": now.isoformat(timespec="seconds"), "bytes": found})
    return said


def _its_manager(project_id: str) -> tuple[str, managers.Address]:
    """The board the line goes on, the one that ``project_id``'s manager reads, and how it is
    addressed. Of several, to the first that runs and has work (``managers.at_work``), else the
    first that runs: one is enough to tell the person. One that wraps up may be gone before it
    does, so it is told only where no other runs."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service
    from aisquare.services import managers

    with store_session() as store:
        seated = store.fleet_managers(project_id)
        opened = store.manager_boards(project_id)
        at_work = managers.at_work(store, project_id) if len(opened) > 1 else []
    if len(opened) > 1:
        running = {managers.name_of(row) for row in seated}
        stay = [each.name for each in opened if each.wrapping_since is None]
        names = [*at_work, *stay, *(each.name for each in opened)]
        first = next((name for name in names if name in running), names[0])
        return next(e.board_id for e in opened if e.name == first), managers.for_one(first)
    board = fleet_service.board_of_row(seated[-1]) if seated else project_id
    return board, managers.Address(managers.MANAGER)


def busiest_board() -> str | None:
    """The project running the most live agents (the captain not counted), the first by id
    on a tie; ``None`` when none runs one."""
    from aisquare.services import fleet as fleet_service

    counts, _rows = fleet_service._live_by_project()
    if not counts:
        return None
    return min(counts, key=lambda project: (-counts[project], project))


_STAMP_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
"""Opened never blocking, as tidy's stamp is: a FIFO at its path is never waited on."""


def _said_at_size() -> int:
    """The :func:`doublings` the stamp says the last line was said at, 0.10.6's own stamp
    included, which has the same size in it; 0 with no stamp, or none that can be read: a folder
    (its read raises), a FIFO (read empty, never waited on), a torn one, one with no size."""
    try:
        fd = os.open(stamp_path(), _STAMP_READ)
    except OSError:
        return 0
    try:
        with open(fd, "rb", closefd=False) as opened:
            data: Any = json.loads(opened.read().decode("utf-8"))
        found = data["bytes"]
    except (OSError, ValueError, TypeError, KeyError):
        return 0
    finally:
        os.close(fd)
    return doublings(found) if type(found) is int and found > 0 else 0


def _write_stamp(data: dict[str, Any]) -> None:
    path = stamp_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(path, json.dumps(data), durable=False, keep_mode=False)
