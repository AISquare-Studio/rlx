"""Adding a manager to a project, and stopping one that has agents.

Both are a person's decision (no agent opens either), and both only answer what was chosen: the
shell acts. Every name in them is data, appended as text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar, Literal

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, RadioButton, RadioSet, Select, Static, TextArea

from aisquare.cli.ui.managers import ManagerSeat

NAME_MAX = 24
"""The longest name a manager takes: a label, as the sidebar's rows hold it."""

_SMALL_WORDS = frozenset(
    {"the", "and", "for", "with", "from", "our", "all", "new", "get", "make", "fix", "add", "into"}
)


class AddManager(Message):
    """A person asked for another manager in this project."""

    def __init__(self, project_id: str) -> None:
        super().__init__()
        self.project_id = project_id


class ProjectBoardWanted(Message):
    """The link on a manager's board to the project's shared one."""

    def __init__(self, project_id: str) -> None:
        super().__init__()
        self.project_id = project_id


def suggested_name(work: str, taken: Sequence[str] = ()) -> str:
    """A name for a manager from what it works on: its first telling word (``returns and
    refunds`` is ``returns``), told apart from the names in use."""
    words = re.findall(r"[a-z0-9]+", work.lower())
    word = next((w for w in words if len(w) > 2 and w not in _SMALL_WORDS), "")[:NAME_MAX]
    if not word:
        return ""
    name, n = word, 2
    while name in taken:
        name, n = f"{word}-{n}", n + 1
    return name


@dataclass(frozen=True)
class NewManager:
    """What the Add dialog answers."""

    name: str
    work: str
    split_from: str | None = None
    """The manager it is split off from, by id; ``None`` starts it empty."""
    brief: str = ""
    """What it needs to know, for a split; empty, the manager it leaves writes it."""


class AddManagerScreen(ModalScreen[NewManager | None]):
    """A name, what it works on, and how it starts: empty, or split off from a running one."""

    DEFAULT_CSS = """
    AddManagerScreen { align: center middle; }
    AddManagerScreen #add-manager-box { width: 78; max-width: 96%; height: auto; max-height: 96%;
                                        border: heavy $accent; background: $surface;
                                        padding: 0 1; }
    AddManagerScreen #add-manager-head { height: auto; padding: 0 0 1 0; }
    AddManagerScreen #add-manager-fields { height: auto; }
    AddManagerScreen .add-row { height: auto; margin-bottom: 1; }
    AddManagerScreen .add-row > Label { width: 11; color: $text-muted; }
    AddManagerScreen #add-manager-name { width: 1fr; }
    AddManagerScreen TextArea { width: 1fr; height: 2; border: none; padding: 0 1;
                                background: $foreground 10%; }
    AddManagerScreen TextArea:focus { border: none; }
    AddManagerScreen Input { border: none; height: 1; padding: 0 1; background: $foreground 10%; }
    AddManagerScreen Input:focus { border: none; }
    AddManagerScreen RadioSet { layout: horizontal; border: none; padding: 0; width: 42;
                                height: 1; background: transparent; }
    AddManagerScreen RadioSet:focus { border: none; }
    AddManagerScreen RadioButton { width: auto; padding: 0; margin-right: 2;
                                   background: transparent; }
    AddManagerScreen #add-manager-from { width: 1fr; }
    AddManagerScreen #add-manager-from:disabled { visibility: hidden; }
    AddManagerScreen .add-note { height: auto; padding-left: 11; color: $text-muted; }
    AddManagerScreen #add-manager-status { height: auto; color: $text-error; display: none; }
    AddManagerScreen #add-manager-buttons { height: auto; align-horizontal: right;
                                            margin-top: 1; }
    AddManagerScreen #add-manager-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#add-manager-work"

    def __init__(
        self,
        project: str,
        seats: Sequence[ManagerSeat],
        *,
        split_from: str | None = None,
    ) -> None:
        super().__init__()
        self.project_called = project
        self.seats = tuple(seats)
        self._split = split_from
        self._named_by_hand = False

    def compose(self) -> ComposeResult:
        head = Text("Add a manager to ")
        head.append(self.project_called, style="bold")
        head.append("\nIt gets its own board, tasks and agents.", style="dim")
        with Vertical(id="add-manager-box"):
            yield Static(head, id="add-manager-head")
            with VerticalScroll(id="add-manager-fields", can_focus=False):
                with Horizontal(classes="add-row"):
                    yield Label("Works on")
                    yield TextArea(
                        id="add-manager-work", placeholder="what this manager should get done"
                    )
                with Horizontal(classes="add-row"):
                    yield Label("Name")
                    yield Input(
                        id="add-manager-name",
                        max_length=NAME_MAX,
                        placeholder="suggested from the line above",
                    )
                with Horizontal(classes="add-row"):
                    yield Label("Starts")
                    with RadioSet(id="add-manager-start"):
                        yield RadioButton("Empty", value=self._split is None, id="add-empty")
                        yield RadioButton(
                            "Split off from", value=self._split is not None, id="add-split"
                        )
                    yield Select(
                        [(seat.name, seat.id) for seat in self.seats],
                        value=self._split or (self.seats[0].id if self.seats else Select.NULL),
                        allow_blank=not self.seats,
                        compact=True,
                        id="add-manager-from",
                    )
                with Horizontal(classes="add-row", id="add-manager-brief-row"):
                    yield Label("Brief")
                    yield TextArea(id="add-manager-brief")
                yield Static(id="add-manager-note", classes="add-note")
            yield Static(id="add-manager-status")
            with Horizontal(id="add-manager-buttons"):
                yield Button("Add manager", id="add-manager-submit", variant="primary")
                yield Button("Cancel", id="add-manager-cancel")

    def on_mount(self) -> None:
        self._starts()

    @property
    def splitting(self) -> bool:
        return bool(self.query_one("#add-split", RadioButton).value)

    def _source(self) -> ManagerSeat | None:
        chosen = self.query_one("#add-manager-from", Select).value
        return next((seat for seat in self.seats if seat.id == chosen), None)

    def _starts(self) -> None:
        """What the choice of a start asks for and says."""
        split, source = self.splitting, self._source()
        self.query_one("#add-manager-from", Select).disabled = not split
        self.query_one("#add-manager-brief-row").display = split
        note = self.query_one("#add-manager-note", Static)
        if not split or source is None:
            note.update("It reads the project and starts from what you wrote above.")
            return
        brief = self.query_one("#add-manager-brief", TextArea)
        brief.placeholder = f"what it needs to know · empty: {source.name} writes it"
        note.update(
            f"It gets the brief, and a link to {source.name}'s conversation to read if it "
            f"needs more. {source.name} carries on with the rest."
        )

    @on(RadioSet.Changed, "#add-manager-start")
    @on(Select.Changed, "#add-manager-from")
    def _start_changed(self) -> None:
        self._starts()

    @on(TextArea.Changed, "#add-manager-work")
    def _work_changed(self, event: TextArea.Changed) -> None:
        if not self._named_by_hand:
            name = suggested_name(event.text_area.text, [seat.name for seat in self.seats])
            with self.prevent(Input.Changed):
                self.query_one("#add-manager-name", Input).value = name

    @on(Input.Changed, "#add-manager-name")
    def _name_changed(self, event: Input.Changed) -> None:
        self._named_by_hand = bool(event.value.strip())

    @on(Button.Pressed, "#add-manager-submit")
    def _submit(self) -> None:
        name = self.query_one("#add-manager-name", Input).value.strip()
        work = self.query_one("#add-manager-work", TextArea).text.strip()
        why = None
        if not name:
            why = "Give it a name, or say what it works on."
        elif name in {seat.name for seat in self.seats}:
            why = f"There is a manager called {name}."
        if why is not None:
            status = self.query_one("#add-manager-status", Static)
            status.update(Text(why))
            status.display = True
            return
        source = self._source() if self.splitting else None
        self.dismiss(
            NewManager(
                name,
                work,
                split_from=source.id if source is not None else None,
                brief=self.query_one("#add-manager-brief", TextArea).text.strip(),
            )
        )

    @on(Button.Pressed, "#add-manager-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


StopChoice = Literal["wrap-up", "stop-now"]


def counted(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else many or one + 's'}"


class StopManagerScreen(ModalScreen[StopChoice | None]):
    """Stop, on a manager with agents running: *Wrap up*, or *Stop now*."""

    DEFAULT_CSS = """
    StopManagerScreen { align: center middle; }
    StopManagerScreen > Vertical { width: 76; max-width: 96%; height: auto;
                                   border: heavy $accent; background: $surface;
                                   padding: 0 1; }
    StopManagerScreen #stop-manager-head { height: auto; padding: 0 0 1 0; }
    StopManagerScreen .stop-choice { height: auto; margin-bottom: 1; }
    StopManagerScreen .stop-name { width: 11; text-style: bold; }
    StopManagerScreen .stop-means { width: 1fr; height: auto; color: $text-muted; }
    StopManagerScreen #stop-manager-buttons { height: auto; align-horizontal: right; }
    StopManagerScreen #stop-manager-buttons Button { margin-left: 2; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#stop-wrap-up"

    def __init__(self, seat: ManagerSeat, *, agents: int, tasks: int) -> None:
        super().__init__()
        self.seat = seat
        self.agents = agents
        self.tasks = tasks

    def compose(self) -> ComposeResult:
        head = Text("Stop ")
        head.append(self.seat.name, style="bold")
        head.append("?\n")
        head.append(
            f"It has {counted(self.agents, 'agent')} running and "
            f"{counted(self.tasks, 'open task')}. The other managers carry on either way.",
            style="dim",
        )
        with Vertical():
            yield Static(head, id="stop-manager-head")
            with Horizontal(classes="stop-choice"):
                yield Label("Wrap up", classes="stop-name")
                yield Static(
                    "It finishes what it has, then closes its agents, its tasks and its board, "
                    "and quits.",
                    classes="stop-means",
                )
            with Horizontal(classes="stop-choice"):
                yield Label("Stop now", classes="stop-name")
                yield Static(
                    "It and its agents stop now. Their conversations are kept, so you can resume "
                    "them, and its open tasks stay on its board.",
                    classes="stop-means",
                )
            with Horizontal(id="stop-manager-buttons"):
                yield Button("Wrap up", id="stop-wrap-up", variant="primary")
                yield Button("Stop now", id="stop-now", variant="warning")
                yield Button("Cancel", id="stop-manager-cancel")

    @on(Button.Pressed, "#stop-wrap-up")
    def _wrap_up_chosen(self) -> None:
        self.dismiss("wrap-up")

    @on(Button.Pressed, "#stop-now")
    def _stop_now_chosen(self) -> None:
        self.dismiss("stop-now")

    @on(Button.Pressed, "#stop-manager-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)
