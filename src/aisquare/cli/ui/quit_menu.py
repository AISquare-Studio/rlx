"""asq's *Quit…* menu (QR1): quit rlx, quit rlx and stop agents, or restart the agents.

The owner: "when i quit rlx i dont get an option to quit tmux and rlx, just rlx with tmux
running ... the quit and restart and all options would be helpful". ``q`` keeps its meaning,
so a hand that knows it still just quits; ``Q`` (and *Quit…* in the command palette) opens
this menu, a deliberate second step:

- *Quit rlx*: what ``q`` does. The agents keep working.
- *Quit rlx and stop agents*: the agents stop and rlx's tmux server ends, then rlx quits. The
  next time rlx opens, each one comes back with its session resumed (``services.quit_choices``;
  :data:`BRING_BACK_WORKER` at the start).
- *Restart agents*: the same stop, and every agent brought back at once on a new tmux server
  whose environment is taken now. rlx stays open.

The two that stop agents ask first, in one line that counts the agents and their projects
(``services.quit_words``, the menu bar's line too), read off the UI thread as the menu opens
(:data:`PLAN_WORKER`). Their work runs in a thread, one at a time and never beside Settings ▸
Fleet's restart, stop, pause or resume of many agents; ``q`` waits for it, as it waits for
those, and :class:`QuitProgress` shows how far it is. Where there is no tmux (Windows, none
installed) rlx runs no agents, and the two are greyed with why. They are greyed too in an app an
agent runs, as they are for people (``quit_choices.people_only_line``), and *Restart agents*
alone in one opened over SSH on a Mac (``quit_choices.no_restart_line``). The functions behind
them refuse there all the same.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import quit_choices, quit_words

if TYPE_CHECKING:
    from collections.abc import Callable

QUIT = "quit"
QUIT_AND_STOP = "quit-and-stop"
RESTART_AGENTS = "restart-agents"

CHOICES: tuple[tuple[str, str, str], ...] = (
    (QUIT, quit_words.QUIT, quit_words.QUIT_ABOUT),
    (QUIT_AND_STOP, quit_words.QUIT_AND_STOP, quit_words.quit_and_stop_about()),
    (RESTART_AGENTS, quit_words.RESTART_AGENTS, quit_words.RESTART_AGENTS_ABOUT),
)
"""Each choice's id, its words and what it does, in the menu's order."""

PLAN_WORKER = "quit-menu-plan"
"""The menu's read of what a stop would stop (``quit_choices.plan``)."""
STOP_WORKER = "quit-stop-agents"
RESTART_WORKER = "quit-restart-agents"
BRING_BACK_WORKER = "quit-bring-back-agents"
WORKER_WORDS: dict[str, str] = {
    STOP_WORKER: "the stop of every agent",
    RESTART_WORKER: "the restart of every agent",
    BRING_BACK_WORKER: "the return of the agents rlx stopped at its last quit",
}
"""The menu's writing workers, in a toast's words: ``q`` waits for each (``FleetApp``)."""

NO_TMUX = f"No tmux here: {PRODUCT_NAME} runs no agents on this machine."


@dataclass(frozen=True)
class QuitChoice:
    """What the menu answered: the choice, and the plan its question counted."""

    choice: str
    plan: quit_choices.Plan | None = None


def state_line(plan: quit_choices.Plan | None) -> str:
    """The menu's line under its title: what runs now, and who waits to come back."""
    if plan is None:
        return "reading the agents…"
    if plan.refused is not None:
        return plan.refused
    if plan.no_tmux is not None:
        return NO_TMUX
    said = (
        f"{quit_words.agents_in_projects(plan.agents, plan.projects)} running."
        if plan.agents
        else "No agent is running."
    )
    if plan.waiting:
        said += (
            f" {quit_words.count_words(len(plan.waiting), 'agent')} stopped at the last quit "
            "come back with a restart."
        )
    if plan.unread:
        said += " Not read: " + "; ".join(plan.unread)
    return said


def _option(words: str, about: str) -> Text:
    """One choice of the menu: its words, and under them what it does (or why it may not)."""
    return Text.assemble((words, "bold"), "\n", (about, "dim"))


class QuitMenu(ModalScreen[QuitChoice | None]):
    """The three ways out, and the one-line question the two that stop agents ask.

    Answers :class:`QuitChoice` (*Quit rlx* at once; the other two at their question's yes),
    ``None`` on Cancel or Escape. Escape on the question goes back to the three."""

    CSS = """
    QuitMenu { align: center middle; }
    QuitMenu #quit-box {
        width: 76; max-width: 94%; height: auto; max-height: 94%; border: heavy $warning;
        background: $surface; padding: 1 2;
    }
    QuitMenu #quit-title { height: auto; text-style: bold; }
    QuitMenu #quit-state { height: auto; color: $text-muted; margin-bottom: 1; }
    QuitMenu #quit-options { height: auto; max-height: 12; border: none; padding: 0; }
    QuitMenu #quit-ask { height: auto; }
    QuitMenu #quit-question { height: auto; text-style: bold; }
    QuitMenu #quit-detail { height: auto; color: $text-muted; margin-top: 1; }
    QuitMenu .quit-buttons { height: auto; margin-top: 1; align: right middle; }
    QuitMenu .quit-buttons Button { margin-left: 2; }
    QuitMenu .quit-buttons Button:focus { color: $button-foreground; text-style: bold reverse; }
    """
    BINDINGS: ClassVar = [("escape", "back_or_cancel", "cancel")]

    def __init__(
        self, plan: Callable[[], quit_choices.Plan] | None = None, *, ask: str | None = None
    ) -> None:
        super().__init__()
        self._read = plan or quit_choices.plan
        self._opens_on = ask
        """The choice made before it opened, whose question it is then all about: no way from
        there to the three. ``None``: the menu."""
        self.plan: quit_choices.Plan | None = None
        self.asking: str | None = None
        """The choice whose question shows, else ``None`` (the three)."""

    def compose(self) -> ComposeResult:
        with Vertical(id="quit-box"):
            words = {choice: said for choice, said, _ in CHOICES}
            title = words.get(self._opens_on or "", f"Quit {PRODUCT_NAME}")
            yield Static(Text(title), id="quit-title")
            yield Static(Text(state_line(None)), id="quit-state")
            yield OptionList(
                *(Option(_option(words, about), id=choice) for choice, words, about in CHOICES),
                id="quit-options",
            )
            with Vertical(id="quit-ask"):
                yield Static(id="quit-question")
                yield Static(id="quit-detail")
                with Horizontal(classes="quit-buttons"):
                    yield GuardedButton("", id="quit-yes", variant="error")
                    yield Button("Back" if self._opens_on is None else "Cancel", id="quit-back")
            with Horizontal(classes="quit-buttons", id="quit-cancel-row"):
                yield Button("Cancel", id="quit-cancel")

    def on_mount(self) -> None:
        self.query_one("#quit-ask").display = False
        options = self.query_one(OptionList)
        options.highlighted = 0
        options.focus()
        if self._opens_on is not None:
            self._ask(self._opens_on)
        self.run_worker(
            self._read,
            name=PLAN_WORKER,
            group=PLAN_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @on(Worker.StateChanged)
    def _plan_read(self, event: Worker.StateChanged) -> None:
        if event.worker.name != PLAN_WORKER:
            return
        event.stop()
        if event.state is WorkerState.SUCCESS and isinstance(
            event.worker.result, quit_choices.Plan
        ):
            self.plan = event.worker.result
        elif event.state is WorkerState.ERROR:
            self.plan = quit_choices.Plan(unread=(f"the fleet: {event.worker.error}",))
        else:
            return
        self.query_one("#quit-state", Static).update(Text(state_line(self.plan)))
        options = self.query_one(OptionList)
        if self.plan.no_tmux is not None or self.plan.refused is not None:
            options.disable_option(QUIT_AND_STOP)
            options.disable_option(RESTART_AGENTS)
        elif self.plan.no_restart is not None:
            options.replace_option_prompt(
                QUIT_AND_STOP,
                _option(quit_words.QUIT_AND_STOP, quit_words.quit_and_stop_about(over_ssh=True)),
            )
            options.replace_option_prompt(
                RESTART_AGENTS, _option(quit_words.RESTART_AGENTS, self.plan.no_restart)
            )
            options.disable_option(RESTART_AGENTS)
        if self.asking is not None:
            self._ask(self.asking)

    @on(OptionList.OptionSelected, "#quit-options")
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        choice = event.option.id or QUIT
        if choice == QUIT:
            self.dismiss(QuitChoice(QUIT, self.plan))
            return
        self._ask(choice)

    def _ask(self, choice: str) -> None:
        """Show ``choice``'s one-line question, its yes greyed until the plan is read (and for
        a restart with nobody to restart)."""
        self.asking = choice
        self.query_one("#quit-options").display = False
        self.query_one("#quit-cancel-row").display = False
        self.query_one("#quit-ask").display = True
        stop = choice == QUIT_AND_STOP
        yes = self.query_one("#quit-yes", GuardedButton)
        yes.label = quit_words.STOP_AND_QUIT_BUTTON if stop else quit_words.RESTART_BUTTON
        yes.variant = "error" if stop else "warning"
        plan = self.plan
        if plan is None:
            question = "reading the agents…"
        elif plan.refused is not None:
            question = plan.refused
        elif plan.no_tmux is not None:
            question = NO_TMUX
        elif plan.no_restart is not None and not stop:
            question = plan.no_restart
        else:
            question = plan.stop_question() if stop else plan.restart_question()
        self.query_one("#quit-question", Static).update(Text(question))
        over_ssh = plan is not None and plan.no_restart is not None
        detail = quit_words.stop_detail(over_ssh=over_ssh) if stop else quit_words.RESTART_DETAIL
        self.query_one("#quit-detail", Static).update(Text(detail))
        yes.disabled = (
            plan is None
            or plan.refused is not None
            or plan.no_tmux is not None
            or (not stop and (plan.no_restart is not None or plan.to_restart[0] == 0))
        )
        (self.query_one("#quit-back", Button) if yes.disabled else yes).focus()
        # A relabelled Button keeps its old width until a layout pass is asked for.
        yes.refresh(layout=True)

    def _back(self) -> None:
        if self._opens_on is not None:
            self.dismiss(None)
            return
        self.asking = None
        self.query_one("#quit-ask").display = False
        self.query_one("#quit-options").display = True
        self.query_one("#quit-cancel-row").display = True
        self.query_one(OptionList).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        pressed = event.button.id
        if pressed == "quit-yes" and self.asking is not None and not event.button.disabled:
            self.dismiss(QuitChoice(self.asking, self.plan))
        elif pressed == "quit-back":
            self._back()
        elif pressed == "quit-cancel":
            self.dismiss(None)

    def action_back_or_cancel(self) -> None:
        if self.asking is not None:
            self._back()
        else:
            self.dismiss(None)


class QuitProgress(ModalScreen[None]):
    """How far a stop or a restart of every agent is, while it runs: each agent takes a few
    seconds, so a big fleet takes a minute and more. Escape hides it and the work goes on; it
    goes by itself when that ends."""

    CSS = """
    QuitProgress { align: center middle; }
    QuitProgress #progress-box {
        width: 60; max-width: 94%; height: auto; border: heavy $warning;
        background: $surface; padding: 1 2;
    }
    QuitProgress #progress-title { height: auto; text-style: bold; }
    QuitProgress #progress-line { height: auto; margin-top: 1; }
    QuitProgress #progress-hint { height: auto; color: $text-muted; margin-top: 1; }
    """
    BINDINGS: ClassVar = [("escape", "hide", "hide")]

    class Step(Message):
        """A step the worker's thread took: posted to the screen, which shows it."""

        def __init__(self, line: str) -> None:
            super().__init__()
            self.line = line

    def __init__(self, title: str, hint: str) -> None:
        super().__init__()
        self._said = title, hint
        self.over = False
        """The work has ended while another screen was on this one: gone once this one shows."""

    def compose(self) -> ComposeResult:
        title, hint = self._said
        with Vertical(id="progress-box"):
            yield Static(Text(title), id="progress-title")
            yield Static(Text("reading the agents…"), id="progress-line")
            yield Static(Text(hint), id="progress-hint")

    def heard(self, step: quit_choices.Progress) -> None:
        """``on_step`` of the stop and the restart, called in their thread."""
        self.post_message(self.Step(step.line()))

    @on(Step)
    def _show_step(self, event: Step) -> None:
        event.stop()
        self.query_one("#progress-line", Static).update(Text(event.line))

    def on_screen_resume(self) -> None:
        if self.over:
            self.dismiss()

    def action_hide(self) -> None:
        self.dismiss()


def _progress_over(app: App[Any]) -> None:
    """The work ended: its :class:`QuitProgress` goes, now or once it is on top again."""
    for screen in app.screen_stack:
        if isinstance(screen, QuitProgress):
            screen.over = True
            if app.screen is screen:
                screen.dismiss()
                return


# --- what the shell does with the answer ---------------------------------------------------------


def busy(app: App[Any]) -> str | None:
    """What would run beside a stop or restart of every agent, in a toast's words, else
    ``None``: one of the menu's own, or Settings ▸ Fleet's restart, stop, pause or resume of
    many agents (``fleet_bulk.BULK_WORKER``). Those hold off for these in turn
    (``fleet_bulk.may_not_start``)."""
    from aisquare.cli.ui.views.fleet_bulk import BULK_WORKER

    words = {**WORKER_WORDS, BULK_WORKER: "a restart, stop, pause or resume of many agents"}
    return next((words[w.name] for w in app.workers if w.name in words and not w.is_finished), None)


def another_works() -> bool:
    """Whether another process stops, restarts or brings back every agent, for a pane it closes
    to say so (``quit_choices.another_works``)."""
    return quit_choices.another_works()


def restart_acts_here() -> bool:
    """Whether *Restart agents* would act at all in this rlx: for people alone, and not over SSH
    on a Mac. *What's new* offers it only then."""
    return quit_choices.people_only_line() is None and quit_choices.no_restart_line() is None


def open_menu(app: App[Any], quit_now: Callable[[], Any], *, ask: str | None = None) -> None:
    """``Q``: the menu, then what was chosen. ``quit_now`` is the shell's own quit (``q``). ``ask``:
    the choice already made elsewhere (*What's new*'s *Restart agents…*): its question alone."""

    def chosen(answer: QuitChoice | None) -> None:
        if answer is None:
            return
        if answer.choice == QUIT:
            app.call_later(quit_now)
        elif answer.choice == QUIT_AND_STOP:
            start_stop(app, answer.plan)
        elif answer.choice == RESTART_AGENTS:
            start_restart(app, answer.plan)

    app.push_screen(QuitMenu(ask=ask), chosen)


def _may_not_run(app: App[Any], why: str | None) -> bool:
    """Whether the stop or restart asked for may not run now: where it refuses (``why``), or
    beside another that writes the fleet. Said in a toast."""
    if why is not None:
        app.notify(why, severity="warning", timeout=8, markup=False)
        return True
    running = busy(app)
    if running is None:
        return False
    app.notify(f"{running} is still running — wait for it first", severity="warning", timeout=6)
    return True


def start_stop(app: App[Any], plan: quit_choices.Plan | None) -> None:
    """*Quit rlx and stop agents*, confirmed: the stop, in a thread; rlx quits once it is
    done (:func:`worker_done`)."""
    if _may_not_run(app, quit_choices.people_only_line()):
        return
    counted = (
        quit_words.agents_in_projects(plan.agents, plan.projects)
        if plan is not None and plan.agents
        else "the agents"
    )
    shown = QuitProgress(f"Stopping {counted}", f"{PRODUCT_NAME} quits once they have stopped.")
    app.push_screen(shown)
    app.run_worker(
        functools.partial(quit_choices.stop_agents, on_step=shown.heard),
        name=STOP_WORKER,
        group=STOP_WORKER,
        thread=True,
        exit_on_error=False,
    )


def start_restart(app: App[Any], plan: quit_choices.Plan | None) -> None:
    """*Restart agents*, confirmed: the stop and the bring-back, in a thread."""
    if _may_not_run(app, quit_choices.people_only_line() or quit_choices.no_restart_line()):
        return
    counted = "the agents" if plan is None else quit_words.agents_in_projects(*plan.to_restart)
    shown = QuitProgress(
        f"Restarting {counted}", f"Escape hides this. {PRODUCT_NAME} says when they are back."
    )
    app.push_screen(shown)
    app.run_worker(
        functools.partial(quit_choices.restart_agents, on_step=shown.heard),
        name=RESTART_WORKER,
        group=RESTART_WORKER,
        thread=True,
        exit_on_error=False,
    )


def start_bring_back(app: App[Any], bring_back: Callable[..., Any]) -> None:
    """At the start (``FleetApp``'s ``bring_back``): the agents a *Quit rlx and stop agents*
    stopped, brought back, in a thread. A toast says how many as it begins, and another what
    came of it (:func:`worker_done`): the sidebar shows each one as it starts."""

    told: list[int] = []

    def heard(step: quit_choices.Progress) -> None:
        if not told:
            told.append(step.total)
            said = quit_words.count_words(step.total, "agent")
            app.notify(f"Bringing back {said}", timeout=6, markup=False)

    app.run_worker(
        functools.partial(bring_back, on_step=heard),
        name=BRING_BACK_WORKER,
        group=BRING_BACK_WORKER,
        thread=True,
        exit_on_error=False,
    )


def quit_line(stopped: quit_choices.Stopped) -> str:
    """What the terminal is told once rlx has quit after *Quit rlx and stop agents*."""
    said = f"{PRODUCT_NAME} quit: " + "; ".join(stopped.lines())
    if stopped.recorded:
        count = len(stopped.recorded)
        said += (
            f"\n{quit_words.count_words(count, 'agent')} come{'s' if count == 1 else ''} back, "
            "resumed, " + quit_words.next_open(over_ssh=quit_choices.no_restart_line() is not None)
        )
    return said


def worker_done(app: App[Any], event: Worker.StateChanged) -> bool:
    """One of the menu's workers ended: said, and for the stop, rlx quits. Whether ``event``
    was one of them."""
    name = event.worker.name
    if name not in WORKER_WORDS:
        return False
    if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
        return True
    _progress_over(app)
    if event.state is WorkerState.ERROR and isinstance(event.worker.error, quit_choices.Refused):
        app.notify(str(event.worker.error), severity="warning", timeout=8, markup=False)
        return True
    if event.state is WorkerState.ERROR:
        app.notify(
            f"{WORKER_WORDS[name]} failed: {event.worker.error}",
            severity="error",
            timeout=10,
            markup=False,
        )
        return True
    if event.state is WorkerState.CANCELLED:
        return True
    result = event.worker.result
    if name == STOP_WORKER and isinstance(result, quit_choices.Stopped):
        app.quit_line = quit_line(result)  # type: ignore[attr-defined]
        app.exit()
    elif name == RESTART_WORKER and isinstance(result, quit_choices.Restarted):
        failed = result.stopped.failed or result.brought.failed or not result.new_server
        app.notify(
            "\n".join(result.lines()),
            title="Restart agents",
            severity="warning" if failed else "information",
            timeout=12,
            markup=False,
        )
    elif name == BRING_BACK_WORKER and isinstance(result, quit_choices.BroughtBack):
        app.notify(
            "\n".join(result.lines() or ["nothing was left to bring back"]),
            title=f"The agents {PRODUCT_NAME} stopped when it quit",
            severity="warning" if result.failed else "information",
            timeout=12,
            markup=False,
        )
    refresh = getattr(app, "refresh_data", None)
    if callable(refresh):
        refresh()
    return True
