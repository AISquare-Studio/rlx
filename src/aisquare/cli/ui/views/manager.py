"""One manager of a project that has several: its session and its own board, one row over both.

The row is the Agent view's bar with two tabs at its left: *Manager*, the manager's pane, and
*Board*, that manager's board alone (its tasks, its agents, its news). Pause, Stop and Restart
stay at the right, on the same row, and the info line between them; where the row has no room
for all three, the info line takes a row of its own under it.

A project with one manager never builds this view: its manager's is the Agent view, and its board
the Project view's, as they always were.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.message import Message
from textual.widgets import Button, Static

from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.manager_dialogs import CarryOn, ProjectBoardWanted
from aisquare.cli.ui.managers import ManagerSeat, agents_of
from aisquare.cli.ui.views.agent import AgentView, InfoLine
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services.claude_accounts import AccountKey

SESSION = "session"
BOARD = "board"
TABS: tuple[tuple[str, str], ...] = ((SESSION, "Manager"), (BOARD, "Board"))
"""The view's halves and their names: *Manager* and *Board*, as the Project view's tabs say."""

INFO_BESIDE = 40
"""The fewest cells the info line keeps between the tabs and the buttons; with less it goes to
its own row under them."""


class ViewTab(Button, can_focus=False):
    """One of the view's tabs: clicked, not tabbed to."""


class ViewTabs(Horizontal):
    """The view's tabs, on the bar's row, at its left."""

    DEFAULT_CSS = """
    ViewTabs { width: auto; height: 1; margin: 0 1 0 0; }
    ViewTabs ViewTab { min-width: 0; margin: 0; }
    ViewTabs ViewTab.-style-default {
        color: $text-muted; background: transparent; text-style: none;
    }
    ViewTabs ViewTab.-style-default:hover { background: $boost; }
    ViewTabs ViewTab.-shown { text-style: bold; }
    ViewTabs ViewTab.-shown:ansi { text-style: bold underline; }
    """

    CELLS: ClassVar[int] = sum(cell_len(name) + 2 for _key, name in TABS) + 1

    class Picked(Message):
        def __init__(self, tab: str) -> None:
            super().__init__()
            self.tab = tab

    def compose(self) -> ComposeResult:
        for key, name in TABS:
            yield ViewTab(name, id=f"manager-tab-{key}", compact=True)

    def on_mount(self) -> None:
        self.show(SESSION)

    def show(self, tab: str) -> None:
        for key, _name in TABS:
            self.query_one(f"#manager-tab-{key}", ViewTab).set_class(key == tab, "-shown")

    @on(Button.Pressed)
    def _picked(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(self.Picked((event.button.id or "").removeprefix("manager-tab-")))


class BoardLine(Horizontal):
    """Over a manager's board: whose it is and what it works on, and the way to the shared one."""

    DEFAULT_CSS = """
    BoardLine { height: 1; padding: 0 1; }
    BoardLine #board-whose { width: 1fr; text-wrap: nowrap; text-overflow: ellipsis; }
    BoardLine #to-project-board { min-width: 0; background: transparent; }
    """

    def __init__(self, seat: ManagerSeat, project_id: str) -> None:
        super().__init__()
        self.seat = seat
        self.project_id = project_id

    def compose(self) -> ComposeResult:
        said = Text(f"{self.seat.name}'s board", style="bold")
        if self.seat.work:
            said.append(f" · {self.seat.work}", style="not bold dim")
        yield Static(said, id="board-whose")
        yield Button("Project board \u203a", id="to-project-board", compact=True)

    @on(Button.Pressed, "#to-project-board")
    def _asked(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(ProjectBoardWanted(self.project_id))


class ManagerView(AgentView):
    """The Agent view of one of several managers, with its own board beside its session."""

    DEFAULT_CSS = """
    ManagerView #manager-info { height: 1; padding: 0 1; display: none;
                                text-wrap: nowrap; text-overflow: ellipsis; }
    ManagerView.-two-rows #manager-info { display: block; }
    ManagerView.-two-rows #agent-header { visibility: hidden; }
    ManagerView BoardPanel { display: none; }
    ManagerView BoardLine { display: none; }
    ManagerView.-board BoardPanel { display: block; }
    ManagerView.-board BoardLine { display: block; }
    ManagerView.-board #manager-info { display: none; }
    ManagerView.-board #agent-pane { display: none; }
    """

    def __init__(
        self,
        status: FleetAgentStatus,
        project: ProjectInfo,
        seat: ManagerSeat,
        *,
        agents: Sequence[FleetAgentStatus] = (),
        refresh_seconds: float = 2.0,
        usage: Mapping[AccountKey, float] | None = None,
        named: bool = False,
        id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(status, usage=usage, named=named, id=id, **kwargs)
        self.project = project
        self.seat = seat
        self.refresh_seconds = refresh_seconds
        self._agents = list(agents)
        self.tab = SESSION

    def compose_tabs(self) -> ComposeResult:
        yield ViewTabs(id="manager-tabs")

    def tabs_cells(self) -> int:
        return ViewTabs.CELLS

    def compose_actions(self) -> ComposeResult:
        yield GuardedButton("Carry on", id="manager-carry-on", compact=True, variant="primary")

    def compose_bars(self) -> ComposeResult:
        yield InfoLine(id="manager-info")

    def _paint_actions(self) -> None:
        """*Carry on* is there only while the manager wraps up."""
        carry_on = self.query_one("#manager-carry-on", Button)
        carry_on.display = self.seat.wrapping_up
        carry_on.tooltip = "Take the wrap-up back: it keeps its agents, tasks and board"
        super()._paint_actions()

    def _paint_info(self) -> None:
        if not self.is_mounted:
            return
        for line in ("#agent-header", "#manager-info"):
            self.query_one(line, InfoLine).show_line(
                self.status,
                self.labels.labels,
                self.usage,
                named=self.named,
                task=self.current_task.words,
                word=self.seat.wraps,
                short=self.seat.waits if self.seat.wraps else None,
            )

    def _fit_actions(self) -> None:
        super()._fit_actions()
        if self.is_mounted:
            self.set_class(self.query_one("#agent-header").size.width < INFO_BESIDE, "-two-rows")

    def show_seat(self, seat: ManagerSeat) -> None:
        """What the shell's frame says of the manager itself: told to wrap up, say."""
        if seat != self.seat:
            self.seat = seat
            if self.is_mounted:
                self._paint_info()
                self._paint_actions()

    def show_agents(self, agents: Sequence[FleetAgentStatus]) -> None:
        """The project's agents from the shell's frame: the board draws this manager's alone."""
        self._agents = list(agents)
        for board in self.query(BoardPanel):
            board.show_agents(agents_of(agents, self.seat, own_row=True))

    def show_tab(self, tab: str) -> None:
        """*Manager* or *Board*. The board is built when it is first asked for."""
        self.tab = tab
        self.query_one(ViewTabs).show(tab)
        if tab == BOARD and not self.query(BoardPanel):
            self.mount(
                BoardLine(self.seat, self.project.id),
                BoardPanel(
                    self.project,
                    interval=self.refresh_seconds,
                    manager=self.seat,
                    id="manager-board",
                ),
            )
            self.call_after_refresh(self.show_agents, self._agents)
        self.set_class(tab == BOARD, "-board")

    @on(ViewTabs.Picked)
    def _tab_picked(self, event: ViewTabs.Picked) -> None:
        event.stop()
        self.show_tab(event.tab)

    @on(Button.Pressed, "#manager-carry-on")
    def _carry_on_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(CarryOn(self.project.id, self.seat.id))
