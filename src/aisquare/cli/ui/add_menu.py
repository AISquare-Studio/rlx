"""The menu of the ``+`` beside Fleet: two ways to add a project (#95, the owner's sandbox
feedback F on 0.10.2: "from system" and "clone from GitHub").

*From this computer* opens the folder picker onboarding uses (``views.onboard``); *Clone from
GitHub* opens ``views.clone``, which picks a parent folder with the same tree and clones into
it. Nothing else is offered here: *Adopt a conversation…* stays on the Accounts page, on
Settings ▸ tmux and in ``fleet adopt``.
"""

from __future__ import annotations

from typing import ClassVar

from textual import events, on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.geometry import Region
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option

FROM_THIS_COMPUTER = "from-this-computer"
CLONE_FROM_GITHUB = "clone-from-github"

ENTRIES: tuple[tuple[str, str], ...] = (
    (FROM_THIS_COMPUTER, "From this computer"),
    (CLONE_FROM_GITHUB, "Clone from GitHub"),
)
"""Each entry's id and its words, in the menu's order."""

TITLE = "Add a project"

ADD_MENU_WIDTH = 24
"""The menu's columns, its border included: it fits the default sidebar beside it."""


class AddMenu(ModalScreen[str | None]):
    """The ``+``'s menu, under it. Answers :data:`FROM_THIS_COMPUTER` or
    :data:`CLONE_FROM_GITHUB`; Esc or a click off the menu answers ``None``."""

    CSS = """
    AddMenu { align: left top; background: $background 20%; }
    AddMenu #add-menu { height: auto; border: round $accent; background: $surface; }
    AddMenu OptionList { height: auto; border: none; padding: 0; }
    """
    BINDINGS: ClassVar = [("escape", "close_menu", "close")]

    def __init__(self, anchor: Region) -> None:
        super().__init__()
        self.near = anchor
        """Where the ``+`` is on screen: the menu opens under it."""

    def compose(self) -> ComposeResult:
        box = Vertical(id="add-menu")
        box.border_title = TITLE
        with box:
            yield OptionList(
                *(Option(words, id=entry) for entry, words in ENTRIES), id="add-menu-options"
            )

    def on_mount(self) -> None:
        box = self.query_one("#add-menu", Vertical)
        options = self.query_one(OptionList)
        width, rows = self.app.size
        height = options.option_count + 2
        box.styles.width = ADD_MENU_WIDTH
        box.styles.offset = (
            max(0, min(self.near.x, width - ADD_MENU_WIDTH)),
            max(0, min(self.near.y + 1, rows - height)),
        )
        options.highlighted = 0
        options.focus()

    @on(OptionList.OptionSelected, "#add-menu-options")
    def _chosen(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(event.option.id)

    def on_click(self, event: events.Click) -> None:
        # A click that reaches the screen itself fell outside the menu: close, as Esc does.
        if event.widget is self:
            self.dismiss(None)

    def action_close_menu(self) -> None:
        self.dismiss(None)
