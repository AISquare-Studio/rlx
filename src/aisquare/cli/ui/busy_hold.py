"""Auto admission's hold of a person's press, said where the Spawn dialog cannot say it (AD1).

The Spawn dialog says a hold in its own status line, beside its own *Spawn anyway*. A person's
other spawn buttons answer in a toast or a notice line, where no button can sit: an agent's
*Restart* (its view's header and its ⋯ menu), Accounts ▸ *Adopt a conversation…* and
Settings ▸ tmux's *Adopt*. Held, each opens :class:`BusyHoldScreen`: the same two plain lines
(what is going on, what another agent would do), the numbers dim under them, what was left as
it was, and *Spawn anyway* beside *Cancel*. *Spawn anyway* presses the same button again as the
person's choice over that hold (``fleet.PersonsPress(anyway=True)``), and only that: every
other refusal still answers. Nothing an agent can reach opens it.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from aisquare.services import fleet as fleet_service


class BusyHoldScreen(ModalScreen[bool]):
    """``held`` in a person's words, and what was ``left`` as it was: ``True`` at *Spawn
    anyway*; ``False`` at *Cancel* or Escape. *Cancel* has the focus: Enter overrides nothing."""

    DEFAULT_CSS = """
    BusyHoldScreen { align: center middle; }
    BusyHoldScreen > Vertical { width: 76; max-width: 94%; height: auto; border: heavy $accent;
                                background: $surface; padding: 0 1; }
    BusyHoldScreen #busy-hold-said { height: auto; padding: 1 0 0 0; }
    BusyHoldScreen #busy-hold-details { height: auto; color: $text-muted; }
    BusyHoldScreen #busy-hold-left { height: auto; padding: 1 0; }
    BusyHoldScreen .busy-hold-buttons { height: auto; align-horizontal: right;
                                        padding-bottom: 1; }
    BusyHoldScreen .busy-hold-buttons Button { margin-left: 2; min-width: 10; }
    """
    BINDINGS: ClassVar = [Binding("escape", "cancel", "cancel")]
    AUTO_FOCUS = "#busy-hold-cancel"

    def __init__(self, held: fleet_service.BusyHeld, left: str) -> None:
        super().__init__()
        self.held = held
        self.left = left

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(
                Text.assemble((self.held.headline, "bold"), "\n", self.held.consequence),
                id="busy-hold-said",
            )
            yield Static(Text(self.held.details, style="dim"), id="busy-hold-details")
            yield Static(Text(self.left), id="busy-hold-left")
            with Horizontal(classes="busy-hold-buttons"):
                yield Button("Spawn anyway", id="busy-hold-anyway")
                yield Button("Cancel", id="busy-hold-cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "busy-hold-anyway")

    def action_cancel(self) -> None:
        self.dismiss(False)


def offer_spawn_anyway(
    app: App[Any],
    held: fleet_service.BusyHeld,
    left: str,
    via: str,
    press_again: Callable[[fleet_service.PersonsPress], object],
) -> None:
    """Show ``held`` (:class:`BusyHoldScreen`, with ``left``); at *Spawn anyway*,
    ``press_again`` with the person's choice over the hold, logged as pressed ``via`` there."""

    def _busy_hold_answered(anyway: bool | None) -> None:
        if anyway:
            press_again(fleet_service.PersonsPress(anyway=True, via=via))

    app.push_screen(BusyHoldScreen(held, left), _busy_hold_answered)
