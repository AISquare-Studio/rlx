"""App settings ▸ User preferences ▸ Disk: where rlx's files are, a button that moves them to
another folder, and one that deletes the older copy a move left (0.10.8).

Read off the UI thread each time the page shows. The move is asked for in a dialog
(``cli.ui.move_files``) and made by a command, which the app hands the terminal to. Nothing here
offers or asks for a move by itself.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Button, Static
from textual.worker import Worker, WorkerState, get_current_worker

from aisquare.cli.ui.move_files import DeleteOlder, MoveFiles, Wanted
from aisquare.cli.ui.settings_kit import Note, SettingRow
from aisquare.cli.ui.views.doctor import DoctorView
from aisquare.core import paths
from aisquare.services import home_forecast
from aisquare.services.home_forecast import Older
from aisquare.services.home_place import PlaceRefused, shown_bytes

READ_WORKER = "settings-files-read"
DELETE_WORKER = "settings-files-delete"
CHANGE_BUTTON, DELETE_BUTTON = "files-change", "files-delete-older"
WHERE, OLDER_LINE, OLDER_ROW = "files-where", "files-older", "files-older-row"

LABEL = "Where rlx's files are"
ABOUT = (
    "Boards, memory, conversations, sign-ins and temporary files. They may live on another disk; "
    "~/.rlx leads there."
)
OLDER_LABEL = "An older copy of them"
OLDER_ABOUT = "A move leaves the files where they were, until you delete them here."


@dataclass(frozen=True)
class Standing:
    """Where they are now."""

    line: str
    shown: str
    can: bool
    older: tuple[Older, ...]


def where_the_files_stand() -> Standing:
    """Read now: one or two small files and a look at the disk's free room."""
    here = paths.aisquare_home()
    folder = Path(os.path.realpath(here))
    shown = paths.shown(here if folder == here or not here.is_symlink() else folder)
    free = home_forecast.room_in(folder)
    line = shown if free is None else f"{shown}, with {shown_bytes(free)} free on that disk"
    variable = paths.home_variable()
    if variable is not None:
        return Standing(f"{line}. {variable} says so: change it there.", shown, False, ())
    if sys.platform == "win32":
        return Standing(f"{line}. rlx cannot move them on Windows yet.", shown, False, ())
    return Standing(line, shown, True, tuple(home_forecast.older()))


class FilesPlace(Vertical):
    """The row, and one more while an older copy is there."""

    DEFAULT_CSS = """
    FilesPlace { height: auto; margin-bottom: 1; }
    FilesPlace > SettingRow { margin-bottom: 0; }
    FilesPlace > #files-older-row { margin-top: 1; }
    """

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self._stands: Standing | None = None
        self._deleting: Older | None = None

    def compose(self) -> ComposeResult:
        yield SettingRow(
            LABEL,
            Button("Change…", id=CHANGE_BUTTON, disabled=True),
            help=ABOUT,
            status=Note("", id=WHERE),
        )
        row = SettingRow(
            OLDER_LABEL,
            Button("Delete…", id=DELETE_BUTTON),
            help=OLDER_ABOUT,
            status=Note("", id=OLDER_LINE),
            id=OLDER_ROW,
        )
        row.display = False
        yield row

    def on_show(self) -> None:
        self.read_files_place()

    def read_files_place(self) -> None:
        self.run_worker(
            where_the_files_stand,
            name=READ_WORKER,
            group=READ_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _paint_files(self, stands: Standing) -> None:
        self._stands = stands
        self.query_one(f"#{WHERE}", Static).update(Text(stands.line))
        self.query_one(f"#{CHANGE_BUTTON}", Button).disabled = not stands.can
        row = self.query_one(f"#{OLDER_ROW}", SettingRow)
        row.display = bool(stands.older)
        if not stands.older:
            return
        button, one = self.query_one(f"#{DELETE_BUTTON}", Button), stands.older[0]
        said = f"{paths.shown(one.folder)}, left on {one.left}"
        if self._deleting is not None:
            said = f"Deleting {paths.shown(self._deleting.folder)}…"
        elif len(stands.older) > 1:
            said += f". {len(stands.older) - 1} more after it"
        button.disabled = self._deleting is not None
        self.query_one(f"#{OLDER_LINE}", Static).update(Text(said))

    # --- the move ------------------------------------------------------------------------------

    @on(Button.Pressed, f"#{CHANGE_BUTTON}")
    def _change_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._stands is not None:
            self.app.push_screen(MoveFiles(self._stands.shown), self._move_answered)

    def _move_answered(self, wanted: Wanted | None) -> None:
        if wanted is not None:
            self.post_message(DoctorView.HandOff(wanted.as_hand_over()))

    # --- the older copy ------------------------------------------------------------------------

    @on(Button.Pressed, f"#{DELETE_BUTTON}")
    def _delete_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self._stands is None or not self._stands.older or self._deleting is not None:
            return
        one = self._stands.older[0]

        def answered(yes: bool | None) -> None:
            if yes:
                self._delete_older_files(one)

        self.app.push_screen(DeleteOlder(one), answered)

    def _delete_older_files(self, one: Older) -> None:
        self._deleting = one
        if self._stands is not None:
            self._paint_files(self._stands)

        def delete_it_all() -> str | None:
            worker = get_current_worker()
            try:
                home_forecast.delete_older(one.folder, stop=lambda: worker.is_cancelled)
            except (PlaceRefused, OSError) as exc:
                return str(exc)
            return None

        self.run_worker(
            delete_it_all, name=DELETE_WORKER, group=DELETE_WORKER, thread=True, exit_on_error=False
        )

    @on(Worker.StateChanged)
    def _files_worker_ended(self, event: Worker.StateChanged) -> None:
        if event.worker.name not in (READ_WORKER, DELETE_WORKER):
            return
        event.stop()
        if event.state not in (WorkerState.SUCCESS, WorkerState.ERROR):
            return
        result = event.worker.result if event.state is WorkerState.SUCCESS else None
        if event.worker.name == READ_WORKER:
            if isinstance(result, Standing):
                self._paint_files(result)
            return
        one, self._deleting = self._deleting, None
        why = str(event.worker.error) if event.state is WorkerState.ERROR else result
        if why:
            self.app.notify(
                f"The older copy was not deleted whole: {why}", severity="warning", markup=False
            )
        elif one is not None:
            self.app.notify(f"{paths.shown(one.folder)} is deleted", markup=False)
        self.read_files_place()
