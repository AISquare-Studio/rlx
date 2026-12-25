"""A manager: its session, and, in a project that has several, its own board beside it.

With several, one row stands over both. It is the Agent view's bar with two tabs at its left:
*Manager*, the manager's pane, and *Board*, that manager's board alone (its tasks, its agents, its
news). Pause, Stop and Restart stay at the right, on the same row, and the info line between them;
where the row has no room for all three, the info line takes a row of its own under it.

A project's only manager has the Agent view as any agent has it: no tabs, no board, nothing more
in the bar. It is this class all the same, so that the view a person has open follows the project
from one manager to several and back with the same pane in it, scrolled and typed as it was.

By keyboard: the escape key leads out of the pane to the sidebar, ``b`` there opens the manager's
board, and Tab goes to the row of tabs and buttons, where ← and → change the tab.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Static

from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.manager_dialogs import CarryOn, ProjectBoardWanted
from aisquare.cli.ui.managers import ManagerSeat, agents_of, over_words, running_of
from aisquare.cli.ui.views.agent import AgentView, InfoLine
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services.claude_accounts import AccountKey

SESSION = "session"
BOARD = "board"
TABS: tuple[tuple[str, str], ...] = ((SESSION, "Manager"), (BOARD, "Board"))
"""The view's halves and their names: *Manager* and *Board*, as the Project view's tabs say."""

TIPS = {
    SESSION: "Its session",
    BOARD: "Its own tasks, agents and news; b on its row in the sidebar opens it",
}

INFO_BESIDE = 40
"""The fewest cells the info line keeps between the tabs and the buttons; with less it goes to
its own row under them."""


class ViewTab(Button, can_focus=False):
    """One of the view's tabs, for the mouse: the keyboard is on their row (:class:`ViewTabs`)."""


class ViewTabs(Horizontal, can_focus=True):
    """The view's tabs, on the bar's row, at its left: one stop for the keyboard, as the Project
    view's tabs are, whose keys the footer lists."""

    BINDINGS: ClassVar = [
        Binding("left", f"pick('{SESSION}')", "Manager", key_display="←"),
        Binding("right", f"pick('{BOARD}')", "Board", key_display="→"),
        Binding("enter", "go_in", "open"),
        Binding("down", "go_in", "open", show=False),
    ]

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
        """A tab, picked. ``goes_in``: the keyboard goes to what it shows, as a click there
        asks; with the arrows it stays on the tabs, and Enter goes in."""

        def __init__(self, tab: str, *, goes_in: bool) -> None:
            super().__init__()
            self.tab = tab
            self.goes_in = goes_in

    def __init__(self, *, id: str | None = None) -> None:
        super().__init__(id=id)
        self.shown = SESSION

    def compose(self) -> ComposeResult:
        for key, name in TABS:
            yield ViewTab(name, id=f"manager-tab-{key}", compact=True, tooltip=TIPS[key])

    def on_mount(self) -> None:
        self.show(SESSION)

    def show(self, tab: str) -> None:
        self.shown = tab
        for key, _name in TABS:
            self.query_one(f"#manager-tab-{key}", ViewTab).set_class(key == tab, "-shown")

    @on(Button.Pressed)
    def _picked(self, event: Button.Pressed) -> None:
        event.stop()
        tab = (event.button.id or "").removeprefix("manager-tab-")
        self.post_message(self.Picked(tab, goes_in=True))

    def action_pick(self, tab: str) -> None:
        if tab != self.shown:
            self.post_message(self.Picked(tab, goes_in=False))

    def action_go_in(self) -> None:
        self.post_message(self.Picked(self.shown, goes_in=True))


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
    """A manager's Agent view. ``seat`` is what the shell's frame says of the manager itself:
    ``None`` for a project's only one, but while it still wraps up. With ``several`` in the
    project its own board is beside its session."""

    DEFAULT_CSS = """
    ManagerView #manager-info { height: 1; padding: 0 1; display: none;
                                text-wrap: nowrap; text-overflow: ellipsis; }
    ManagerView.-two-rows #manager-info { display: block; }
    ManagerView.-two-rows #agent-header { visibility: hidden; }
    ManagerView.-board #manager-info { display: none; }
    """

    def __init__(
        self,
        status: FleetAgentStatus,
        project: ProjectInfo,
        seat: ManagerSeat | None,
        *,
        several: bool = False,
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
        self.several = several
        self.refresh_seconds = refresh_seconds
        self._agents = list(agents)
        self.tab = SESSION
        self.over = ""
        """What it says once the manager has ended and has no row any more (:meth:`show_over`)."""
        self.back = False
        """Whether it runs again by then, in a row and a view of its own."""

    def on_mount(self) -> None:
        # No super(): Textual calls the Agent view's own after this one.
        self.query_one(ViewTabs).display = self.several
        self.watch(self.app, "app_focus", self._window_in_front, init=False)
        self.call_after_refresh(self._paint_info)

    def compose_tabs(self) -> ComposeResult:
        yield ViewTabs(id="manager-tabs")

    def tabs_cells(self) -> int:
        return ViewTabs.CELLS if self.several else 0

    def compose_actions(self) -> ComposeResult:
        yield GuardedButton("Carry on", id="manager-carry-on", compact=True, variant="primary")

    def compose_bars(self) -> ComposeResult:
        yield InfoLine(id="manager-info")

    @property
    def ended(self) -> bool:
        """Whether the manager has ended, its row gone or still listed: its agents and its board
        are there, and what can be done is to start it again."""
        return bool(self.over) or (self.seat is not None and self.status.state == "exited")

    def _paint_actions(self) -> None:
        """*Carry on* is there only while the manager wraps up. One of several that has ended
        has its start alone, beside its tabs."""
        carry_on = self.query_one("#manager-carry-on", Button)
        carry_on.display = self.seat is not None and self.seat.wrapping_up and not self.ended
        carry_on.tooltip = "Take the wrap-up back: it keeps its agents, tasks and board"
        super()._paint_actions()
        if not self.ended:
            return
        for name in ("#agent-pause", "#agent-resume", "#agent-stop"):
            self.query_one(name, Button).display = False
        if self.over:
            restart = self.query_one("#agent-restart", Button)
            restart.display = not self.back
            restart.label = self._restart_words = "Start again"
        self._fit_actions()

    def show_over(self, running: int, *, back: bool) -> None:
        """The manager has ended and has no row any more, ``running`` agents of its left; or it
        runs again, in a row of its own (``back``). The board it had stays beside it. A project's
        only manager has its view as any agent has."""
        if self.seat is None or not self.is_mounted:
            return
        if back and self._busy():
            return  # its own restart: the new row's view takes this one's place
        wrapped = self.seat.wrapping_up
        name = self.status.agent.label
        words = over_words(name, running, wrapped=wrapped, back=back)
        if (words, back) == (self.over, self.back):
            return
        self.over, self.back = words, back
        self.refresh_status(self.status.model_copy(update={"state": "exited", "detail": None}))

    def pane_of(self, status: FleetAgentStatus) -> str | None:
        # Once its row has gone, so has its window, whose id may be another agent's by now.
        return None if self.over else super().pane_of(status)

    def refresh_status(self, status: FleetAgentStatus) -> None:
        if status.state != "exited":
            self.over, self.back = "", False
        super().refresh_status(status)
        if self.over and self.is_mounted:
            self.pane.placeholder = self.over
            self.pane.refresh()

    def own_running(self) -> int | None:
        if self.seat is None or not self.several:
            return None
        return running_of(self._agents, self.seat.id)

    def _paint_info(self) -> None:
        if not self.is_mounted:
            return
        wraps = self.seat.wraps if self.seat is not None else None
        for line in ("#agent-header", "#manager-info"):
            self.query_one(line, InfoLine).show_line(
                self.status,
                self.labels.labels,
                self.usage,
                named=self.named,
                task=self.current_task.words,
                word=wraps,
                short=self.seat.waits if self.seat is not None and wraps else None,
            )

    def _fit_actions(self) -> None:
        super()._fit_actions()
        if self.is_mounted:
            narrow = self.query_one("#agent-header").size.width < INFO_BESIDE
            self.set_class(self.seat is not None and narrow, "-two-rows")

    def show_seat(self, seat: ManagerSeat | None, *, several: bool) -> None:
        """What the shell's frame says of the manager itself, told to wrap up, say; and whether
        the project has several now, which gives the view its tabs or takes them away."""
        if (seat, several) == (self.seat, self.several):
            return
        self.seat, self.several = seat, several
        if not self.is_mounted:
            return
        tabs = self.query_one(ViewTabs)
        if tabs.display != several:
            tabs.display = several
            self._only_the_session()
        self._paint_info()
        self._paint_actions()
        self.call_after_refresh(self._fit_actions)  # the bar's own widths have changed

    def _only_the_session(self) -> None:
        """With no tabs the view shows the session. The board stays behind it as it is, for
        when there are several again, and the keyboard does not follow into the pane: what was
        being typed was meant for the board."""
        if self.several:
            return
        focused = self.screen.focused
        elsewhere = focused is None or self not in focused.ancestors or focused is self.pane
        self.show_tab(SESSION)
        if not elsewhere:
            self._rest_keyboard()

    def _rest_keyboard(self) -> None:
        """The keyboard on the view itself, where no key does anything and the app's own are not
        live, until the person moves it."""
        self.can_focus = True
        self.screen.set_focus(self, scroll_visible=False)

    def on_blur(self) -> None:
        # Not for another window in front: this one gets it back with that, and with nowhere
        # to put it the app's own keys would be live (``q`` quits).
        self.can_focus = not self.app.app_focus

    def _window_in_front(self, front: bool) -> None:
        """This window is in front again: Textual gives the keyboard back to what had it, also
        where that was hidden meanwhile."""
        focused = self.screen.focused if self.is_attached else None
        if not front or focused is None or self not in focused.ancestors:
            return
        if not all(node.display for node in focused.ancestors_with_self):
            self._rest_keyboard()

    def show_agents(self, agents: Sequence[FleetAgentStatus]) -> None:
        """The project's agents from the shell's frame: the board draws this manager's alone."""
        self._agents = list(agents)
        if self.seat is None:
            return  # its board, if it was ever opened, is out of sight: it is the only manager
        for board in self.query(BoardPanel):
            board.show_agents(agents_of(agents, self.seat, own_row=True))

    def takes_keys(self) -> Widget:
        """What the tab shown takes them with: the pane, or its board."""
        board = next(iter(self.query(BoardPanel)), None)
        return self.pane if self.tab == SESSION or board is None else board.takes_keys()

    def show_tab(self, tab: str, *, goes_in: bool = False) -> None:
        """*Manager* or *Board*, and with ``goes_in`` the keyboard in it. The board is built when
        it is first asked for. A project's only manager has none, however late it is asked."""
        if not self.several:
            tab = SESSION
        self.tab = tab
        tabs = self.query_one(ViewTabs)
        tabs.show(tab)
        if goes_in and self.several:
            self.screen.set_focus(tabs)  # till there is something to give it to, below
        if tab == BOARD and self.seat is not None and not self.query(BoardPanel):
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
        # Each by its own hand, not by a class: a class hides nothing until the styles are
        # next worked out, and a key typed by then went to the pane.
        self.pane.display = tab == SESSION
        for part in self.query("BoardLine, BoardPanel"):
            part.display = tab == BOARD
        self.set_class(tab == BOARD, "-board")
        if goes_in:
            self.call_after_refresh(self._go_in, tabs if self.several else self.screen.focused)

    def _go_in(self, kept: Widget | None) -> None:
        """The keyboard to what the tab shows, once that is there; not once the person has moved
        it from where it was ``kept`` for that."""
        if self.screen.focused is not kept:
            return
        if not all(board.is_mounted for board in self.query(BoardPanel)):
            self.call_after_refresh(self._go_in, kept)
            return
        self.screen.set_focus(self.takes_keys())

    @on(ViewTabs.Picked)
    def _tab_picked(self, event: ViewTabs.Picked) -> None:
        event.stop()
        self.show_tab(event.tab, goes_in=event.goes_in)

    @on(Button.Pressed, "#manager-carry-on")
    def _carry_on_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if self.seat is not None:
            self.post_message(CarryOn(self.project.id, self.seat.id))
