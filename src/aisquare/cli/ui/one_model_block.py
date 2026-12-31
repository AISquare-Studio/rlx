"""One model and effort for every agent, on the Accounts page (UM1): a row for each kind of
agent with an account signed in, its tick, its model and its effort, and what its agents run.

What it sets is ``[agents.one_model.<agent>]`` (``settings.set_one_model``), saved as it is
changed, with the page's Undo; what it says, and what the choice does, is
``services.one_model``'s. No running agent is switched for ``one_model.UNDO_SECONDS`` after a
change; then the agents that wait already are looked for at once, not at the next tick.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import replace
from typing import Any, ClassVar

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Checkbox, Input, Select, Static
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import names
from aisquare.cli.ui.save_model import page_of
from aisquare.cli.ui.terminal import InPlaceField
from aisquare.cli.ui.theme import OutlinedCheckbox
from aisquare.cli.ui.ticks import while_running
from aisquare.core.config import Key
from aisquare.services import one_model
from aisquare.services import settings as settings_service

ROWS_WORKER = "accounts-one-model"
"""Reads the rows (``one_model.read_rows``), off the UI thread, and once a change can no longer
be undone, has the agents that wait already switched (``one_model.switch_waiting``)."""

LABEL = "One model for every agent"
UNTICKED = "  unticked: each role uses its own model"
"""Beside the title of several rows, while one of them is unticked."""
ANOTHER_LABEL = "Another model…"
ANOTHER = "\N{HORIZONTAL ELLIPSIS}"
"""The list's last entry: type a model's name."""
AGAIN = "Try again"
DEFAULT_EFFORT_LABEL = "model's default effort"
DEFAULT_EFFORT = ""
ONE_WIDTH, MANY_WIDTH = 82, 69
"""What a row takes in one line, alone and with others over and under it. On a page narrower
than that its two lists stand in a line of their own."""
LOOK_SECONDS = 5.0
"""How often the lines are read again while the page is on screen and a row is ticked."""


class ModelField(InPlaceField, Input):
    """*Another model…*: a model's name, typed where the list was. Enter keeps it, and so does
    leaving the field; Esc, or nothing typed, goes back to the list as it was."""

    BINDINGS: ClassVar = [Binding("escape", "leave_it", "cancel", show=False)]

    def action_leave_it(self) -> None:
        row = self._row()
        if row is not None:
            row.name_typed(None)

    def on_blur(self) -> None:
        row = self._row()
        if row is not None and self.is_attached and not self._pruning:
            row.name_typed(self.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        row = self._row()
        if row is not None:
            row.name_typed(self.value)

    def _row(self) -> OneModelRow | None:
        return next((node for node in self.ancestors if isinstance(node, OneModelRow)), None)


class AgainButton(Button):
    """*Try again*: has one account that could not run the choice asked for it once more, and no
    other."""

    def __init__(self, slot: int, label: str) -> None:
        super().__init__(Text(label), compact=True)
        self.slot = slot


class OneModelRow(Vertical):
    """One kind of agent: its tick, model and effort in a line, and what they do under it."""

    def __init__(self, row: one_model.Row, *, many: bool) -> None:
        super().__init__(id=f"one-model-{row.agent}")
        self.row, self.many = row, many

    def compose(self) -> ComposeResult:
        row = self.row
        with Horizontal(classes="one-model-line"):
            yield OutlinedCheckbox(row.label if self.many else LABEL, row.on, compact=True)
            with Horizontal(classes="one-model-picks"):
                yield Select(
                    self._models(row),
                    value=row.model,
                    allow_blank=False,
                    compact=True,
                    classes="one-model-model",
                )
                yield Select(
                    self._efforts(row),
                    value=row.effort or DEFAULT_EFFORT,
                    allow_blank=False,
                    compact=True,
                    classes="one-model-effort",
                )
        yield Static(Text(row.line), classes="one-model-said")
        yield Vertical(*self._again_buttons(row), classes="one-model-again")

    def on_mount(self) -> None:
        self._dress()

    @staticmethod
    def _models(row: one_model.Row) -> list[tuple[str, str]]:
        return [*((label, name) for name, label in row.models), (ANOTHER_LABEL, ANOTHER)]

    @staticmethod
    def _efforts(row: one_model.Row) -> list[tuple[str, str]]:
        return [(DEFAULT_EFFORT_LABEL, DEFAULT_EFFORT), *((f"{e} effort", e) for e in row.efforts)]

    @staticmethod
    def _again_buttons(row: one_model.Row) -> list[AgainButton]:
        """One for each account that may be tried again, named where there are several."""
        one = len(row.again) == 1
        return [
            AgainButton(slot, AGAIN if one else f"{AGAIN} on {name}") for slot, name in row.again
        ]

    def _show_again(self, row: one_model.Row) -> None:
        """The buttons as ``row`` has them. One that goes with the focus on it leaves that on the
        tick, so that the next key is still the row's."""
        held = self.query_one(".one-model-again", Vertical)
        if any(button.has_focus for button in held.query(AgainButton)):
            self.query_one(Checkbox).focus()
        held.remove_children()
        held.mount(*self._again_buttons(row))

    def show_row(self, row: one_model.Row) -> None:
        """``row`` as it was read now. Set here, no change is saved."""
        before, self.row = self.row, row
        if not self.is_mounted:
            return
        model = self.query_one(".one-model-model", Select)
        effort = self.query_one(".one-model-effort", Select)
        box = self.query_one(Checkbox)
        with self.prevent(Select.Changed, Checkbox.Changed):
            if row.models != before.models:
                model.set_options(self._models(row))
            if model.value != row.model:
                model.value = row.model
            if row.efforts != before.efforts:
                effort.set_options(self._efforts(row))
            if effort.value != (row.effort or DEFAULT_EFFORT):
                effort.value = row.effort or DEFAULT_EFFORT
            if box.value != row.on:
                box.value = row.on
        self.query_one(".one-model-said", Static).update(Text(row.line))
        if row.again != before.again:
            self._show_again(row)
        self._dress()

    def _dress(self) -> None:
        self.set_class(not self.row.on, "-off")
        self.query_one(".one-model-effort").display = bool(self.row.efforts)
        self.query_one(".one-model-said").display = self.row.on or not self.many
        self.query_one(".one-model-again").display = bool(self.row.again)

    # --- a change ----------------------------------------------------------------------------

    @on(Checkbox.Changed)
    def _choice_ticked(self, event: Checkbox.Changed) -> None:
        event.stop()
        self._choice_changed(on=event.value)

    @on(Select.Changed)
    def _choice_picked(self, event: Select.Changed) -> None:
        event.stop()
        if event.select.has_class("one-model-effort"):
            self._choice_changed(effort=str(event.value) or None)
        elif event.value == ANOTHER:
            self._type_a_name()
        else:
            self._choice_changed(model=str(event.value))

    @on(Button.Pressed)
    def _again_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        block = next((node for node in self.ancestors if isinstance(node, OneModelBlock)), None)
        if block is not None and isinstance(event.button, AgainButton):
            block.try_again(self.row, event.button.slot)

    def _type_a_name(self) -> None:
        """A field where the list was, for a model the list does not name."""
        select = self.query_one(".one-model-model", Select)
        with select.prevent(Select.Changed):
            select.value = self.row.model
        if self.query(ModelField):
            return
        select.display = False
        field = ModelField(
            placeholder="a model's name", compact=True, max_length=one_model.NAME_MAX
        )
        self.query_one(".one-model-picks").mount(field, after=select)
        field.focus()

    def name_typed(self, name: str | None) -> None:
        """The field was left with ``name``; ``None``: by Esc. A name that is none stays in it,
        to correct."""
        found = self.query(ModelField)
        if not found:
            return
        field, select = found.first(), self.query_one(".one-model-model", Select)
        page = page_of(self)
        if name is not None and name.strip():
            try:
                named = one_model.clean_name(name)
            except ValueError as exc:
                if page is not None:
                    page._app.notify(str(exc), severity="warning", timeout=8, markup=False)
                return
        else:
            named = None
        held = field.has_focus
        field.remove()
        select.display = True
        if held:
            select.focus()
        if named is not None:
            self._choice_changed(model=named)

    def _choice_changed(self, **change: Any) -> None:
        """One control's change, saved at once with Undo. One already so writes nothing."""
        now = replace(self.row, **change)
        if now == self.row:
            return
        block = next((node for node in self.ancestors if isinstance(node, OneModelBlock)), None)
        if block is not None:
            block.save_choice(self.row, on=now.on, model=now.model, effort=now.effort)


class OneModelBlock(Vertical):
    """The rows, one for each kind of agent with an account signed in; nothing with none."""

    DEFAULT_CSS = """
    OneModelBlock { height: auto; }
    OneModelBlock.-shown { margin-top: 1; }
    OneModelBlock OneModelRow { height: auto; }
    OneModelBlock .one-model-line { height: 1; }
    OneModelBlock .one-model-picks { height: 1; }
    OneModelBlock.-narrow .one-model-line { layout: vertical; height: 2; }
    OneModelBlock.-narrow .one-model-picks { padding-left: 3; }
    OneModelBlock.-narrow Select, OneModelBlock.-narrow ModelField { width: 1fr; }
    OneModelBlock.-narrow Select.one-model-effort { width: 1fr; }
    OneModelBlock OutlinedCheckbox { width: 30; }
    OneModelBlock.-many OutlinedCheckbox { width: 17; }
    OneModelBlock Select, OneModelBlock ModelField { width: 25; margin-left: 1; }
    OneModelBlock Select.one-model-effort { width: 25; }
    OneModelBlock Select SelectCurrent, OneModelBlock ModelField {
        background-tint: $foreground 7%;
    }
    OneModelBlock Select:focus SelectCurrent, OneModelBlock ModelField:focus {
        background-tint: $foreground 15%;
    }
    OneModelBlock .-off Select > SelectCurrent Static#label { color: $text-disabled; }
    OneModelBlock .-off Select > SelectCurrent .arrow { color: $text-disabled; }
    OneModelBlock .one-model-said { height: auto; color: $text-muted; padding-left: 4; }
    OneModelBlock #one-model-apart { height: auto; color: $text-muted; padding-left: 4; }
    OneModelBlock .one-model-again { height: auto; padding-left: 4; }
    OneModelBlock AgainButton {
        min-width: 0; max-width: 100%; text-wrap: nowrap; text-overflow: ellipsis;
    }
    """

    def __init__(self) -> None:
        super().__init__(id="one-model")
        self.kinds: tuple[str, ...] = ()
        """The agents with an account signed in, by adapter id, in the page's order."""
        self.watched = False
        """Whether the page is on screen: its lines are read again only then."""
        self._rows: tuple[one_model.Row, ...] = ()

    def on_mount(self) -> None:
        self.set_interval(LOOK_SECONDS, self._again)
        names.follow(self, self.read_rows_again)  # its lines name agents as their rows do

    def on_show(self, event: events.Show) -> None:
        self.read_rows_again()

    def on_resize(self, event: events.Resize) -> None:
        self._fit()

    def _fit(self) -> None:
        needs = MANY_WIDTH if len(self._rows) > 1 else ONE_WIDTH
        self.set_class(0 < self.size.width < needs, "-narrow")

    @while_running
    def _again(self) -> None:
        if self.watched and any(row.on for row in self._rows):
            self.read_rows_again()

    def read_rows_again(self, kinds: Sequence[str] | None = None, *, switch: bool = False) -> None:
        """Read the rows again, for ``kinds`` where the page says which are signed in now;
        ``switch``: and have the agents that wait already switched."""
        if kinds is not None:
            self.kinds = tuple(kinds)
        if not self.is_mounted:
            return
        asked = self.kinds

        def rows_now() -> tuple[one_model.Row, ...]:
            if switch:
                one_model.switch_waiting()
            return one_model.read_rows(asked, called=names.shown_as)

        self.run_worker(
            rows_now,
            name=ROWS_WORKER,
            group=f"{ROWS_WORKER}-switch" if switch else ROWS_WORKER,
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    @while_running
    def _switch_now(self) -> None:
        self.read_rows_again(switch=True)

    async def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name != ROWS_WORKER:
            return
        event.stop()
        if event.state is WorkerState.SUCCESS and isinstance(event.worker.result, tuple):
            await self.show_rows(event.worker.result)

    async def show_rows(self, rows: tuple[one_model.Row, ...]) -> None:
        """``rows`` drawn: each in place while they are of the same agents. Of others, the old
        ones are gone before the new are put up: an agent in both has one row, by its id."""
        before, self._rows = self._rows, rows
        self.set_class(bool(rows), "-shown")
        self._fit()
        if [row.agent for row in rows] != [row.agent for row in before]:
            many = len(rows) > 1
            self.set_class(many, "-many")
            await self.remove_children()
            head = [Static(self._title(rows), id="one-model-title")] if many else []
            shown = (OneModelRow(row, many=many) for row in rows)
            await self.mount(*head, *shown, Static(id="one-model-apart", markup=False))
        else:
            for row in rows:
                self.query_one(f"#one-model-{row.agent}", OneModelRow).show_row(row)
            for title in self.query("#one-model-title").results(Static):
                title.update(self._title(rows))
        apart = one_model.keep_their_own(self.kinds) if any(row.on for row in rows) else None
        for line in self.query("#one-model-apart").results(Static):
            line.update(apart or "")
            line.display = apart is not None

    def try_again(self, row: one_model.Row, slot: int) -> None:
        """Have ``slot``'s account of ``row``'s agent asked for the choice once more, and the
        agents that wait there already looked for."""
        try:
            settings_service.try_one_model_again(row.agent, slot)
        except Exception as exc:  # an agent's window, or a store that cannot be written
            self.app.notify(f"not tried: {exc}", severity="warning", timeout=8, markup=False)
            return
        self.read_rows_again(switch=True)

    @staticmethod
    def _title(rows: Sequence[one_model.Row]) -> Text:
        off = "" if all(row.on for row in rows) else UNTICKED
        return Text.assemble((LABEL, "bold"), (off, "dim"))

    def save_choice(
        self,
        before: one_model.Row,
        *,
        on: bool,
        model: str,
        effort: str | None,
        unset: Collection[Key] = (),
        undoes: bool = False,
    ) -> bool:
        """Save ``before``'s agent as ``on``, ``model`` and ``effort``, shown, with the page's
        Undo; whether the file took it. One it would not take goes back, and a toast says why.
        ``undoes``: this is that Undo, and ``unset`` the keys the change had added."""
        held = settings_service.held_keys()
        efforts = one_model.efforts_of(before.agent, model)
        if effort is not None and effort not in efforts:
            effort = None  # the model picked takes no such level: its own default
        try:
            settings_service.set_one_model(
                before.agent, on=on, model=model, effort=effort, unset=unset
            )
        except Exception as exc:  # an unreadable file is not written over
            for row in self.query(f"#one-model-{before.agent}").results(OneModelRow):
                row.show_row(row.row)
            self.app.notify(f"not saved: {exc}", severity="warning", timeout=8, markup=False)
            return False
        self.read_rows_again()
        self.set_timer(one_model.UNDO_SECONDS + 0.5, self._switch_now)
        page = page_of(self)
        if undoes or page is None:
            return True
        added = settings_service.added_since(held)
        what = LABEL.lower() if len(self._rows) < 2 else f"{before.label}, {LABEL.lower()}"
        page.kept(
            f"{what}: {one_model.said_as(before.agent, model, effort) if on else 'off'}",
            lambda: self.save_choice(
                before,
                on=before.on,
                model=before.model,
                effort=before.effort,
                unset=added,
                undoes=True,
            ),
        )
        return True
