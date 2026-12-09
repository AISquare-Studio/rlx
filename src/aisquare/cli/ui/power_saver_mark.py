"""``power saver`` under the status line while power saver is on (PS1); hidden while it is off.

Power saver keeps rlx's agents light while the person needs the machine: lower priority,
fewer spawns, one gated run at a time (``services.power_saver``). Turned on and forgotten, it
would quietly slow every agent down, so the sidebar says it is on, beside the accounts' line
the person reads anyway. It is read with the fleet's frame, on that read's thread
(``FleetApp._paint_fleet``), as the asqs chip is: no timer of its own. The switch in this
asq's App settings shows it at once (:class:`PowerSaverShown`), not a frame later.
"""

from __future__ import annotations

from rich.text import Text
from textual.message import Message
from textual.widgets import Static

from aisquare.core.config import PowerSaverSettings

WORDS = "power saver"
"""What the mark says."""


def mark_tooltip(settings: PowerSaverSettings) -> str:
    """The mark's tooltip: the limits it keeps to, and where it is turned off."""
    return (
        f"Power saver is on: rlx keeps its agents to {settings.cpu_percent}% CPU and"
        f" {settings.memory_percent}% memory, as best it can. App settings \u25b8 User"
        " preferences or the tray's menu turns it off."
    )


class PowerSaverShown(Message):
    """Power saver as App settings now shows it, for the sidebar's mark: the app hands it on
    (``FleetApp``), so the mark follows the switch at once."""

    def __init__(self, settings: PowerSaverSettings) -> None:
        super().__init__()
        self.settings = settings


class PowerSaverMark(Static):
    """The mark: shown while power saver is on. Not a row: never under the keyboard cursor, as
    the asqs chip is not."""

    DEFAULT_CSS = """
    PowerSaverMark { height: 1; color: $warning; text-wrap: nowrap; text-overflow: ellipsis; }
    """

    ALLOW_SELECT = False

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(Text(WORDS), id=id)
        self.shown: PowerSaverSettings | None = None
        """What it last showed; ``None`` before the first frame."""

    def on_mount(self) -> None:
        self.display = False

    def show_power_saver(self, settings: PowerSaverSettings) -> None:
        """Shown while ``settings`` has power saver on, its limits in the tooltip."""
        self.shown = settings
        self.display = settings.enabled
        self.tooltip = mark_tooltip(settings) if settings.enabled else None
