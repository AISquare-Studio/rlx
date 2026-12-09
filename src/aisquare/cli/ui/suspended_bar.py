"""The one-line bar over an agent's pane while the agent is suspended, and its Resume (CZ1).

An agent suspended (``services.suspended``: the agent itself stopped, or Claude Code waiting to
be continued after a ctrl+z from a terminal attached outside rlx) reads nothing typed at it, and
a pane in rlx has no shell to type ``fg`` in. Its pane says so
(``TerminalPane.SuspendedChanged``), and the view that holds the pane shows this bar above it,
``☾ This agent is suspended.``, and under the pane, after the agent's own suspended line, a
**Resume** button (:class:`ResumeRow`) in the look of the Manager tab's *Start manager*
(``theme.ACTION_BUTTON``: the owner's design). The button, and Enter in the pane
(``TerminalPane.ResumeAsked``), send ``SIGCONT`` to that pane's tree alone, read afresh, on a
thread (:data:`RESUME_WORKER`); the pane then asks for a frame at once.

A program the agent runs stopped, the agent not (``FleetAgentStatus.program_stopped``), shows
the bar too, in words of its own (:data:`PROGRAM_STOPPED_WORDS`), and the button continues that
program. Enter stays the agent's then: it still reads its keys (review of #914).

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
from aisquare.cli.ui.theme import ACTION_BUTTON, ACTION_BUTTON_CSS
from aisquare.core import process_table
from aisquare.services import suspended

RESUME_WORKER = "agent-suspended-resume"
"""The worker a Resume runs in: one ``tmux display-message`` for the pane's pid, one ``ps``,
and the signals."""
SUSPENDED_WORDS = "This agent is suspended."
PROGRAM_STOPPED_WORDS = "A program this agent runs is stopped."
"""The bar's words while only a program the agent runs is stopped: the agent is not."""
NOTHING_RESUMED = "Nothing in {label}'s pane was suspended any more."
"""Said when a Resume found no process of the pane's tree stopped, and no screen saying the agent
waits: it was continued from elsewhere, or exited, between the bar and the press."""


def bar_words(*, agent: bool = True) -> str:
    """The bar's words, its mark the icon set's drawn now: the agent suspended, or with
    ``agent`` false a program it runs stopped."""
    return f"{icons.SUSPENDED_ICON} {SUSPENDED_WORDS if agent else PROGRAM_STOPPED_WORDS}"


class ResumeRow(Horizontal):
    """The bar's **Resume**, under the pane: a primary button at Textual's own height, the
    Manager tab's *Start manager*'s look (``theme.ACTION_BUTTON``). The view yields it after
    the pane (:attr:`SuspendedBar.row`); shown and hidden with its bar."""

    DEFAULT_CSS = (
        """
    ResumeRow { height: auto; width: 1fr; display: none; }
    """
        + ACTION_BUTTON_CSS
    )

    def __init__(self, bar: SuspendedBar, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.bar = bar

    @on(Button.Pressed, "#suspended-resume")
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.bar.resume()


class SuspendedBar(Horizontal):
    """``☾ This agent is suspended.`` over :attr:`pane`, and its :attr:`row`'s **Resume** under
    it, shown while the pane says so."""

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
        self.row = ResumeRow(self, id=f"{id}-row" if id is not None else None)
        """Where the Resume button is: the view yields it under the pane."""
        self.resumed: tuple[int, ...] | None = None
        """The pids the last Resume continued, once it answered."""

    def compose(self) -> ComposeResult:
        yield Static(bar_words(), classes="suspended-words", markup=False)

    def show(self, shown: bool) -> None:
        """Shown while something in the pane is stopped, with its row: the words say whether it
        is the agent itself (``TerminalPane.agent_suspended``), their mark the set drawn now.
        The Resume button is made the first time: a primary button is restyled at every focus
        change of the side it is on, hidden or not (``test_ui_shell``'s count), and the bar is
        in every agent view and the Manager tab, for an agent that is almost never suspended.
        Guarded (``click_guard``): it appears under a pointer that was aimed at the pane."""
        if shown:
            words = bar_words(agent=self.pane.agent_suspended)
            self.query_one(".suspended-words", Static).update(words)
            if not self.row.query("#suspended-resume"):
                self.row.mount(
                    GuardedButton(
                        "Resume", id="suspended-resume", variant="primary", classes=ACTION_BUTTON
                    )
                )
        self.display = shown
        self.row.display = shown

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
