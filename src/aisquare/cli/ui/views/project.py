"""The Project view: Manager · Board · Settings tabs.

One ``TabbedContent`` per selected project (docs/plans/fleet-tui.md §4.2). The
Manager tab is where goal intake happens — the user types to the manager's real
Claude Code session exactly as they would to any other, so the tab is the
manager's ``TerminalPane`` and nothing more, plus a **Start manager** button
while the project has none — **Resume agents…** in its place while its manager is paused
(``fleet pause``), which ``spawn`` would refuse a second one beside. A project with no
manager and an agent at work gives the tab to that agent (NM1): its own
:class:`~aisquare.cli.ui.views.agent.AgentView` under one row that keeps the button
(:class:`ManagerTab`). The Board tab is
``cli.ui.board.BoardPanel``, the widgets of ``aisquare board -w``; Settings is the form in
this package. (An AISquare tab, ``ExplainabilityView``, sat between Board and Settings until
tracing went dormant: ``views/explainability.py`` says how to mount it again.) Personas are no
tab here: they are yours, not one project's, on Settings ▸ Personas (R27, 0.10.1).

There is no Doctor tab: the doctor is the app's, on its own page, run at start
and when that page opens — not once per project view, nor per tab activation.

The shell pushes fresh data with :meth:`ProjectView.refresh_status`. The plan
names that push ``refresh(status_snapshot)``, and Textual owns ``refresh`` on
every widget — it is the repaint, called with ``Region``s from inside the
framework — so :meth:`ProjectView.refresh` accepts a snapshot too and routes it
to ``refresh_status`` before repainting; either spelling works. On its own the
view reads the fleet service once at mount, so it also works standalone — which
is how the tests drive it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import ClassVar, Self

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Vertical
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import Button, TabbedContent, TabPane, Tabs
from textual.worker import Worker, WorkerState

from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.sidebar import ALIVE_STATES, agent_name, ordered_agents
from aisquare.cli.ui.suspended_bar import SuspendedBar
from aisquare.cli.ui.terminal import PANE_GONE, TerminalPane
from aisquare.cli.ui.theme import ACTION_BUTTON, ACTION_BUTTON_CSS
from aisquare.cli.ui.views.agent import (
    AgentRestarted,
    AgentView,
    InfoLine,
    SlotLabels,
    shown_pane,
    tell_pane,
)
from aisquare.cli.ui.views.fleet_bulk import BulkAsked
from aisquare.cli.ui.views.settings import SettingsView
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services.claude_accounts import AccountKey

SPAWN_WORKER = "spawn-manager"
"""Name of the worker that starts the manager; how its result is told apart."""


def no_manager_line(project: ProjectInfo, *, exited: FleetAgentStatus | None = None) -> str:
    """That the project has no live manager, in a few words: the first line of
    :func:`no_manager_text`, and all there is of it over an agent the tab shows meanwhile (NM1),
    where what to do about it is the button beside it."""
    name = project.root.name or project.id
    if exited is None:
        return f"{name} has no manager yet"
    if exited.state == "paused":
        return f"{name}'s manager is paused"
    status = exited.agent.exit_status
    return f"{name}'s manager exited" + (f" ({status})" if status is not None else "")


def no_manager_text(
    project: ProjectInfo, unavailable: str | None, *, exited: FleetAgentStatus | None = None
) -> Text:
    """The Manager tab's header when the project has no live manager.

    ``exited`` is a manager row that ENDED while its window still stands (#138:
    the listing keeps it so the last screen stays readable). "No manager yet"
    would be false for that project; the header says what happened and names
    both ways back — the button for a new session, the row's **Restart** for
    the same one. A PAUSED manager (``fleet pause``) is no manager that exited: the header
    says it is paused, and the way back is the resume of the project's paused agents.
    """
    name = project.root.name or project.id
    text = Text()
    text.append(f"{no_manager_line(project, exited=exited)}.\n", style="bold")
    if exited is not None and exited.state == "paused":
        text.append(
            "Its session, claims and team wait for Resume agents, which brings back every "
            f"paused agent of {name} and lifts the project's pause.",
        )
    elif exited is not None:
        text.append(
            "Start manager begins a new session. Restart on its sidebar row brings the same "
            "session back (its last screen is still there).",
        )
    else:
        text.append(
            "Start one to task this project in prose: it plans, spawns coders, testers and "
            "reviewers on the board, and reports back when the goal is met.",
        )
    if unavailable:
        text.append(f"\nfleet unavailable: {unavailable}", style="bold red")
    return text


def manager_status(agents: Sequence[FleetAgentStatus]) -> FleetAgentStatus | None:
    """The live manager among ``agents``, if any."""
    for status in agents:
        if status.agent.label == fleet_service.MANAGER_LABEL and status.agent.ended_at is None:
            return status
    return None


def exited_manager(agents: Sequence[FleetAgentStatus]) -> FleetAgentStatus | None:
    """The latest ENDED manager row among ``agents`` — listed while its window stands (#138)."""
    ended = [
        status
        for status in agents
        if status.agent.label == fleet_service.MANAGER_LABEL and status.agent.ended_at is not None
    ]
    return max(ended, key=lambda s: s.agent.ended_at or s.agent.created_at, default=None)


def stand_in(
    agents: Sequence[FleetAgentStatus], shown: FleetAgent | None = None
) -> FleetAgentStatus | None:
    """The agent the Manager tab shows while the project has no manager (NM1), or ``None``: no
    agent of it is active.

    ``shown``, the one on the tab now, as long as it is active, so that an agent started
    meanwhile never takes the pane from under a person typing into it; then the row that has its
    label, which is what a restart or a move leaves in its place; then the first active one, in
    the sidebar's order (``ordered_agents``). Active is the sidebar's ``ALIVE_STATES``, and a
    row with a pane to show (``shown_pane``): never one that exited, is lost or paused, or is
    held as another server's. Nor the manager, which has the tab itself: a row of one that a
    frame listed, and the service no longer does, is not an agent beside the button. Nor the
    captain, whose row is on the home's board and whose view is its own (``views.captain``),
    when the home is added as a project (D5).
    """
    active = [
        status
        for status in ordered_agents(agents)
        if status.agent.label != fleet_service.MANAGER_LABEL
        and status.state in ALIVE_STATES
        and status.agent.ended_at is None
        and shown_pane(status) is not None
    ]
    if shown is not None:
        active.sort(key=lambda s: (s.agent.id != shown.id, s.agent.label != shown.label))
    return next((s for s in active if not fleet_service.is_the_captains_row(s.agent)), None)


class ManagerTab(Vertical):
    """The manager's live session — or the button that starts one.

    With no manager and an agent at work, the tab is that agent's (NM1; :func:`stand_in` picks
    it): :attr:`beside`, an :class:`~aisquare.cli.ui.views.agent.AgentView` as the agent's own
    row opens, under one row of the tab's, ``-beside``: that the project has no manager, and the
    button. It is the same class on purpose. What an agent's pane does with a key, a paste or a
    click, and what keeps a tell out of a draft (``TerminalPane._typing``), has one path."""

    # ``-info``: the header shows the manager's info line
    # (:class:`~aisquare.cli.ui.views.agent.InfoLine`, the Agent view's) and is fitted as the
    # Agent view's header is — one row, its label giving way first, then cut at its end with
    # ``…``, so a long detail gives way rather than wrapping the line onto two or three rows.
    # It is the tab's one line over the pane (MH1): the team is the sidebar's to show and the
    # Board's to detail. The prose that says there is no manager wraps, as it always did.
    DEFAULT_CSS = (
        """
    ManagerTab { height: 1fr; }
    ManagerTab #manager-header { height: auto; padding: 0 1; }
    ManagerTab #manager-header.-info { text-wrap: nowrap; text-overflow: ellipsis; }
    ManagerTab #manager-bar { height: auto; }
    ManagerTab #manager-pane { height: 1fr; }
    ManagerTab > AgentView { height: 1fr; }
    """
        + ACTION_BUTTON_CSS
        # After the button's own rule, which it undoes: one row, the button at its left, where
        # the empty tab has it, and not at the right, over the agent's own Restart.
        + """
    ManagerTab.-beside #manager-bar { height: 1; }
    ManagerTab.-beside #manager-header {
        height: 1; text-wrap: nowrap; text-overflow: ellipsis;
    }
    ManagerTab.-beside #manager-bar Button { dock: left; margin: 0 0 0 1; min-width: 0; }
    """
    )

    def __init__(
        self,
        project: ProjectInfo,
        *,
        escape_key: str,
        usage: Mapping[AccountKey, float] | None = None,
        named: bool = False,
        id: str | None = None,
    ) -> None:
        super().__init__(id=id)
        self.project = project
        self.escape_key = escape_key
        self.status: FleetAgentStatus | None = None
        self.labels = SlotLabels()
        """The manager's account named as the Agent view names it, read off the UI thread."""
        self.usage: Mapping[AccountKey, float] = usage or {}
        """Agent and number → session percent USED, as the shell's slow headroom read last
        handed it."""
        self.named = named
        """Whether the header names the agent (``views.agent.info_line``'s ``named``), as the
        shell's accounts read last handed it."""
        self.agents: Sequence[FleetAgentStatus] | None = None
        """The project's agents, as the shell's last frame had them; ``None`` with no frame yet."""
        self.beside: AgentView | None = None
        """The agent shown while the project has no manager (NM1), ``None`` while none is."""
        self._left: list[AgentView] = []
        """Views that were :attr:`beside`, hidden, each to be removed once it may go
        (:meth:`_remove_left`)."""
        self._restarted: FleetAgent | None = None
        """The row a Restart or a Move of :attr:`beside`'s started, until a frame lists it
        (:meth:`_choose`)."""

    def compose(self) -> ComposeResult:
        with Container(id="manager-bar"):
            yield InfoLine(id="manager-header")
            # Guarded (``click_guard``): they come up, and move, as an agent or a manager stops,
            # under a pointer that was aimed at its pane.
            yield GuardedButton(
                "Start manager", id="start-manager", variant="primary", classes=ACTION_BUTTON
            )
            resume = GuardedButton(
                "▶ Resume agents…", id="resume-manager", variant="primary", classes=ACTION_BUTTON
            )
            resume.display = False
            yield resume
        pane = TerminalPane(
            None, escape_key=self.escape_key, placeholder=PANE_GONE, agent=True, id="manager-pane"
        )
        bar = SuspendedBar(pane, id="manager-suspended")
        yield bar
        yield pane
        yield bar.row

    def on_mount(self) -> None:
        if self.agents is None:
            self.refresh_from_service()
        else:  # handed before the mount, so its first paint is the frame's
            self.show_frame(self.agents)

    def show_frame(self, agents: Sequence[FleetAgentStatus]) -> None:
        """The shell's fresh frame of the project's agents: its manager, or an agent meanwhile."""
        self.agents = agents
        self.show(manager_status(agents), exited=exited_manager(agents))

    def show_usage(self, usage: Mapping[AccountKey, float]) -> None:
        """The accounts' session use from the shell's headroom read — never the 2 s tick."""
        if usage != self.usage:
            self.usage = usage
            self._paint_manager()
        if self.beside is not None:
            self.beside.show_usage(usage)

    def show_named(self, named: bool) -> None:
        """Whether the header names the agent, from the shell's accounts read."""
        if named != self.named:
            self.named = named
            self._paint_manager()
        if self.beside is not None:
            self.beside.show_named(named)

    @on(Worker.StateChanged)
    def _labels_answered(self, event: Worker.StateChanged) -> None:
        if self.labels.answered(event):
            self._paint_manager()

    def _paint_manager(self) -> None:
        """Repaint the header for the manager on show — the no-manager text is left as it is."""
        if self.status is not None and self.is_mounted:
            header = self.query_one("#manager-header", InfoLine)
            header.show_line(self.status, self.labels.labels, self.usage, named=self.named)

    def show_silence(self) -> None:
        """Silence mode (OA2) turned on or off: the header's mark again."""
        self.query_one("#manager-header", InfoLine).show_silence()
        if self.beside is not None:
            self.beside.show_silence()

    def refresh_from_service(self) -> None:
        """Ask the fleet service who the manager is (the standalone path)."""
        try:
            manager = fleet_service.manager_of(self.project)
        except fleet_service.FleetError as exc:
            self.show(None, unavailable=str(exc))
            return
        if manager is None:
            # A paused manager is no "no manager yet": its header says paused, and its button
            # is Resume agents, as a frame shows it (review of the #457 fold, n3).
            try:
                paused = fleet_service.paused_manager_of(self.project)
            except Exception:  # the store is briefly unavailable: the next frame says it
                paused = None
            self.show(None, exited=paused)
            return
        try:
            status = fleet_service.status_of(manager)
        except fleet_service.FleetError as exc:
            # No pane from the row itself: the store's word for where it is, which a
            # sandboxed agent writes (`fleet.resolve_place`), is never shown or typed into.
            self.show(None, unavailable=str(exc))
            return
        self.show(status)

    def show(
        self,
        status: FleetAgentStatus | None,
        *,
        unavailable: str | None = None,
        exited: FleetAgentStatus | None = None,
    ) -> None:
        """Render ``status`` — the pane when there is a manager, the button when not.

        ``exited`` is the ended manager row the snapshot still lists (#138); it
        only changes what the header above the button says — and which button: a paused
        manager's is **Resume agents…** (:class:`BulkAsked`), never **Start manager**, which
        ``spawn`` refuses beside a paused manager. A ``lost`` manager, or one
        held as another server's, keeps its header and gets no pane
        (:func:`~aisquare.cli.ui.views.agent.shown_pane`): after a reboot or a
        ``kill-server`` its id is the next server's, most often ANOTHER project's
        manager, and this tab showed that one and typed into it.

        With no manager, an agent of :attr:`agents` that is active has the tab
        (:meth:`_choose`), the header and the button in one row over it. Not while the fleet
        is ``unavailable``: the reason is the header's to say.
        """
        self.status = status
        header = self.query_one("#manager-header", InfoLine)
        button = self.query_one("#start-manager", Button)
        pane = self.query_one("#manager-pane", TerminalPane)
        header.set_class(status is not None, "-info")
        resume = self.query_one("#resume-manager", Button)
        paused = status is None and exited is not None and exited.state == "paused"
        resume.display = paused
        chosen = self._choose() if status is None and unavailable is None else None
        self.set_class(chosen is not None, "-beside")
        button.compact = resume.compact = chosen is not None
        self._show_beside(chosen)
        if status is None:
            header.show_text(
                no_manager_text(self.project, unavailable, exited=exited)
                if chosen is None
                else Text(no_manager_line(self.project, exited=exited), style="bold")
            )
            button.display = not paused
            pane.display = False
            if pane.pane_id is not None:
                pane.attach(None)
            self._hand_on_keyboard(pane, button, resume)
            return
        header.show_line(status, self.labels.labels, self.usage, named=self.named)
        self.labels.ask(self)
        button.display = False
        pane.display = True
        pane.label = status.agent.label
        if (wanted := shown_pane(status)) != pane.pane_id:
            if wanted is not None:
                # The row's own server, where its spawn said it listened: `-L` by the name
                # alone, from another TMUX_TMPDIR, shows and types into another's %N.
                pane.server = TmuxServer(status.agent.tmux_socket).at(status.socket_at)
            pane.attach(wanted)
        tell_pane(pane, status)
        self._hand_on_keyboard(pane, button, resume)

    def _hand_on_keyboard(self, *places: Widget) -> None:
        """The keyboard, from the one of ``places`` that had it and is hidden now to the one
        shown instead: from the pane of a manager that went to the button that brings one back,
        and from there to the pane of the manager that came (a restart, a resume, *Restart
        agents*, one rlx brought back). Textual looks for the next among the hidden one's
        siblings, and the buttons are in a bar of their own: the keyboard was nowhere, where the
        app's keys are live, and the next ``q`` quit (#147)."""
        focused = self.screen.focused
        if focused in places and not focused.display:
            self.screen.set_focus(next((place for place in places if place.display), None))

    # --- the agent shown while there is no manager (NM1) ---------------------------------------

    def _kept(self, view: AgentView) -> bool:
        """Whether ``view`` has something to finish, and is not to be removed: its Restart, Pause
        or Move still runs, whose answer a removed view never hears (``FleetApp._views_left``),
        or a dialog is up, which may be its own question and gives the keyboard back to it."""
        return view.acting or self.app.screen is not self.screen

    def _choose(self) -> FleetAgentStatus | None:
        """The agent to show now (:func:`stand_in`), :attr:`beside`'s own for as long as that
        view is :meth:`_kept`.

        A restart's new row is waited for through one frame: the frame that lands as the
        restart ends may have been read before it, and without the row in it the tab went to
        another agent and stayed there.
        """
        view, agents = self.beside, self.agents or ()
        if view is None:
            return stand_in(agents)
        shown = view.status.agent
        same = next((s for s in agents if s.agent.id == shown.id), view.status)
        if self._kept(view):
            return same
        started, self._restarted = self._restarted, None
        if started is not None and all(s.agent.id != started.id for s in agents):
            return same
        return stand_in(agents, started or shown)

    @on(AgentRestarted)
    def _beside_restarted(self, event: AgentRestarted) -> None:
        """Not stopped here: the shell says it, as for an agent's own view."""
        self._restarted = event.agent

    def _show_beside(self, status: FleetAgentStatus | None) -> None:
        """Show ``status``'s agent under the header, or no agent (``None``).

        The view is the agent's own and stays with it; another agent gets another view. The
        keyboard goes with an agent that was restarted, as its own view's does (#147). It never
        goes from one agent to the next, or to the manager: what was being typed was for the
        one that left. It goes to the tabs, and not to the sidebar or to nothing, where the
        app's keys are live and the next ``q`` would quit (#147)."""
        if self._left:
            self.call_after_refresh(self._remove_left)
        view = self.beside
        if view is not None and status is not None and view.status.agent.id == status.agent.id:
            if status != view.status:
                view.refresh_status(status)
            return
        follow = False
        if view is not None:
            focused = self.screen.focused
            if focused is not None and view in focused.ancestors_with_self:
                follow = status is not None and status.agent.label == view.status.agent.label
                tabs = next((up for up in self.ancestors if isinstance(up, TabbedContent)), None)
                self.screen.set_focus(tabs.query(Tabs).first() if tabs is not None else None)
            view.display = False
            self._left.append(view)
            self.call_after_refresh(self._remove_left)
        self.beside = None
        if status is not None:
            self.beside = AgentView(
                status, escape_key=self.escape_key, usage=self.usage, named=self.named
            )
            self.mount(self.beside)
            if follow:
                self.beside.focus_pane()

    def _remove_left(self) -> None:
        """Remove the views no longer shown, hidden first, and removed after a refresh, so a
        pane ends a mouse gesture it was in (``TerminalPane.on_hide``). One that is
        :meth:`_kept` goes at a later frame."""
        going = [view for view in self._left if not self._kept(view)]
        self._left = [view for view in self._left if view not in going]
        for view in going:
            view.remove()

    @on(TerminalPane.SuspendedChanged, "#manager-pane")
    def _suspended_changed(self, event: TerminalPane.SuspendedChanged) -> None:
        """The manager became suspended, or stopped being so: the bar over its pane (CZ1)."""
        event.stop()
        self.query_one("#manager-suspended", SuspendedBar).show(event.suspended)

    @on(TerminalPane.ResumeAsked, "#manager-pane")
    def _resume_asked(self, event: TerminalPane.ResumeAsked) -> None:
        """Enter in the manager's pane while it is suspended: the bar's Resume."""
        event.stop()
        self.query_one("#manager-suspended", SuspendedBar).resume()

    @on(Button.Pressed, "#resume-manager")
    def _resume_manager(self, event: Button.Pressed) -> None:
        """*Resume agents…*: the shell asks, for this project, as its card's menu has it ask."""
        event.stop()
        self.post_message(BulkAsked("resume", self.project.id))

    @on(Button.Pressed, "#start-manager")
    def _start_manager(self) -> None:
        """Spawn the manager off the UI thread; the result arrives as a worker state."""
        self.query_one("#start-manager", Button).disabled = True
        # Measured here, on the UI thread, and handed to the worker: a widget's
        # size is read off the compositor, which is not thread-safe.
        size = self._pane_size()
        # exit_on_error=False: a FleetError is an answer to show, not a crash.
        self.run_worker(
            lambda: self._spawn_manager(size),
            name=SPAWN_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def _spawn_manager(self, size: tuple[int, int] | None) -> fleet_service.SpawnReceipt:
        # The window is born the size of the pane that is about to show it
        # (#149): Claude Code's diff panel opens by itself past 144 columns, and
        # a window spawned at the old 200x50 default grew one before the pane's
        # first resize could shrink it — a panel the UI then could not close.
        return fleet_service.spawn(self.project, "manager", size=size)

    def _pane_size(self) -> tuple[int, int] | None:
        """The size the manager pane will have; ``None`` before the tab has one (the default).

        Read off the tab, not the pane: the button that asks only shows while
        the pane is hidden (:meth:`show`), and a hidden widget has no size. The
        pane takes the tab's full width — the number #149 is about — and the
        rows under the header's one; that height is an estimate, which the pane's
        first attach corrects (``TerminalPane._sync_size``).
        """
        width, height = self.content_size
        return (width, height - 1) if width > 0 and height > 1 else None

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.name != SPAWN_WORKER:
            return
        if event.state is WorkerState.SUCCESS:
            receipt = event.worker.result
            if isinstance(receipt, fleet_service.SpawnReceipt):
                # Named as the Spawn dialog's toast names it (app.py's ``spawn_finished``): no
                # agent id, tmux session or pane id, which are nobody's words but tmux's (Q2;
                # finding 5 of #4295: with the Manager tab as home, this is the toast most see).
                named = agent_name(receipt.agent.label, self.project)
                self.notify(f"✓ spawned {named}", timeout=6, markup=False)
                for note in receipt.notes:
                    done = note in receipt.shared
                    self.notify(
                        note,
                        severity="information" if done else "warning",
                        timeout=8,
                        markup=False,
                    )
            self.refresh_from_service()
        elif event.state is WorkerState.ERROR:
            self.notify(
                f"could not start the manager: {event.worker.error}",
                severity="error",
                timeout=8,
                markup=False,
            )
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self.query_one("#start-manager", Button).disabled = False


class ProjectView(TabbedContent):
    """One project: its manager's pane first, then the board and settings.

    ``usage`` is the shell's last per-account session use (``limit_by_account``),
    so a view opened between two headroom reads shows the figure at once; ``named`` is the
    shell's :attr:`FleetApp.agents_named`, handed on the same way.
    """

    TAB_IDS: ClassVar[tuple[str, ...]] = (
        "tab-manager",
        "tab-board",
        "tab-settings",
    )

    def __init__(
        self,
        project: ProjectInfo,
        *,
        id: str | None = None,
        refresh_seconds: float = 2.0,
        usage: Mapping[AccountKey, float] | None = None,
        named: bool = False,
    ) -> None:
        super().__init__(id=id)
        self.project = project
        self.refresh_seconds = refresh_seconds
        # TabbedContent composes ITSELF from the panes handed to it — this is
        # what `with TabbedContent(): yield TabPane(...)` does at compose time,
        # so a subclass adds its panes here rather than overriding compose().
        escape_key = fleet_service.settings().escape_key
        self.manager_tab = ManagerTab(
            project, escape_key=escape_key, usage=usage, named=named, id="manager-tab"
        )
        panes = (
            TabPane("Manager", self.manager_tab, id="tab-manager"),
            TabPane(
                "Board",
                BoardPanel(project, interval=refresh_seconds, id="board-panel"),
                id="tab-board",
            ),
            TabPane("Settings", SettingsView(project, id="project-settings"), id="tab-settings"),
        )
        for pane in panes:
            self.compose_add_child(pane)
        self._pending: list[FleetAgentStatus] | None = None
        """A snapshot pushed before the tabs mounted, applied at mount."""
        self._fleet_paused = False
        """Whether the project's ``fleet-paused`` signal read on in the last frame."""

    def refresh_project(self, project: ProjectInfo) -> None:
        """Take the project as the store has it now — renamed from a card or the CLI, say.

        The Settings tab shows its nickname and codename, so it is handed the fresh
        row too; the other tabs read only the id and root, which do not change.
        """
        self.project = project
        for settings in self.query(SettingsView):
            settings.show_project(project)

    def show_silence(self) -> None:
        """Silence mode (OA2) turned on or off: every needs-you mark the view draws again, from
        what it holds (the Manager tab's header, the Board). No read, no bell."""
        for tab in self.query(ManagerTab):
            tab.show_silence()
        for board in self.query(BoardPanel):
            board.show_silence()

    def refresh_status(
        self, agents: Sequence[FleetAgentStatus], *, fleet_paused: bool = False
    ) -> None:
        """Take the shell's fresh snapshot of this project's agents.

        The Manager tab shows the manager; the Settings tab, the tmux attach command, and
        Pause / Resume by what they would act on (``fleet_paused``: the project's signal
        reads on); the Board, what needs the person (``services.needs``, as the sidebar
        reads it from this same frame). Safe before mount: the snapshot waits for the tabs and
        lands then.
        """
        self._fleet_paused = fleet_paused
        if not self.query(ManagerTab):
            self._pending = self.manager_tab.agents = list(agents)
            return
        self.manager_tab.show_frame(list(agents))
        for settings in self.query(SettingsView):
            settings.show_agents(agents, fleet_paused=fleet_paused)
        for board in self.query(BoardPanel):
            board.show_agents(agents)

    def show_usage(self, usage: Mapping[AccountKey, float]) -> None:
        """The accounts' session use from the shell's slow headroom read, for the Manager tab."""
        for tab in self.query(ManagerTab):
            tab.show_usage(usage)

    def show_named(self, named: bool) -> None:
        """Whether the Manager tab's header names the agent, from the shell's accounts read."""
        for tab in self.query(ManagerTab):
            tab.show_named(named)

    def on_mount(self) -> None:
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self.refresh_status(pending, fleet_paused=self._fleet_paused)

    def refresh(
        self,
        *regions: Region | Sequence[FleetAgentStatus],
        repaint: bool = True,
        layout: bool = False,
        recompose: bool = False,
    ) -> Self:
        """Textual's repaint — and the shell's push, when handed an agent snapshot.

        ``Region`` is a tuple, so it is told apart first; anything else in
        ``regions`` is a snapshot for :meth:`refresh_status`. A bare
        ``refresh()`` stays exactly the framework's.
        """
        real: list[Region] = []
        for item in regions:
            if isinstance(item, Region):
                real.append(item)
            else:
                self.refresh_status(item)
        return super().refresh(*real, repaint=repaint, layout=layout, recompose=recompose)
