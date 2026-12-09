"""The one-line bar over an agent's pane while the agent is suspended, and its Resume (CZ1).

An agent suspended (``services.suspended``: a process of its pane's tree stopped, or Claude
Code waiting to be continued after a ctrl+z from a terminal attached outside rlx) reads nothing
typed at it, and a pane in rlx has no shell to type ``fg`` in. Its pane says so
(``TerminalPane.SuspendedChanged``), and the view that holds the pane shows this bar above it:
``☾ This agent is suspended.`` and a **Resume** button. The button, and Enter in the pane while
the bar shows (``TerminalPane.ResumeAsked``), send ``SIGCONT`` to that pane's tree alone, read
afresh, on a thread (:data:`RESUME_WORKER`); the pane then asks for a frame at once.

The mark is the icon set's (``icons.SUSPENDED_ICON``, IC1): one cell in every set, never the
pause-bar emoji a terminal may draw two cells wide in its own colours.
"""

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Button, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import icons
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.core import process_table
from aisquare.services import suspended

RESUME_WORKER = "agent-suspended-resume"
"""The worker a Resume runs in: one ``tmux display-message`` for the pane's pid, one ``ps``,
and the signals."""
SUSPENDED_WORDS = "This agent is suspended."
NOTHING_RESUMED = "Nothing in {label}'s pane was suspended any more."
"""Said when a Resume found no process of the pane's tree stopped, and no screen saying the agent
waits: it was continued from elsewhere, or exited, between the bar and the press."""


def bar_words() -> str:
    """The bar's words, its mark the icon set's drawn now."""
    return f"{icons.SUSPENDED_ICON} {SUSPENDED_WORDS}"


class SuspendedBar(Horizontal):
    """``☾ This agent is suspended. [Resume]``, shown while :attr:`pane` says so."""

    DEFAULT_CSS = """
    SuspendedBar { height: 1; width: 1fr; display: none; }
    SuspendedBar > .suspended-words { width: auto; height: 1; padding: 0 1; }
    """

    reader: process_table.Reader | None = None
    """The ``ps`` read a Resume makes (``process_table.ps_text``); a test's fake."""
    signaller: suspended.Signaller | None = None
    """How a Resume signals (``os.kill``); a test's recorder."""

    def __init__(self, pane: TerminalPane, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.pane = pane
        self.resumed: tuple[int, ...] | None = None
        """The pids the last Resume continued, once it answered."""

    def compose(self) -> ComposeResult:
        yield Static(bar_words(), classes="suspended-words", markup=False)

    def show(self, shown: bool) -> None:
        """Shown while the pane's agent is suspended, its mark the set drawn now. The Resume
        button is made the first time: a primary button is restyled at every focus change of
        the side it is on, hidden or not (``test_ui_shell``'s count), and the bar is in every
        agent view and the Manager tab, for an agent that is almost never suspended."""
        if shown:
            self.query_one(".suspended-words", Static).update(bar_words())
            if not self.query("#suspended-resume"):
                self.mount(
                    GuardedButton("Resume", id="suspended-resume", compact=True, variant="primary")
                )
        self.display = shown

    @on(Button.Pressed, "#suspended-resume")
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.resume()

    def resume(self) -> None:
        """Continue the pane's agent, on a thread: its pane's pid from tmux, then
        ``suspended.resume`` over that tree alone. One at a time."""
        pane = self.pane
        pid_of_pane = pane.pid_reader()
        if pid_of_pane is None or not pane.suspended:
            return
        if any(w.group == RESUME_WORKER and not w.is_finished for w in self.workers):
            return
        waiting = pane.waits_to_continue
        reader, signaller = self.reader, self.signaller

        def work() -> tuple[int, ...]:
            root = pid_of_pane()
            if root is None:
                return ()
            return suspended.resume(root, waiting=waiting, reader=reader, signaller=signaller)

        self.run_worker(
            work,
            name=RESUME_WORKER,
            group=RESUME_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @on(Worker.StateChanged)
    def _resume_answered(self, event: Worker.StateChanged) -> None:
        if event.worker.group != RESUME_WORKER or event.state is not WorkerState.SUCCESS:
            return
        result = event.worker.result
        sent = tuple(result) if isinstance(result, tuple) else ()
        self.resumed = sent
        self.pane.resumed()
        if not sent:
            label = self.pane.label or "this agent"
            self.notify(NOTHING_RESUMED.format(label=label), severity="information", markup=False)
