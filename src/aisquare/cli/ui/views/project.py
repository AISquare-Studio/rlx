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
from typing import TYPE_CHECKING, ClassVar, Self

from rich.cells import cell_len
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.containers import Container, Vertical
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import Button, Tab, TabbedContent, TabPane, Tabs
from textual.worker import Worker, WorkerState

from aisquare.cli.ui import icons, names
from aisquare.cli.ui.board import BoardPanel
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.manager_dialogs import AddManager, CarryOn
from aisquare.cli.ui.managers import ManagerSeat, grouped, is_up, seat_of
from aisquare.cli.ui.project_code import ask_and_press_again
from aisquare.cli.ui.sidebar import ALIVE_STATES, agent_name, ordered_agents
from aisquare.cli.ui.suspended_bar import SuspendedBar
from aisquare.cli.ui.terminal import PANE_GONE, TerminalPane
from aisquare.cli.ui.theme import ACTION_BUTTON, ACTION_BUTTON_CSS
from aisquare.cli.ui.ticks import whole
from aisquare.cli.ui.views.agent import (
    RESTART_ENDS_IT,
    AgentRestarted,
    AgentView,
    InfoLine,
    RestartUnlisted,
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

if TYPE_CHECKING:
    from aisquare.cli.ui.views.bossman import BossmanTab

SPAWN_WORKER = "spawn-manager"
"""Name of the worker that starts the manager; how its result is told apart."""
MANAGER_VIA = "Spawn manager"
"""Where a person pressed it (``fleet.PersonsPress.via``)."""

SHARED_TABS = ("Project board", "Settings")
"""The tabs after Bossman's, in a project with several managers."""


def no_manager_line(project: ProjectInfo, *, exited: FleetAgentStatus | None = None) -> str:
    """That the project has no live manager, in a few words: the first line of
    :func:`no_manager_text`, and all there is of it over an agent the tab shows meanwhile (NM1),
    where what to do about it is the button beside it."""
    name = project.root.name or project.id
    if exited is None:
        return f"{name} has no manager yet"
    if exited.runs_unlisted:
        return f"{name}'s manager {fleet_service.RUNS_UNLISTED_DETAIL}"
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
    if exited is not None and exited.runs_unlisted:
        text.append(RESTART_ENDS_IT)
    elif exited is not None and exited.state == "paused":
        text.append(
            "Its session, claims and team wait for Resume agents, which brings back every "
            f"paused agent of {name} and lifts the project's pause.",
        )
    elif exited is not None:
        text.append(
            f"Start {names.said('manager')} begins a new session. Restart on its sidebar row "
            "brings the same session back (its last screen is still there).",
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
        if status.agent.is_manager and status.agent.ended_at is None:
            return status
    return None


def exited_manager(agents: Sequence[FleetAgentStatus]) -> FleetAgentStatus | None:
    """The latest ENDED manager row among ``agents`` — listed while its window stands (#138)."""
    ended = [
        status for status in agents if status.agent.is_manager and status.agent.ended_at is not None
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


def _displayed(widget: Widget) -> bool:
    """Whether nothing hides ``widget``: neither itself nor anything it is in."""
    return all(node.display for node in widget.ancestors_with_self if isinstance(node, Widget))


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
    ManagerTab #carry-on-manager { display: none; min-width: 0; dock: right; }
    ManagerTab.-wraps #manager-bar { height: 1; }
    ManagerTab.-wraps #carry-on-manager { display: block; }
    """
    )

    HOLDS: ClassVar[str] = fleet_service.MANAGER_LABEL
    """The label of the agent whose tab this is."""

    def start_words(self) -> str:
        """Its button's words, by the name its person picked (NT1)."""
        return f"Start {names.said('manager')}"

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
        self._runs_still: FleetAgentStatus | None = None
        """Its manager that is down by these files and runs all the same: *Restart…* is its."""
        self.beside: AgentView | None = None
        """The agent shown while the project has no manager (NM1), ``None`` while none is."""
        self._left: list[AgentView] = []
        """Views that were :attr:`beside`, hidden, each to be removed once it may go
        (:meth:`_remove_left`)."""
        self._restarted: FleetAgent | None = None
        """The row a Restart or a Move of :attr:`beside`'s started, until a frame lists it
        (:meth:`_choose`)."""
        self.changed_hands = False
        """Whether the tab went from one agent, or the manager, to another by itself, and the
        person has not been in the new one's pane, or away and back, since. A paste no widget
        took is not for that one (``FleetApp.on_paste``)."""
        self._held_by: str | None = None
        """The label whose pane the tab showed last."""
        self._waits_for: str | None = None
        """The label whose return takes the keyboard, which waits on the tabs meanwhile
        (:meth:`_rest_keyboard`); ``None`` once it is anywhere else."""

    def compose(self) -> ComposeResult:
        with Container(id="manager-bar"):
            yield InfoLine(id="manager-header")
            # Guarded (``click_guard``): they come up, and move, as an agent or a manager stops,
            # under a pointer that was aimed at its pane.
            yield GuardedButton(
                self.start_words(), id="start-manager", variant="primary", classes=ACTION_BUTTON
            )
            resume = GuardedButton(
                "▶ Resume agents…", id="resume-manager", variant="primary", classes=ACTION_BUTTON
            )
            resume.display = False
            yield resume
            # The last of several to wrap up: its project's page is the one-manager page again.
            yield GuardedButton("Carry on", id="carry-on-manager", variant="primary", compact=True)
        pane = TerminalPane(
            None, escape_key=self.escape_key, placeholder=PANE_GONE, agent=True, id="manager-pane"
        )
        bar = SuspendedBar(pane, id="manager-suspended")
        yield bar
        yield pane
        yield bar.row

    def on_mount(self) -> None:
        self.watch(self.screen, "focused", self._keyboard_moved, init=False)
        self.watch(self.app, "app_focus", self._window_in_front, init=False)
        names.follow(self, self._names_changed)
        if self.agents is None:
            self.refresh_from_service()
        else:  # handed before the mount, so its first paint is the frame's
            self.show_frame(self.agents)

    def _names_changed(self) -> None:
        start = self.query_one("#start-manager", Button)
        names.reword(self.start_words(), start)
        if self.agents is not None:
            self.show_frame(self.agents)

    def show_frame(self, agents: Sequence[FleetAgentStatus]) -> None:
        """The shell's fresh frame of the project's agents: its manager, or an agent meanwhile."""
        self.agents = agents
        status, exited = self.its_rows(agents)
        self.show(status, exited=exited)

    def its_rows(
        self, agents: Sequence[FleetAgentStatus]
    ) -> tuple[FleetAgentStatus | None, FleetAgentStatus | None]:
        """The row of the agent whose tab this is, and its ended one while that is listed."""
        return manager_status(agents), exited_manager(agents)

    def words_without(self, unavailable: str | None, exited: FleetAgentStatus | None) -> Text:
        """What the tab says while that agent does not run."""
        return no_manager_text(self.project, unavailable, exited=exited)

    def its_agent(self) -> FleetAgent | None:
        """That agent as the fleet service has it (the standalone path)."""
        return fleet_service.manager_of(self.project)

    def its_paused(self) -> FleetAgentStatus | None:
        return fleet_service.paused_manager_of(self.project)

    def stands_in(self) -> bool:
        """Whether another agent has the tab while that one does not run (NM1)."""
        return True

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
        if self.status is not None and whole(self):
            self._paint_line(self.status)

    def _paint_line(self, status: FleetAgentStatus) -> None:
        """The manager's info line, and *Carry on* beside it while the last of several wraps up."""
        seat = seat_of((), status)
        self.set_class(seat is not None, "-wraps")
        self.query_one("#manager-header", InfoLine).show_line(
            status,
            self.labels.labels,
            self.usage,
            named=self.named,
            word=seat.wraps if seat is not None else None,
            short=seat.waits if seat is not None else None,
        )

    def show_silence(self) -> None:
        """Silence mode (OA2) turned on or off: the header's mark again."""
        if not whole(self):
            return
        self.query_one("#manager-header", InfoLine).show_silence()
        if self.beside is not None:
            self.beside.show_silence()

    def refresh_from_service(self) -> None:
        """Ask the fleet service who the manager is (the standalone path)."""
        try:
            manager = self.its_agent()
        except fleet_service.FleetError as exc:
            self.show(None, unavailable=str(exc))
            return
        if manager is None:
            # A paused manager is no "no manager yet": its header says paused, and its button
            # is Resume agents, as a frame shows it (review of the #457 fold, n3).
            try:
                paused = self.its_paused()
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
        self.remove_class("-wraps")
        resume = self.query_one("#resume-manager", Button)
        paused = status is None and exited is not None and exited.state == "paused"
        resume.display = paused
        self._runs_still = exited if paused and exited and exited.runs_unlisted else None
        names.reword("▶ Resume agents…" if self._runs_still is None else "↺ Restart…", resume)
        chosen = self._choose() if status is None and unavailable is None else None
        self.set_class(chosen is not None, "-beside")
        button.compact = resume.compact = chosen is not None
        self._note_who_holds(status or chosen)
        self._show_beside(chosen)
        if status is None:
            header.show_text(
                self.words_without(unavailable, exited)
                if chosen is None
                else Text(no_manager_line(self.project, exited=exited), style="bold")
            )
            if self._keyboard_in(pane):
                self._rest_keyboard(self.HOLDS)
            button.display = not paused
            pane.display = False
            if pane.pane_id is not None:
                pane.attach(None)
            return
        self._paint_line(status)
        self.labels.ask(self)
        button.display = False
        pane.display = True
        pane.label = names.shown_as(status.agent)
        if (wanted := shown_pane(status)) != pane.pane_id:
            if wanted is not None:
                # The row's own server, where its spawn said it listened: `-L` by the name
                # alone, from another TMUX_TMPDIR, shows and types into another's %N.
                pane.server = TmuxServer(status.agent.tmux_socket).at(status.socket_at)
            pane.attach(wanted)
        tell_pane(pane, status)
        self._keyboard_back()

    # --- where the keyboard is ------------------------------------------------------------------
    #
    # Whatever the tab shows next, the keyboard is in the pane of the agent shown, on the tabs,
    # or where the person put it. Never nowhere: the app's own keys are live there, and the next
    # ``q`` typed at an agent quits (#147). Textual moves it off a widget that is greyed (a
    # Restart, a Pause, *Start manager*), hidden or removed: to a button beside it, greyed next
    # or hidden with it (*Move*), else to nothing, from where the sidebar takes it as a dialog
    # closes. Left with nobody from elsewhere, it is not this tab's to place.

    @property
    def _in_view(self) -> bool:
        """Whether the project's page is the one shown, and this its tab."""
        return _displayed(self)

    def _keyboard_in(self, widget: Widget) -> bool:
        focused = self.screen.focused
        return focused is not None and widget in focused.ancestors_with_self

    def _keyboard_moved(self, before: Widget | None, now: Widget | None) -> None:
        """The screen's keyboard moved: heard as it does, so nothing is typed in between."""
        if not self.is_attached:
            return
        if not self.app.app_focus:
            # Another window is in front: Textual holds it nowhere until this one is again.
            if before is not None and not isinstance(before, Tabs):
                self._waits_for = self._whose(before)
        elif now is not None and (self not in now.ancestors or _displayed(now)):
            if before is not None or not isinstance(now, Tabs):  # else it was put back there
                self._waits_for = None
            if isinstance(now, TerminalPane) and self in now.ancestors:
                self.changed_hands = False
        elif self._in_view and (before is None or self in before.ancestors):
            whose = self._waits_for if before is None else self._whose(before)
            if now is None:
                self._rest_keyboard(whose)
            else:  # not from in here: Textual still has ``now``'s Focus to send
                self.call_next(self._keyboard_off, now, whose)

    def _whose(self, widget: Widget) -> str | None:
        """The label of the agent ``widget`` of this tab is about; ``None`` for one elsewhere."""
        for node in widget.ancestors_with_self:
            if isinstance(node, AgentView):
                return node.status.agent.label if self in node.ancestors else None
            if node is self:
                return self.HOLDS
        return None

    def _rest_keyboard(self, whose: str | None) -> None:
        """The keyboard on the page's tabs, where no key does anything but switch them, until
        ``whose`` agent is back (:meth:`_keyboard_back`) or the person moves it. Not on the
        button: the Enter of a sentence typed at a manager that ended started another beside
        the one coming back."""
        tabbed = next((up for up in self.ancestors if isinstance(up, TabbedContent)), None)
        self.screen.set_focus(tabbed.query(Tabs).first() if tabbed is not None else None)
        self._waits_for = whose

    def _keyboard_off(self, widget: Widget, whose: str | None) -> None:
        if self.screen.focused is widget and self._in_view:
            self._rest_keyboard(whose)

    def _keyboard_back(self) -> None:
        """The keyboard into the pane of the agent it waits for, if that one is shown now."""
        if self._waits_for is None or not self.app.app_focus or not self._in_view:
            return
        view = self.beside
        if self.status is not None:
            label, pane = self.status.agent.label, self.query_one("#manager-pane", TerminalPane)
        elif view is not None and view.is_mounted and not view.acting:
            label, pane = view.status.agent.label, view.pane
        else:
            return
        if label == self._waits_for:
            self.screen.set_focus(pane)

    def _window_in_front(self, front: bool) -> None:
        """This window is in front again: Textual gave the keyboard back to the widget that had
        it, unless that one went meanwhile. The agent it waits for may have come meanwhile."""
        if not front or not self.is_attached or self._waits_for is None:
            return
        if self._in_view:
            if self.screen.focused is None:
                self._rest_keyboard(self._waits_for)
            self._keyboard_back()
        elif self.screen.focused is None:
            # Another tab came in front meanwhile, as the board does for a second manager.
            tabbed = next((up for up in self.ancestors if isinstance(up, TabbedContent)), None)
            if tabbed is not None and _displayed(tabbed):
                self._rest_keyboard(None)

    def _note_who_holds(self, status: FleetAgentStatus | None) -> None:
        if status is None:
            return  # an empty page: whoever comes next is told from the last one shown
        label = status.agent.label
        if self._held_by not in (None, label) and self._in_view:
            self.changed_hands = True
        self._held_by = label

    def on_show(self) -> None:
        """Opened, or gone back to: what it shows is what the person came to."""
        self.changed_hands = False

    def on_hide(self) -> None:
        self._waits_for = None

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
        if not self.stands_in():
            return None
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
        """Not stopped here: the shell says it, as for an agent's own view. Kept only from the
        view on the tab: a manager may have taken it meanwhile."""
        if self.beside is not None and self.beside.status.agent.id == event.replaced.id:
            self._restarted = event.agent

    def _show_beside(self, status: FleetAgentStatus | None) -> None:
        """Show ``status``'s agent under the header, or no agent (``None``).

        The view is the agent's own and stays with it; another agent gets another view. The
        keyboard goes with an agent that was restarted or moved, as its own view's does (#147).
        It never goes from one agent to the next, or to the manager: what was being typed was
        for the one that left. It rests on the tabs (:meth:`_rest_keyboard`)."""
        if self._left:
            self.call_after_refresh(self._remove_left)
        view = self.beside
        if view is not None and status is not None and view.status.agent.id == status.agent.id:
            if status != view.status:
                view.refresh_status(status)
            return
        if view is not None:
            if self._keyboard_in(view):
                self._rest_keyboard(view.status.agent.label)
            view.display = False
            self._left.append(view)
            self.call_after_refresh(self._remove_left)
        self.beside = None
        if status is not None:
            self.beside = AgentView(
                status, escape_key=self.escape_key, usage=self.usage, named=self.named
            )
            self.mount(self.beside)
            self.beside.call_after_refresh(self._keyboard_back)  # it has no pane before

    def _remove_left(self) -> None:
        """Remove the views no longer shown, hidden first, and removed after a refresh, so a
        pane ends a mouse gesture it was in (``TerminalPane.on_hide``). One that is
        :meth:`_kept` goes at a later frame. With the tab gone, they went with it."""
        if not whole(self):
            return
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
        """*Resume agents…*: the shell asks, for this project, as its card's menu has it ask. Or
        *Restart…*, of a manager that runs in a window these files know nothing of."""
        event.stop()
        if self._runs_still is not None:
            self.post_message(RestartUnlisted(self._runs_still))
            return
        self.post_message(BulkAsked("resume", self.project.id))

    @on(Button.Pressed, "#carry-on-manager")
    def _carry_on(self, event: Button.Pressed) -> None:
        event.stop()
        if self.status is not None:
            self.post_message(CarryOn(self.project.id, self.status.agent.label))

    @on(Button.Pressed, "#start-manager")
    def _start_manager(self) -> None:
        self.start(self.its_press())

    def start(self, press: fleet_service.PersonsPress) -> None:
        """Spawn the agent off the UI thread, as the person's ``press`` (auto admission holds
        neither a manager nor Bossman); the result arrives as a worker state."""
        self.query_one("#start-manager", Button).disabled = True
        # Measured here, on the UI thread, and handed to the worker: a widget's
        # size is read off the compositor, which is not thread-safe.
        size = self._pane_size()
        # exit_on_error=False: a FleetError is an answer to show, not a crash.
        self.run_worker(
            lambda: self.spawned(size, press),
            name=SPAWN_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def spawned(
        self, size: tuple[int, int] | None, press: fleet_service.PersonsPress
    ) -> fleet_service.SpawnReceipt | None:
        # The window is born the size of the pane that is about to show it
        # (#149): Claude Code's diff panel opens by itself past 144 columns, and
        # a window spawned at the old 200x50 default grew one before the pane's
        # first resize could shrink it — a panel the UI then could not close.
        return fleet_service.spawn(self.project, "manager", size=size, press=press)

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
            self.asked_to_start(receipt)
            if isinstance(receipt, fleet_service.SpawnReceipt):
                # Named as the Spawn dialog's toast names it (app.py's ``spawn_finished``): no
                # agent id, tmux session or pane id, which are nobody's words but tmux's (Q2;
                # finding 5 of #4295: with the Manager tab as home, this is the toast most see).
                named = agent_name(names.shown_as(receipt.agent), self.project)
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
        elif isinstance(event.worker.error, fleet_service.ProjectAsked):
            self.asks_first()
            ask_and_press_again(self.app, event.worker.error, self.start)
        elif event.state is WorkerState.ERROR:
            self.not_started(event.worker.error)
        if event.state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self.query_one("#start-manager", Button).disabled = False

    def asked_to_start(self, receipt: object) -> None:
        """What came of :meth:`start`, which no error ended."""

    @staticmethod
    def its_press() -> fleet_service.PersonsPress:
        """Its person's, who pressed its button or, Bossman's, opened its tab."""
        return fleet_service.PersonsPress(via=MANAGER_VIA)

    def asks_first(self) -> None:
        """The person is asked about the project's own code, and nothing has started."""

    def not_started(self, error: BaseException | None) -> None:
        self.notify(
            f"could not start the manager: {error}", severity="error", timeout=8, markup=False
        )


class ProjectView(TabbedContent):
    """One project: its manager's pane first, then the board and settings.

    ``usage`` is the shell's last per-account session use (``limit_by_account``),
    so a view opened between two headroom reads shows the figure at once; ``named`` is the
    shell's :attr:`FleetApp.agents_named`, handed on the same way.
    """

    DEFAULT_CSS = """
    ProjectView { layers: default above; }
    ProjectView > #add-manager { layer: above; position: absolute; width: auto; min-width: 0;
                                 height: 1; background: transparent;
                                 display: none; }
    ProjectView.-managers > #add-manager { display: block; }
    """

    TAB_IDS: ClassVar[tuple[str, ...]] = (
        "tab-manager",
        "tab-board",
        "tab-settings",
    )
    """Those of a project with one manager. With several, *Bossman* is first, and there is no
    *Manager*."""

    def __init__(
        self,
        project: ProjectInfo,
        *,
        id: str | None = None,
        refresh_seconds: float = 2.0,
        usage: Mapping[AccountKey, float] | None = None,
        named: bool = False,
        seats: Sequence[ManagerSeat] = (),
        bossman_up: bool = False,
    ) -> None:
        # Several managers: it opens on Bossman's tab while it runs, else on the board they
        # share, as it has no Manager tab.
        several = "tab-bossman" if bossman_up else "tab-board"
        super().__init__(id=id, initial=several if grouped(seats) else "")
        self.project = project
        self.refresh_seconds = refresh_seconds
        # TabbedContent composes ITSELF from the panes handed to it — this is
        # what `with TabbedContent(): yield TabPane(...)` does at compose time,
        # so a subclass adds its panes here rather than overriding compose().
        escape_key = fleet_service.settings().escape_key
        self.manager_tab = ManagerTab(
            project, escape_key=escape_key, usage=usage, named=named, id="manager-tab"
        )
        self.bossman_tab: BossmanTab | None = None
        """The tab of the agent who talks to all the managers, while there are several."""
        self._pressed_on: tuple[Widget, Tab] | None = None
        """Where a mouse button went down on the tabs' row."""
        panes = (
            *((self._bossman_pane(),) if grouped(seats) else ()),
            TabPane(names.called("manager"), self.manager_tab, id="tab-manager"),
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
        self.seats: tuple[ManagerSeat, ...] = tuple(seats)
        """The project's managers: with two or more, its Board is the one they share, and each
        manager's own view and board are its row's (``views/manager.py``)."""
        self._drawn = False
        """The tabs are there to change (``is_mounted`` says so only once ``on_mount`` is over)."""
        self._fleet_paused = False
        """Whether the project's ``fleet-paused`` signal read on in the last frame."""

    def _bossman_pane(self) -> TabPane:
        """A new first tab, for Bossman: handed what the Manager tab was last handed."""
        from aisquare.cli.ui.views.bossman import BossmanTab  # lazy: a kind of ManagerTab

        manager = self.manager_tab
        tab = BossmanTab(
            self.project,
            escape_key=manager.escape_key,
            usage=manager.usage,
            named=manager.named,
            id="bossman-tab",
        )
        tab.agents = manager.agents
        self.bossman_tab = tab
        return TabPane(tab.called, tab, id="tab-bossman")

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
            if self.bossman_tab is not None:
                self.bossman_tab.agents = self._pending
            return
        self.manager_tab.show_frame(list(agents))
        if self.bossman_tab is not None and self.bossman_tab.is_mounted:
            self.bossman_tab.show_frame(list(agents))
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
        self.mount(Button(self._add_words(), id="add-manager", compact=True))
        names.follow(self, self._names_changed)
        if self._pending is not None:
            pending, self._pending = self._pending, None
            self.refresh_status(pending, fleet_paused=self._fleet_paused)
        self._drawn = True
        seats, self.seats = self.seats, ()
        self.show_managers(seats)

    @staticmethod
    def _add_words() -> str:
        return f"{icons.SPAWN_ICON} Add {names.said('manager')}"

    def _names_changed(self) -> None:
        self.get_tab("tab-manager").label = names.called("manager")
        self.show_names()
        self._place_add()

    def on_resize(self) -> None:
        self._place_add()

    def _place_add(self) -> None:
        """*Add manager* on the tabs' row, at its right. Names a person picked can be long: there
        it says less, so that it covers no tab, and its tooltip says the whole."""
        whole = self._add_words()
        shorter = (f"{icons.SPAWN_ICON} Add", icons.SPAWN_ICON) if names.drawn().names else ()
        first = self.bossman_tab.called if self.bossman_tab is not None else ""
        free = self.size.width - sum(cell_len(tab) + 2 for tab in (first, *SHARED_TABS))
        fits = (words for words in (whole, *shorter) if cell_len(words) + 2 <= free)
        words = next(fits, shorter[-1] if shorter else whole)
        for button in self.query("#add-manager").results(Button):
            names.reword(words, button)
            button.tooltip = None if words == whole else f"Add {names.said('manager')}"
            button.styles.offset = (max(0, self.size.width - cell_len(words) - 2), 0)

    @property
    def home_tab(self) -> str:
        """The tab this project's home is: its manager's; with several, Bossman's while it runs,
        else the board they share, as to open Bossman's tab is to start it."""
        if not grouped(self.seats):
            return "tab-manager"
        tab = self.bossman_tab
        return "tab-bossman" if tab is not None and is_up(tab.agents or ()) else "tab-board"

    def show_names(self) -> None:
        """Bossman's tab by the name its person picked; its page follows the names itself."""
        if self.bossman_tab is not None and self._drawn:
            self.get_tab("tab-bossman").label = self.bossman_tab.called

    def show_managers(self, seats: Sequence[ManagerSeat]) -> None:
        """The project's managers, from the shell's frame. With two or more the tabs are
        Bossman's, *Project board* and *Settings*, and *Add manager* stands at the right of
        their row; with one they are as they always were."""
        seats = tuple(seats)
        if seats == self.seats:
            return
        many, was = grouped(seats), grouped(self.seats)
        self.seats = seats
        if not self._drawn:
            return
        for board in self.query(BoardPanel):
            board.share(seats)
        if many == was:
            return
        self.set_class(many, "-managers")
        self.get_tab("tab-board").label = SHARED_TABS[0] if many else "Board"
        if many:
            if self.bossman_tab is None:
                self.add_pane(self._bossman_pane(), before="tab-manager")
            if self.active == "tab-manager":
                self.active = "tab-board"
            self.hide_tab("tab-manager")
        else:
            self.show_tab("tab-manager")
            if self.bossman_tab is not None:
                if self.active == "tab-bossman":
                    self.active = "tab-manager"
                self.bossman_tab = None
                self.remove_pane("tab-bossman")
        self._place_add()

    def _tab_at(self, event: events.MouseEvent) -> tuple[Widget, Tab] | None:
        """The tab ``event`` is on, by its name or by the line under it, and which of the two."""
        at = event.screen_offset
        for tab in self.query(Tabs).first().query(Tab):
            if tab.region.contains(at.x, at.y) or tab.region.contains(at.x, at.y - 1):
                return self.screen.get_widget_at(*at)[0], tab
        return None

    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._pressed_on = self._tab_at(event) if self.bossman_tab is not None else None

    def on_mouse_up(self, event: events.MouseUp) -> None:
        """A click on Bossman's tab opens it, as Enter on it does (:meth:`on_key`), and it starts
        by that. The arrow keys show it on their way to the next one, and start nothing."""
        pressed, self._pressed_on = self._pressed_on, None
        bossman = self._whose_tab(pressed[1]) if pressed is not None else None
        if bossman is not None and pressed == self._tab_at(event):
            bossman.open()

    def on_key(self, event: events.Key) -> None:
        row = self.query(Tabs).first() if event.key == "enter" else None
        if row is not None and self.screen.focused is row:
            bossman = self._whose_tab(row.active_tab)
            if bossman is not None:
                bossman.enter()

    def _whose_tab(self, tab: Tab | None) -> BossmanTab | None:
        """Bossman's, where ``tab`` is its."""
        its = tab is not None and (tab.id or "").endswith("tab-bossman")
        return self.bossman_tab if its else None

    @on(Button.Pressed, "#add-manager")
    def _add_manager(self, event: Button.Pressed) -> None:
        event.stop()
        self.post_message(AddManager(self.project.id))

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
