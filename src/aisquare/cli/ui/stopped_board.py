"""The board of a manager that is not running, over the project's own.

A manager that runs has a view, with its board beside its session. One that has ended has no row
in the sidebar, so no view: its board opens here, from its line on the project board, with what
that line offers for it. With more than one of them, *Next* goes from one to the other, which is
how the keyboard reaches each.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Static

from aisquare.cli.ui.board import BoardPanel, gone_words, lost_words
from aisquare.cli.ui.manager_dialogs import StartAgain, StopGone
from aisquare.cli.ui.managers import ManagerSeat, agents_of, running_of
from aisquare.cli.ui.ticks import whole
from aisquare.models import FleetAgentStatus, ProjectInfo


class StoppedBoardScreen(ModalScreen[Message | None]):
    """The board of ``name``, one of ``seats``; its answer is what was asked of that manager."""

    DEFAULT_CSS = """
    StoppedBoardScreen { align: center middle; }
    StoppedBoardScreen > Vertical { width: 96%; height: 94%; border: heavy $accent;
                                    background: $surface; }
    StoppedBoardScreen > Vertical { border-subtitle-color: $text-muted; }
    StoppedBoardScreen #stopped-head { height: 1; padding: 0 1; }
    StoppedBoardScreen #stopped-whose { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    StoppedBoardScreen #stopped-head Button { min-width: 0; margin-left: 1; }
    """
    BINDINGS: ClassVar = [
        Binding("escape", "close", "close"),
        Binding("m", "next", "next board"),
        Binding("s", "start", "start again"),
        Binding("x", "stop", "stop now"),
    ]
    AUTO_FOCUS = None  # its board's tasks, once they are there

    def __init__(
        self,
        project: ProjectInfo,
        name: str,
        seats: Sequence[ManagerSeat],
        agents: Sequence[FleetAgentStatus],
        *,
        refresh_seconds: float = 2.0,
    ) -> None:
        super().__init__()
        self.project = project
        self.called = name
        self.seats = tuple(seats)
        self.agents = list(agents)
        self.refresh_seconds = refresh_seconds

    @property
    def seat(self) -> ManagerSeat | None:
        """The manager's, as the last frame had it; ``None`` once its board is closed."""
        return next((seat for seat in self.seats if seat.id == self.called), None)

    @property
    def following(self) -> ManagerSeat | None:
        """The next manager that is not running, round to the first; ``None`` with no other."""
        ids = [seat.id for seat in self.seats]
        at = ids.index(self.called) + 1 if self.called in ids else 0
        round_ = self.seats[at:] + self.seats[:at]
        return next((seat for seat in round_ if seat.ended and seat.id != self.called), None)

    def compose(self) -> ComposeResult:
        with Vertical(), Horizontal(id="stopped-head"):
            yield Static(id="stopped-whose")
            yield Button("Start again", id="stopped-start", variant="primary", compact=True)
            yield Button("Stop now", id="stopped-stop", variant="error", compact=True)
            yield Button("Next", id="stopped-next", compact=True)
            yield Button("Close", id="stopped-close", compact=True)

    async def on_mount(self) -> None:
        await self._show_board()

    async def _show_board(self) -> None:
        """The board of the manager named, in the place of the one shown."""
        await self.query(BoardPanel).remove()
        seat = self.seat or ManagerSeat(self.called, self.called)
        board = BoardPanel(self.project, interval=self.refresh_seconds, manager=seat)
        await self.query_one(Vertical).mount(board)
        self._paint()
        self.call_after_refresh(self._take_keys, board)

    def _take_keys(self, board: BoardPanel) -> None:
        if whole(board):
            self.set_focus(board.takes_keys())

    def show_managers(
        self, seats: Sequence[ManagerSeat], agents: Sequence[FleetAgentStatus] | None
    ) -> None:
        """The shell's frame: a manager started meanwhile says so here. ``agents``: ``None``
        where they could not be read."""
        self.seats = tuple(seats)
        if agents is not None:
            self.agents = list(agents)
        if self.is_mounted:
            self._paint()

    def on_resize(self) -> None:
        self._paint()

    def _paint(self) -> None:
        seat, following = self.seat, self.following
        ended, gone = seat is not None and seat.ended, seat is not None and seat.gone
        self.query_one("#stopped-start").display = ended
        self.query_one("#stopped-stop").display = gone
        self.query_one("#stopped-next").display = following is not None
        running = running_of(self.agents, self.called)
        if gone:
            state = gone_words(running, self.size.width)
        elif seat is not None and seat.lost:
            state = lost_words(running, self.size.width)
        else:
            state = "not running" if ended else "running" if seat is not None else "closed"
        said = Text(f"{self.called}'s board", style="bold")
        said.append(f" · {state}", style="not bold")
        if seat is not None and seat.work:
            said.append(f" · {seat.work}", style="not bold dim")
        self.query_one("#stopped-whose", Static).update(said)
        keys = [("s", "start again", ended), ("x", "stop now", gone)]
        keys += [("m", f"{following.name}'s board" if following else "", following is not None)]
        keys += [("Esc", "close", True)]
        shown = [f"{key} {does}" for key, does, there in keys if there]
        while len(shown) > 1 and cell_len(" · ".join(shown)) > self.size.width * 0.96 - 6:
            shown.pop(-2)
        self.query_one(Vertical).border_subtitle = " · ".join(shown)
        for board in self.query(BoardPanel):
            if seat is not None:
                board.show_agents(agents_of(self.agents, seat, own_row=True))
        self.refresh_bindings()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        seat = self.seat
        if action == "start":
            return seat is not None and seat.ended
        if action == "stop":
            return seat is not None and seat.gone
        return action != "next" or self.following is not None

    @on(Button.Pressed, "#stopped-next")
    async def action_next(self) -> None:
        if (following := self.following) is not None:
            self.called = following.id
            await self._show_board()

    @on(Button.Pressed, "#stopped-start")
    def action_start(self) -> None:
        self.dismiss(StartAgain(self.project.id, self.called))

    @on(Button.Pressed, "#stopped-stop")
    def action_stop(self) -> None:
        self.dismiss(StopGone(self.project.id, self.called))

    @on(Button.Pressed, "#stopped-close")
    def action_close(self) -> None:
        self.dismiss(None)

    @on(BoardPanel.AgentWanted)
    def _agent_wanted(self, event: BoardPanel.AgentWanted) -> None:
        """An agent named on the board is shown in the sidebar and the view, which this covers."""
        event.stop()
        self.dismiss(BoardPanel.AgentWanted(event.project_id, event.label))
