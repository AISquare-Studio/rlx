"""Adding a manager to a project, and stopping one that has agents.

Both are a person's decision, and no agent opens either. *Add manager* starts the manager and
closes once it runs, so a refusal is said beside what was typed; Stop only answers what was
chosen. Every name in them is data, appended as text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from itertools import dropwhile
from typing import Any, ClassVar, Literal

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Label, RadioButton, RadioSet, Select, Static, TextArea
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import names
from aisquare.cli.ui.busy_hold import offer_spawn_anyway
from aisquare.cli.ui.managers import ManagerSeat
from aisquare.cli.ui.project_code import ask_and_press_again
from aisquare.services import fleet as fleet_service
from aisquare.services import managers as managers_service

ADD_VIA = "rlx app: Add manager"
"""Which button a person's press here is logged as."""

ADD_WORKER = "add-manager"

NAME_MAX = 24
"""The longest name a manager takes: a label, as the sidebar's rows hold it."""

_SMALL_WORDS = frozenset(
    {"the", "and", "for", "with", "from", "our", "all", "new", "get", "make", "fix", "add", "into"}
)


_FIRST_VERBS = frozenset(
    {"write", "rewrite", "build", "rebuild", "create", "update", "improve", "implement", "finish"}
    | {"clean", "tidy", "speed", "keep", "take", "run", "ship", "handle", "prepare", "maintain"}
    | {"move", "remove", "replace", "refactor", "migrate", "investigate", "look", "check"}
    | {"work", "help", "go", "going", "through", "after", "over", "care", "want", "need", "should"}
    | {"please", "can", "you", "let", "are"}
)
"""What a sentence that asks for something starts with, before what it is about. No word that
names work as often as it asks for it: ``release``, ``design``, ``test``."""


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


class CarryOn(Message):
    """A person took a manager's wrap-up back: it goes on as before."""

    def __init__(self, project_id: str, manager: str) -> None:
        super().__init__()
        self.project_id = project_id
        self.manager = manager


class StopGone(Message):
    """*Stop now* on the line of a manager that is gone while its agents run on."""

    def __init__(self, project_id: str, manager: str) -> None:
        super().__init__()
        self.project_id = project_id
        self.manager = manager


class StartAgain(Message):
    """*Start again* on the line of a manager that has stopped."""

    def __init__(self, project_id: str, manager: str) -> None:
        super().__init__()
        self.project_id = project_id
        self.manager = manager


class ManagerBoardWanted(Message):
    """*Board* on the line of a manager that is not running."""

    def __init__(self, project_id: str, manager: str) -> None:
        super().__init__()
        self.project_id = project_id
        self.manager = manager


def cannot_write(name: str) -> str:
    """Why a manager split off from ``name`` needs a brief of the person's."""
    return f"{name} is not running and cannot write a brief"


def suggested_name(work: str, taken: Sequence[str] = ()) -> str:
    """A name for a manager from what it works on: its first telling word (``returns and
    refunds`` is ``returns``), told apart from the names in use. What it is asked to do comes
    after what that is about (``Write the docs`` is ``docs``). Never one that means something
    else to rlx (``managers.name_refusal``)."""
    words = [w[:NAME_MAX] for w in re.findall(r"[a-z0-9]+", work.lower()) if len(w) > 2]
    telling = [w for w in words if w not in _SMALL_WORDS]
    about = [*dropwhile(_FIRST_VERBS.__contains__, telling), *telling]
    word = next((w for w in about if managers_service.name_refusal(w) is None), "")
    if not word:
        return ""
    name, n = word, 2
    while name in taken:
        name, n = f"{word}-{n}", n + 1
    return name


@dataclass(frozen=True)
class NewManager:
    """What the Add dialog asks for."""

    name: str
    work: str
    split_from: str | None = None
    """The manager it is split off from, by id; ``None`` starts it empty."""
    brief: str = ""
    """What it needs to know, for a split; empty, the manager it leaves writes it."""


Add = Callable[[NewManager, fleet_service.PersonsPress], fleet_service.SpawnReceipt]
"""Starts the manager asked for, off the UI thread; a ``FleetError`` is the reason it could not."""


class AddManagerScreen(ModalScreen[fleet_service.SpawnReceipt | None]):
    """A name, what it works on, and how it starts: empty, or, with ``splits``, split off from a
    running one. It answers the receipt of the manager it started."""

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
    AddManagerScreen #add-manager-status.-doing { color: $text-muted; }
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
        add: Add,
        *,
        splits: bool = False,
        split_from: str | None = None,
        down: Collection[str] = (),
    ) -> None:
        super().__init__()
        self.project_called = project
        self.seats = tuple(seats)
        self.down = frozenset(down)
        """Those that are not running, by id: such a one can be split off from, its
        conversation being kept, and cannot write the brief."""
        self._add = add
        self._splits = splits and bool(self.seats)
        self._split = split_from
        running = [seat.id for seat in self.seats if seat.id not in self.down]
        first = [*running, *(seat.id for seat in self.seats)]
        self._first = first[0] if first else None
        """The one that *Split off from* opens on: one that runs, where any does."""
        self._named_by_hand = False
        self._adding = False
        self._asked: NewManager
        self._was_on: Widget | None = None
        self._answer: tuple[Worker[Any], WorkerState] | None = None
        """What the start answered while another screen was on top: ``dismiss`` closes the top
        one, so it waits (as the Spawn dialog's does)."""

    def compose(self) -> ComposeResult:
        manager = names.said("manager")
        head = Text(f"Add {names.a('manager')} to ")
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
                with Horizontal(classes="add-row", id="add-manager-start-row") as row:
                    row.display = self._splits
                    yield Label("Starts")
                    with RadioSet(id="add-manager-start"):
                        yield RadioButton("Empty", value=self._split is None, id="add-empty")
                        yield RadioButton(
                            "Split off from", value=self._split is not None, id="add-split"
                        )
                    yield Select(
                        [(names.labelled(seat.name, "manager"), seat.id) for seat in self.seats],
                        value=self._split or self._first or Select.NULL,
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
                yield Button(f"Add {manager}", id="add-manager-submit", variant="primary")
                yield Button("Cancel", id="add-manager-cancel")

    def on_mount(self) -> None:
        self._starts()

    @property
    def splitting(self) -> bool:
        return self._splits and bool(self.query_one("#add-split", RadioButton).value)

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
        called = names.labelled(source.name, "manager")
        if source.id in self.down:
            brief.placeholder = "what it needs to know"
            note.update(
                f"{cannot_write(called)}. The new manager gets yours, and a link "
                f"to {called}'s conversation to read if it needs more."
            )
            return
        brief.placeholder = f"what it needs to know · empty: {called} writes it"
        note.update(
            f"It gets the brief, and a link to {called}'s conversation to read if it "
            f"needs more. {called} carries on with the rest."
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
        if self._adding:
            return
        name = self.query_one("#add-manager-name", Input).value.strip()
        work = self.query_one("#add-manager-work", TextArea).text.strip()
        why = None
        if not name:
            why = "Give it a name, or say what it works on."
        elif (
            down := next((s for s in self.seats if s.name == name and s.ended), None)
        ) is not None:
            how = "is lost" if down.lost else "has ended" if down.gone else "has stopped"
            why = f"{name} {how}. Start again is on its line on the project board."
        elif name in {seat.name for seat in self.seats}:
            why = f"There is a manager called {name}."
        elif not work:
            why = "Say what it works on: it starts from that."
        if why is not None:
            self._say(why)
            return
        source = self._source() if self.splitting else None
        brief = self.query_one("#add-manager-brief", TextArea)
        if source is not None and source.id in self.down and not brief.text.strip():
            called = names.labelled(source.name, "manager")
            self._say(f"{cannot_write(called)}: write what {name} needs to know.")
            brief.focus()
            return
        new = NewManager(
            name,
            work,
            split_from=source.id if source is not None else None,
            brief=brief.text.strip(),
        )
        self._start(new, fleet_service.PersonsPress(via=ADD_VIA))

    def _say(self, words: str | None, *, wrong: bool = True) -> None:
        status = self.query_one("#add-manager-status", Static)
        status.update(Text(words or ""))
        status.set_class(not wrong, "-doing")
        status.display = words is not None

    def _start(self, new: NewManager, press: fleet_service.PersonsPress) -> None:
        self._starting(True)
        self._say(f"starting {new.name} …", wrong=False)
        self._asked = new
        self.run_worker(
            lambda: self._add(new, press),
            name=ADD_WORKER,
            group=ADD_WORKER,
            thread=True,
            exit_on_error=False,  # a FleetError is an answer to show, not a crash
        )

    def _starting(self, running: bool) -> None:
        self._adding = running
        if running:
            self._was_on = self.focused
        for button in self.query("#add-manager-buttons Button").results(Button):
            button.disabled = running
        self.query_one("#add-manager-fields").disabled = running
        if not running and self._was_on is not None:
            self._was_on.focus()  # what is disabled loses it, and Tab had nowhere to go on from

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name == ADD_WORKER:
            self._answered(event.worker, event.state)

    def _answered(self, worker: Worker[Any], state: WorkerState) -> None:
        if state not in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            return
        if not self.is_active:
            self._answer = (worker, state)
            return
        if state is WorkerState.SUCCESS:
            self.dismiss(worker.result)
            return
        self._starting(False)
        error, new = worker.error, self._asked
        if isinstance(error, fleet_service.BusyHeld):
            self._say(None)
            offer_spawn_anyway(
                self.app,
                error,
                f"{new.name} was not added.",
                ADD_VIA,
                lambda press: self._start(new, press),
            )
        elif isinstance(error, fleet_service.ProjectAsked):
            self._say(None)
            ask_and_press_again(self.app, error, lambda press: self._start(new, press))
        elif isinstance(error, fleet_service.FleetError):
            self._say(str(error))
        elif error is not None:
            self._say(f"{type(error).__name__}: {error}")
        else:
            self._say(None)

    def on_screen_resume(self) -> None:
        answer, self._answer = self._answer, None
        if answer is not None:
            self.call_next(self._answered, *answer)

    @on(Button.Pressed, "#add-manager-cancel")
    def action_cancel(self) -> None:
        if not self._adding:  # it starts either way: the dialog closes when it has
            self.dismiss(None)


StopChoice = Literal["wrap-up", "stop-now"]


def counted(count: int, one: str) -> str:
    return f"{count or 'no'} {one}{'s' if count > 1 else ''}"


class StopManagerScreen(ModalScreen[StopChoice | None]):
    """Stop, on a manager with agents running or open tasks: *Wrap up*, or *Stop now*; for one
    that wraps up already, or has stopped and left its agents running, *Stop now* alone."""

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
    AUTO_FOCUS = "#stop-wrap-up, #stop-manager-cancel"

    def __init__(self, called: str, leaves: fleet_service.Leaves, waits: str = "") -> None:
        super().__init__()
        self.called = called
        self.waits = waits
        self.agents = len(leaves.agents)
        self.tasks = leaves.tasks
        self.wrapping = leaves.wrapping and not leaves.stopped
        self.stopped = leaves.stopped

    def _stands(self) -> str:
        """How it is with the manager, after what it has."""
        if self.stopped:
            return "The manager itself is gone."
        if not self.wrapping:
            return "The other managers carry on either way."
        waits = f" It {self.waits}." if self.waits else ""
        return f"It is wrapping up, and quits by itself when it has finished.{waits}"

    def _stop_now_means(self) -> str:
        kept = "stop now. Their conversations are kept, so you can resume them"
        means = "It stops now. Its conversation is kept, so you can resume it"
        if self.agents:
            means = f"Its agents {kept}" if self.stopped else f"It and its agents {kept}"
        return means + (", and its open tasks stay on its board." if self.tasks else ".")

    def compose(self) -> ComposeResult:
        head = Text("Stop ")
        head.append(self.called, style="bold")
        head.append("?\n")
        head.append(
            f"It has {counted(self.agents, 'agent')} running and "
            f"{counted(self.tasks, 'open task')}. {self._stands()}",
            style="dim",
        )
        may_wrap_up = not (self.wrapping or self.stopped)
        with Vertical():
            yield Static(head, id="stop-manager-head")
            with Horizontal(classes="stop-choice") as wrap_up:
                wrap_up.display = may_wrap_up
                yield Label("Wrap up", classes="stop-name")
                yield Static(
                    "It finishes what it has, then closes its agents, its tasks and its board, "
                    "and quits.",
                    classes="stop-means",
                )
            with Horizontal(classes="stop-choice"):
                yield Label("Stop now", classes="stop-name")
                yield Static(self._stop_now_means(), classes="stop-means")
            with Horizontal(id="stop-manager-buttons"):
                if may_wrap_up:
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
