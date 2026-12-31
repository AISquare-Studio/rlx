"""A project's own code, asked about in the app: the question and the answers there are.

An agent such as opencode runs what a project's settings name and asks nobody, so rlx does
(``services.project_trust``). A person's press of any button that starts an agent opens
:class:`ProjectCodeScreen` once a project (:func:`ask_and_press_again`), before anything starts or
stops; its answer is a person's press.
:class:`ProjectAnswersScreen`, from Settings ▸ Experimental, lists the projects answered
for and takes an answer back: that agent's next start there goes without the code, and a person
is asked again.

Every name shown is the project's own, so it is shown as one plain line (:func:`named`).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

from rich.cells import cell_len, chop_cells, set_cell_size
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Label, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.trust_notice import ProjectTrusted
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import ProjectPart
from aisquare.services import fleet as fleet_service
from aisquare.services import project_trust

NAME_CELLS = 40
LINE_CELLS = 64
"""The widest a project's own words are shown: a name, and it with what it is on one line."""
WHAT_CELLS = 600
"""How much is shown of what one thing is, over as many lines as it takes: a command is there to
be read whole."""
KEY_CELLS = 38
"""The widest an answered project's folder is shown beside its answer and *Take back*."""
NOTHING_YET = "No project yet. rlx asks when you start an agent in one that brings code of its own."
TAKE_BACK_WORKER = "project-answer-back"


def shown(text: str, cells: int) -> str:
    """``text`` of a project as one line of at most ``cells``, cut at its end."""
    line = project_trust.one_line(text)
    return line if cell_len(line) <= cells else f"{set_cell_size(line, cells - 1).rstrip()}…"


def named(text: str, cells: int) -> str:
    """A name or a path as one line of at most ``cells``, cut in its middle: a path's last part
    says which it is."""
    line = project_trust.one_line(text)
    if cell_len(line) <= cells:
        return line
    start = set_cell_size(line, cells // 3).rstrip()
    end = line
    while cell_len(end) > cells - 1 - cell_len(start):
        end = end[1:]
    return f"{start}…{end}"


def listed(parts: tuple[ProjectPart, ...]) -> Text:
    """What a project brings: each one's name and what it is, on a line, or what it is under its
    name where that is longer."""
    names = [named(part.name, NAME_CELLS) for part in parts]
    whats = [shown(part.what, WHAT_CELLS) for part in parts]
    width = max(map(cell_len, names), default=0)
    lines: list[Text] = []
    for name, what in zip(names, whats, strict=True):
        if width + 5 + cell_len(what) <= LINE_CELLS:
            lines.append(Text.assemble("  ", (set_cell_size(name, width), "bold"), f"   {what}"))
            continue
        lines.append(Text.assemble("  ", (name, "bold")))
        lines += [Text(f"      {row}") for row in chop_cells(what, LINE_CELLS - 6)]
    return Text("\n").join(lines)


_BOX = """
{0} {{ align: center middle; }}
{0} > Vertical {{ width: 72; max-width: 92%; height: auto; max-height: 96%;
                  border: heavy $accent; background: $surface; padding: 0 1; }}
{0} .project-code-words {{ height: auto; padding: 1 0; }}
{0} .project-code-list {{ height: auto; max-height: 8; }}
{0} .project-code-list > Static {{ height: auto; }}
{0} .project-code-buttons {{ height: auto; align-horizontal: right; padding-bottom: 1; }}
{0} .project-code-buttons Button {{ margin-left: 2; min-width: 10; }}
"""


class ProjectCodeScreen(ModalScreen[bool | None]):
    """May the agent run what this project brings? ``True`` at *Trust this project*, ``False`` at
    *Start without it*, ``None`` at Cancel or Escape, which starts and keeps nothing. *Start
    without it* has the focus: Enter runs none of the project's code."""

    # A notice with a button waits: it would lie over what each part runs.
    DEFAULT_CSS = (
        _BOX.format("ProjectCodeScreen") + "\nProjectCodeScreen AskToast { display: none; }\n"
    )
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#project-code-without"

    def __init__(self, question: project_trust.Question) -> None:
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        label, parts = get_adapter(self.question.agent).label, self.question.parts
        runs = any(part.runs for part in parts)
        what, does = ("code", "runs it") if runs else ("settings", "follows them")
        it = "it" if runs else "them"
        with Vertical():
            yield Static(
                Text.assemble(
                    (f"This project brings {what} of its own", "bold"),
                    f"\n\n{label} {does} in every agent you start here:",
                ),
                classes="project-code-words",
            )
            with VerticalScroll(classes="project-code-list"):
                yield Static(listed(parts), id="project-code-parts")
            yield Static(
                Text(
                    f"Trust {it} only if you know who wrote {it}. A yes also covers what the "
                    f"project brings later. rlx keeps your answer, and you can change it in "
                    f"Settings. Without {it} the agent starts all the same."
                ),
                classes="project-code-words",
            )
            with Horizontal(classes="project-code-buttons"):
                yield Button(f"Start without {it}", id="project-code-without", variant="primary")
                yield Button("Trust this project", id="project-code-trust")
                yield Button("Cancel", id="project-code-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        said = {"project-code-without": False, "project-code-trust": True}
        self.dismiss(said.get(event.button.id or ""))

    def action_cancel(self) -> None:
        self.dismiss(None)


def ask_and_press_again(
    app: App[Any],
    asked: fleet_service.ProjectAsked,
    press_again: Callable[[fleet_service.PersonsPress], object],
    *,
    cancelled: Callable[[], object] | None = None,
) -> None:
    """Put ``asked``'s question to the person, and make the press that met it again
    (``press_again``) with what they said, which the start keeps first. *Cancel* starts, stops
    and keeps nothing (``cancelled``)."""

    def _project_code_answered(yes: bool | None) -> None:
        if yes:
            app.post_message(ProjectTrusted(asked.question.agent, asked.question.key))
        if yes is not None:
            press_again(replace(asked.press, said=(asked.question, yes)))
        elif cancelled is not None:
            cancelled()

    app.push_screen(ProjectCodeScreen(asked.question), _project_code_answered)


class ProjectAnswersScreen(ModalScreen[None]):
    """The projects a person answered for, each with the button that takes the answer back."""

    DEFAULT_CSS = (
        _BOX.format("ProjectAnswersScreen")
        + """
    ProjectAnswersScreen .project-answer { height: 1; }
    ProjectAnswersScreen .project-answer > Label { width: 1fr; height: 1; text-wrap: nowrap;
                                                   text-overflow: ellipsis; }
    ProjectAnswersScreen .project-answer > .project-answer-said { width: 15; }
    ProjectAnswersScreen .project-answer > Button { width: 13; min-width: 0; }
    """
    )
    BINDINGS: ClassVar = [Binding("escape", "close", "close")]
    AUTO_FOCUS = "#project-answers-close"

    def __init__(self, agent: str) -> None:
        super().__init__()
        self.agent = agent
        self._keys: list[str] = []

    def compose(self) -> ComposeResult:
        label = get_adapter(self.agent).label
        with Vertical():
            yield Static(
                Text.assemble(
                    ("Projects that bring code of their own", "bold"),
                    f"\n\nTake an answer back and {label}'s next agent there starts without that "
                    "code. rlx asks you again when you start one. An agent at work may keep what "
                    "it started with until it restarts.",
                ),
                classes="project-code-words",
            )
            yield VerticalScroll(id="project-answers", classes="project-code-list")
            yield Static(id="project-answers-status", classes="project-code-words")
            with Horizontal(classes="project-code-buttons"):
                yield Button("Close", id="project-answers-close")

    async def on_mount(self) -> None:
        await self._show()

    async def _show(self) -> None:
        from aisquare.cli.ui.sidebar import short_path  # its Accounts page imports this module

        found = project_trust.answers(self.agent)
        self._keys = list(found)
        rows: list[Widget] = [
            Horizontal(
                Label(Text(named(short_path(Path(key)), KEY_CELLS))),
                Label("trusted" if yes else "starts without", classes="project-answer-said"),
                Button("Take back", id=f"project-answer-{at}", compact=True),
                classes="project-answer",
            )
            for at, (key, yes) in enumerate(found.items())
        ]
        for row, key in zip(rows, found, strict=True):
            row.tooltip = Text(project_trust.one_line(key))
        holder = self.query_one("#project-answers", VerticalScroll)
        async with self.batch():
            await holder.remove_children()
            await holder.mount(*(rows or [Static(Text(NOTHING_YET, style="dim"))]))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "project-answers-close":
            self.dismiss(None)
            return
        key = self._keys[int((event.button.id or "").rpartition("-")[2])]
        for button in self.query(".project-answer Button").results(Button):
            button.disabled = True  # one at a time: the rows are drawn anew after it
        agent = self.agent
        self.run_worker(
            lambda: project_trust.take_back(agent, key),
            name=TAKE_BACK_WORKER,
            group=TAKE_BACK_WORKER,
            thread=True,
            exit_on_error=False,  # a record that cannot be written is said here
        )

    async def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name != TAKE_BACK_WORKER or event.state not in (
            WorkerState.SUCCESS,
            WorkerState.ERROR,
        ):
            return
        error = event.worker.error
        said = f"it was not taken back everywhere: {error}" if error is not None else ""
        self.query_one("#project-answers-status", Static).update(Text(said, style="bold red"))
        await self._show()
        self.query_one("#project-answers-close", Button).focus()

    def action_close(self) -> None:
        self.dismiss(None)
