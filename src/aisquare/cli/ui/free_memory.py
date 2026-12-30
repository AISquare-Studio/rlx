"""``⚠ Free 1.2 GB of memory`` in the sidebar, while macOS's file-event service holds a GB or
more (FS2), and what pressing it does.

fseventsd keeps memory it no longer needs, and past a point takes gigabytes an hour until it
restarts (``core.file_events``). rlx said so on the Doctor's page, which has to be opened, and
once a day on a board: said at 1.2 GB in the early morning, the line was still the only one nine
hours later, at 51 GB. So the app says it where the person looks: one row under *⚙ Settings*, from
1 GB until the memory is back, with the size as it is now, and one toast as it first appears and
at each doubling after it (``services.file_events.doublings``), as the board is told. A size that
cannot be read changes nothing: the last one stands.

The size is read off the UI thread, at the housekeeping tick (``FleetApp._housekeeping``), every
:data:`LOOK_EVERY_SECONDS`: one ``ps`` and one ``top``, on macOS alone. Pressing the row asks for
what the Doctor's *Free it* does (``services.file_events.free_if_heavy``): macOS's own
administrator dialog, every time. Nothing here restarts anything on its own.
"""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING, NamedTuple

from textual.worker import Worker, WorkerState

from aisquare.core import file_events as file_events_core

if TYPE_CHECKING:
    from aisquare.cli.ui.app import FleetApp

LOOK_WORKER = "file-events-look"
"""The worker that reads what fseventsd holds."""
FREE_WORKER = "file-events-free"
"""The worker that waits for macOS's administrator dialog."""

LOOK_EVERY_SECONDS = 300.0
"""How often the size is read: it grew by some 5 GB an hour on a busy Mac, so the row's figure
is never far behind, and the look costs a fifth of a second."""


class Freed(NamedTuple):
    """How a press ended."""

    ok: bool
    said: str


def appeared_said(held: int) -> str:
    """The toast, as the row first appears and again at each doubling."""
    return (
        f"macOS is holding {file_events_core.size_said(held)} of memory it does not need. "
        "⚠ in the sidebar gives it back"
    )


def free() -> Freed:
    """What pressing the row does, off the UI thread: it waits for the person's answer."""
    from aisquare.services import file_events

    return Freed(*file_events.free_if_heavy())


class FreeMemory:
    """The row's upkeep for one running rlx: when to look, what to show, one press at a time."""

    def __init__(self, app: FleetApp) -> None:
        self._app = app
        self._look_at = 0.0
        self._held: int | None = None
        """What the row shows; ``None`` while it is hidden."""
        self._said = 0
        """The doubling the toast last said (``services.file_events.doublings``)."""
        self._asking = False
        """macOS's dialog is up: the row says so, and a second press does nothing."""

    def look_if_due(self) -> None:
        """Read the size again when :data:`LOOK_EVERY_SECONDS` have passed; on macOS alone."""
        now = time.monotonic()
        if sys.platform != "darwin" or self._asking or now < self._look_at:
            return
        self._look_at = now + LOOK_EVERY_SECONDS
        self._app.run_worker(
            file_events_core.footprint_bytes,
            name=LOOK_WORKER,
            group=LOOK_WORKER,
            thread=True,
            exclusive=True,
            exit_on_error=False,
        )

    def press(self) -> None:
        """The row was pressed: ask macOS, once."""
        if self._asking or self._held is None:
            return
        self._asking = True
        self._app.sidebar.show_free_memory(self._held, asking=True)
        self._app.run_worker(
            free,
            name=FREE_WORKER,
            group=FREE_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def worker_done(self, event: Worker.StateChanged) -> bool:
        """Show what one of the two workers answered; whether ``event`` was theirs."""
        if event.worker.name not in (LOOK_WORKER, FREE_WORKER):
            return False
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return True
        result = event.worker.result if event.state is WorkerState.SUCCESS else None
        if event.worker.name == LOOK_WORKER:
            # A press since then has the row's word, and a size that could not be read (`ps` and
            # `top` have 5 seconds each) says nothing: the row stays as it is.
            if not self._asking and isinstance(result, int):
                self._show(result)
            return True
        self._asking = False
        freed = result if isinstance(result, Freed) else Freed(False, "it could not be asked")
        self._show(0 if freed.ok else self._held or 0, announce=False)
        self._look_at = 0.0 if freed.ok else self._look_at  # the next tick reads what it holds now
        self._app.notify(
            freed.said if freed.ok else f"The memory was not freed: {freed.said}",
            severity="information" if freed.ok else "warning",
            timeout=8 if freed.ok else 10,
            markup=False,
        )
        return True

    def _show(self, held: int, *, announce: bool = True) -> None:
        from aisquare.services import file_events

        heavy = held if file_events_core.heavy(held) else None
        self._held = heavy
        self._app.sidebar.show_free_memory(heavy)
        if self._said and file_events.given_back(held, self._said):
            self._said = 0
        if heavy is None:
            return
        reached = file_events.doublings(heavy)
        if announce and reached > self._said:
            self._said = reached
            self._app.notify(appeared_said(heavy), severity="warning", timeout=12, markup=False)
