"""What an app's toasts said, recorded as each is raised: a read no toast's timeout can end.

Not a test module. A toast leaves the screen at its timeout, and Textual's own
``app._notifications`` drops it then too. Read after ``settle``, Settings ▸ Fleet's 5 s
"✓ stopped" toasts were gone on windows-latest, and the test found none (PR #266, CI run
39363641808). A test about what was said calls :func:`record` first, settles, and reads
the list; a test about what is still on screen reads the screen.

Read after a dismiss, ``app._notifications`` can be empty for a toast that was raised: a
screen that notifies and then dismisses has its result callback run first (``call_next``),
ahead of the queued ``Notify``, so a test that waits for the callback can read before the
toast exists (the Stop dialog's, Windows, seq 381). :func:`record` has it at the call.

Read after several actions, the early toasts can be gone. Textual drops an expired toast
whenever ``app._notifications`` is read, and asq's rack shows the newest three: an older one
waits with its time stopped while the shown ones run out. Three switches and two ctrl+z on
the tray's rows lost every "the tray's colour" toast and kept the first, "Saved the tray: off",
on a loaded Windows runner (CI runs 47935602103, 47993688310 and 48266090622); three clicks
on the silence toggle lost the first of its 4 s "Silence on" toasts (#906, rc/0.10.4 runs
48256130726 and 48256148321). A test that reads what several actions said records it before
the first: :func:`record_from_start`, or :func:`record` once the app is in hand.
"""

from __future__ import annotations

from typing import Any

import pytest
from textual.app import App


def record(app: App[Any]) -> list[str]:
    """Every toast ``app`` raises from now on, oldest first. Each is still shown as before."""
    told: list[str] = []
    notify = app.notify

    def recorded(message: str, **kwargs: Any) -> None:
        told.append(message)
        notify(message, **kwargs)

    app.notify = recorded  # type: ignore[method-assign]
    return told


def record_severities(app: App[Any]) -> list[tuple[str, str]]:
    """:func:`record`, each toast with its severity: ``(message, severity)``, oldest first."""
    told: list[tuple[str, str]] = []
    notify = app.notify

    def recorded(message: str, **kwargs: Any) -> None:
        told.append((str(message), str(kwargs.get("severity", "information"))))
        notify(message, **kwargs)

    app.notify = recorded  # type: ignore[method-assign]
    return told


def record_from_start(monkeypatch: pytest.MonkeyPatch, app_class: type[App[Any]]) -> list[str]:
    """Every toast an ``app_class`` app raises from now on, oldest first: :func:`record`, set
    on the class before the app exists, so what its start says is kept too. Each toast is
    still posted and shown as before; ``monkeypatch`` takes the recorder off at the test's
    end."""
    told: list[str] = []
    notify = app_class.notify

    def recorded(self: App[Any], message: str, *args: Any, **kwargs: Any) -> None:
        told.append(str(message))
        notify(self, message, *args, **kwargs)

    monkeypatch.setattr(app_class, "notify", recorded)
    return told
