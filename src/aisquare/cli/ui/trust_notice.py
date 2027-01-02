"""A yes to a project's own code, shown to the person once, with the way to take it back.

rlx keeps a person's yes in the accounts of an agent that asks nobody itself
(``services.project_trust``), and an agent then runs that project's code. Wherever a yes there is
came from, the app a person opens says so once: a toast that names the agent and the project, with
*Take back*. A yes they gave here is said for a moment; one that came from anywhere else (the
command, another window, the file itself) stays until they answer it, as it may not be theirs.

Never a need: no bell, no needs-you mark. A look every :data:`LOOK_EVERY` seconds, off the UI
thread, which reads nothing where the agent has no account.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from textual.message import Message

from aisquare.cli.ui import toasts
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.claude_sharing import SharingError
from aisquare.services import project_trust

if TYPE_CHECKING:
    from textual.app import App
    from textual.notifications import Notification

LOOK_EVERY = 20.0
SOON = 2.0
"""After a press that gave a yes: the start keeps it first."""
SAID_FOR = 12.0
STAYS_FOR = 86_400.0
"""A yes from elsewhere: until it is answered. A day with nobody there answers nothing."""
FOLDER_CELLS = 44
TAKE_BACK = "Take back"
TRUST_LOOK_WORKER = "project-trust-look"
TRUST_ANSWER_WORKER = "project-trust-answer"

Yes = tuple[str, str]
"""An agent, and the project a yes is kept for (``TrustScope.key``)."""


class ProjectTrusted(Message):
    """The person pressed *Trust this project* here."""

    def __init__(self, agent: str, key: str) -> None:
        super().__init__()
        self.yes: Yes = (agent, key)


def yes_said(yes: Yes, *, here: bool) -> str:
    """The toast's words: which agent runs which project's code."""
    from pathlib import Path

    from aisquare.cli.ui.project_code import named
    from aisquare.cli.ui.sidebar import short_path

    agent, key = yes
    runs = (
        f"{get_adapter(agent).label} may now run the code that comes with "
        f"{named(short_path(Path(key)), FOLDER_CELLS)}"
    )
    return f"{runs}, as you said." if here else f"{runs}. If you did not say so, take it back."


class TrustNotice:
    """The yeses shown in one app run (``FleetApp(star=True)``, the app a person opens)."""

    def __init__(self, app: App[Any]) -> None:
        self.app = app
        self.said_here: set[Yes] = set()
        self.up: dict[Yes, Notification] = {}

    def trust_opened(self) -> None:
        self.look_for_yeses()
        self.app.set_interval(LOOK_EVERY, self.look_for_yeses)

    def yes_given(self, yes: Yes) -> None:
        self.said_here.add(yes)
        self.app.set_timer(SOON, self.look_for_yeses)

    def look_for_yeses(self) -> None:
        said_here = frozenset(self.said_here)

        def find_yeses() -> None:
            found = project_trust.yeses_not_shown()
            here = [yes for yes in found if yes in said_here]
            for yes in here:
                project_trust.yes_shown(*yes)
            self._tell(self._show_yeses, [yes for yes in found if yes not in here], here)

        self._aside(find_yeses, TRUST_LOOK_WORKER)

    def _show_yeses(self, found: list[Yes], here: list[Yes]) -> None:
        offered = toasts.offered_asks(self.app)
        for yes, toast in list(self.up.items()):
            if toast.identity not in offered:
                del self.up[yes]
            elif yes not in found:  # answered in another window, or taken back in Settings
                del self.up[yes]
                self.app._unnotify(toast)
        for yes in here:
            if yes in self.said_here:  # a look before this one may have told of it
                self.said_here.discard(yes)
                self._show_yes(yes, here=True)
        for yes in found:
            if yes not in self.up:
                self.up[yes] = self._show_yes(yes, here=False)

    def _show_yes(self, yes: Yes, *, here: bool) -> Notification:
        since = time.monotonic()

        def closed() -> None:
            self.up.pop(yes, None)
            if not here and time.monotonic() - since < STAYS_FOR:
                self._aside(lambda: project_trust.yes_shown(*yes), TRUST_ANSWER_WORKER)

        def take_back() -> None:
            self.up.pop(yes, None)
            self._aside(lambda: self._end_the_yes(yes), TRUST_ANSWER_WORKER)

        return toasts.show_ask(
            self.app,
            yes_said(yes, here=here),
            button=TAKE_BACK,
            pressed=take_back,
            closed=closed,
            timeout=SAID_FOR if here else STAYS_FOR,
        )

    def _end_the_yes(self, yes: Yes) -> None:
        label = get_adapter(yes[0]).label
        try:
            project_trust.take_back(*yes)
        except (SharingError, OSError) as exc:
            said, severity = f"your answer was not taken back: {exc}", "error"
        else:
            said = (
                f"Taken back. {label}'s next agent there starts without that code. One at work "
                "may keep it until it restarts."
            )
            severity = "information"
        self._tell(
            lambda: self.app.notify(said, severity=severity, timeout=10, markup=False)  # type: ignore[arg-type]
        )

    def _aside(self, work: Callable[[], None], name: str) -> None:
        self.app.run_worker(work, name=name, thread=True, exit_on_error=False)

    def _tell(self, then: Callable[..., object], *args: object) -> None:
        """``then(*args)`` on the UI thread; nothing once the app has gone."""
        with contextlib.suppress(RuntimeError):
            self.app.call_from_thread(then, *args)
