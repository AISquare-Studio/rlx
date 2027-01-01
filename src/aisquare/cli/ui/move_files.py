"""The dialogs of *Where rlx's files are* (0.10.8, ``cli.ui.views.settings_files``): moving them to
another folder, and deleting the older copy a move left.

*Move rlx's files* counts them while the person types, tries the folder they name, and says what
the move takes before there is a button for it. The move itself needs the app closed, so a yes
hands the terminal to ``rlx move-home --to`` (``cli.home_to``), which opens the app again. Nothing
here writes to rlx's files but the deletion, which only the person's own press starts.
"""

from __future__ import annotations

from typing import ClassVar, NamedTuple

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Static

from aisquare.core import paths
from aisquare.services import home_change, home_forecast, home_place, tidy
from aisquare.services.home_forecast import CountStopped, Forecast, Older, Size
from aisquare.services.home_place import PlaceRefused, shown_bytes

COUNT_WORKER = "move-files-count"
TIDY_WORKER = "move-files-tidy"
CHECK_WORKER = "move-files-check"
OLDER_SIZE_WORKER = "older-files-count"

FREES_LEAST = 100_000_000
"""Tidy's own list is named from this much on, in bytes."""

_BOX = """
    {name} {{ align: center middle; }}
    {name} > Vertical {{ width: 76; max-width: 96%; height: auto; max-height: 96%;
                         border: heavy $accent; background: $surface; padding: 0 1;
                         border-title-color: $text; }}
    {name} VerticalScroll {{ height: auto; max-height: 38vh; }}
    {name} Static {{ height: auto; }}
    {name} .said {{ color: $text-warning; }}
    {name} .dim {{ color: $text-muted; }}
    {name} Input {{ margin: 1 0 0 0; }}
    {name} Checkbox {{ height: auto; border: none; padding: 0; }}
    {name} .buttons {{ height: auto; align-horizontal: right; padding: 1 0 0 0; }}
    {name} Button {{ margin-left: 2; min-width: 10; }}
"""


class Wanted(NamedTuple):
    """The move the person said yes to."""

    folder: str
    tidy_first: bool

    def as_hand_over(self) -> tuple[str, ...]:
        """What the app hands the terminal to."""
        words = ("move-home", "--to", self.folder, "--yes", "--reopen")
        return (*words, "--tidy") if self.tidy_first else words


class MoveFiles(ModalScreen[Wanted | None]):
    """Where to, what it takes, and the yes."""

    DEFAULT_CSS = _BOX.format(name="MoveFiles")
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "Input"

    def __init__(self, here: str) -> None:
        super().__init__()
        self._here = here
        """The folder they are in now, as it is shown."""
        self._counted_size: Size | None = None
        self._frees: int | None = None
        """What Tidy would free first, once it has looked."""
        self._asked: str | None = None
        """The folder that is looked at, once its size is known too."""
        self._forecast: Forecast | None = None
        self._gone = False

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Move rlx's files"
            yield Static(Text(f"They are in {self._here} now."), id="move-here")
            yield Static("Counting them…", id="move-size", classes="dim")
            yield Input(placeholder="A folder on any disk, like /Volumes/My disk", id="move-to")
            said = Static("", id="move-said", classes="said")
            said.display = False
            yield said
            with VerticalScroll(id="move-takes") as takes:
                takes.display = False
                yield Static("", id="move-lines")
            first = Checkbox("", id="move-tidy", disabled=True)
            first.display = False
            yield first
            with Horizontal(classes="buttons"):
                yield Button("Cancel", id="move-cancel")
                yield Button("Next", id="move-next", variant="primary")

    def on_mount(self) -> None:
        self.run_worker(self._count_files, name=COUNT_WORKER, thread=True, exit_on_error=False)
        self.run_worker(self._what_tidy_frees, name=TIDY_WORKER, thread=True, exit_on_error=False)

    def on_unmount(self) -> None:
        self._gone = True

    # --- what is there ------------------------------------------------------------------------

    def _count_files(self) -> None:
        def so_far(size: Size) -> None:
            self._show_the_size(self._size_said, f"Counting them… {shown_bytes(size.bytes)} so far")

        try:
            size = home_forecast.count_files(
                paths.aisquare_home().resolve(), said=so_far, stop=lambda: self._gone
            )
        except CountStopped:
            return
        self._show_the_size(self._counted_the_files, size)

    def _what_tidy_frees(self) -> None:
        if tidy.DELETES:
            self._show_the_size(
                self._tidy_frees, home_forecast.freed_first(tidy.plan(size_kept=False))
            )

    def _show_the_size(self, paint: object, what: object) -> None:
        """Paint from a worker's thread, unless the dialog is gone."""
        if not self._gone and self.app.is_running:
            self.app.call_from_thread(paint, what)  # type: ignore[arg-type]

    def _size_said(self, line: str) -> None:
        if self.is_attached:
            self.query_one("#move-size", Static).update(Text(line))

    def _counted_the_files(self, size: Size) -> None:
        if not self.is_attached:
            return
        self._counted_size = size
        self._size_said(f"{shown_bytes(size.bytes)} in {size.files:,} files and folders.")
        if self._asked is not None:
            self._look_at_the_folder()

    def _tidy_frees(self, size: int) -> None:
        self._frees = size
        if self.is_attached:
            self._offer_tidy()

    def _offer_tidy(self) -> None:
        box, frees = self.query_one("#move-tidy", Checkbox), self._frees
        looking = frees is None and tidy.DELETES
        box.display = self._forecast is not None and (looking or (frees or 0) >= FREES_LEAST)
        was_looking, box.disabled = box.disabled, looking
        if looking:
            box.label = "Looking for what nothing uses any more…"
        elif frees:
            box.label = f"First free {shown_bytes(frees)} that ended agents and sessions left"
            if was_looking:
                box.value = True

    # --- the folder ---------------------------------------------------------------------------

    @on(Input.Changed, "#move-to")
    def _typed_a_folder(self) -> None:
        self._asked = self._forecast = None
        self._say(None)
        self.query_one("#move-takes").display = False
        self.query_one("#move-tidy").display = False
        self._move_button("Next")

    @on(Input.Submitted, "#move-to")
    def _entered_a_folder(self) -> None:
        if self._forecast is None:
            self._ask_to_move()

    @on(Button.Pressed, "#move-next")
    def _after_the_folder(self, event: Button.Pressed) -> None:
        event.stop()
        if self._forecast is None:
            self._ask_to_move()
            return
        first = self.query_one("#move-tidy", Checkbox)
        self.dismiss(
            Wanted(str(self._asked), bool(first.display and not first.disabled and first.value))
        )

    def _ask_to_move(self) -> None:
        text = self.query_one("#move-to", Input).value
        try:  # what its name alone says is answered at once
            home_place.chosen_folder(text)
        except PlaceRefused as exc:
            self._say(f"{exc.reason[0].upper()}{exc.reason[1:]}.")
            return
        self._asked = text
        self._move_button("Looking at it…", waits=True)
        self._look_at_the_folder()

    def _look_at_the_folder(self) -> None:
        text, size = self._asked, self._counted_size

        def looked() -> Forecast | str:
            try:
                found = home_change.look_before_moving(text or "", needs=size.bytes if size else 0)
                return home_forecast.forecast(found, size or Size())
            except (PlaceRefused, OSError) as exc:
                return str(exc)

        def look_off_the_screen() -> None:
            self._show_the_size(self._looked_at_the_folder, (text, size, looked()))

        self.run_worker(
            look_off_the_screen,
            name=CHECK_WORKER,
            thread=True,
            exclusive=False,
            exit_on_error=False,
        )

    def _looked_at_the_folder(self, answer: tuple[str | None, Size | None, Forecast | str]) -> None:
        text, size, found = answer
        if not self.is_attached or text != self._asked or text is None:
            return
        if isinstance(found, str):
            self._asked = None
            self._say(f"{found[0].upper()}{found[1:]}.")
            self._move_button("Next")
            return
        if size is None:
            self._move_button("Counting them…", waits=True)  # asked again once they are
            return
        if found.pauses.blocked:
            self._asked = None
            self._say(f"Not now: {found.pauses.blocked[0]}.")
            self._move_button("Next")
            return
        self._forecast = found
        self.query_one("#move-lines", Static).update(Text("\n".join(found.in_words())))
        self.query_one("#move-takes").display = True
        self._offer_tidy()
        self._move_button("Close rlx and move")
        self.query_one("#move-next", Button).focus()

    def _move_button(self, label: str, *, waits: bool = False) -> None:
        button = self.query_one("#move-next", Button)
        button.label, button.disabled = label, waits
        button.refresh(layout=True)

    def _say(self, what: str | None) -> None:
        said = self.query_one("#move-said", Static)
        said.update(Text(what or ""))
        said.display = what is not None

    @on(Button.Pressed, "#move-cancel")
    def _moves_nothing(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DeleteOlder(ModalScreen[bool]):
    """Whether the folder rlx's files were in is deleted, with what is in it."""

    DEFAULT_CSS = _BOX.format(name="DeleteOlder")
    BINDINGS: ClassVar = [Binding("escape", "cancel", "keep")]
    AUTO_FOCUS = "#older-keep"

    def __init__(self, older: Older) -> None:
        super().__init__()
        self._older, self._gone = older, False

    def compose(self) -> ComposeResult:
        with Vertical() as box:
            box.border_title = "Delete the older copy?"
            yield Static(Text(str(self._older.folder)))
            yield Static("Counting it…", id="older-size", classes="dim")
            yield Static(
                f"It has rlx's files as they were on {self._older.left}: boards, memory, "
                "conversations and sign-ins. rlx does not use it any more, and the files it does "
                "use stay as they are. This cannot be undone."
            )
            with Horizontal(classes="buttons"):
                yield Button("Keep it", id="older-keep")
                yield Button("Delete it", id="older-delete", variant="error")

    def on_mount(self) -> None:
        self.run_worker(self._count_it, name=OLDER_SIZE_WORKER, thread=True, exit_on_error=False)

    def on_unmount(self) -> None:
        self._gone = True

    def _count_it(self) -> None:
        try:
            size = home_forecast.count_files(self._older.folder, stop=lambda: self._gone)
        except CountStopped:
            return
        if not self._gone and self.app.is_running:
            self.app.call_from_thread(self._older_counted, size)

    def _older_counted(self, size: Size) -> None:
        if self.is_attached:
            self.query_one("#older-size", Static).update(Text(f"{shown_bytes(size.bytes)}."))

    @on(Button.Pressed, "#older-delete")
    def _delete(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(True)

    @on(Button.Pressed, "#older-keep")
    def _keep_the_older(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(False)

    def action_cancel(self) -> None:
        self.dismiss(False)
