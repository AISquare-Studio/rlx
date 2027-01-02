"""The Bossman tab: first on the page of a project with two or more managers.

It is the Manager tab (:class:`~aisquare.cli.ui.views.project.ManagerTab`) for another agent, so
what its pane does with a key, a paste or a click, and where the keyboard goes as the agent
comes and goes, has one path. What differs is how it starts: opening the tab starts it, as
nothing is spent on it before, and a page says meanwhile what it is for. To open it is to click
it, or to press Enter on it (:meth:`BossmanTab.open`): the arrow keys show each tab they pass
over, and start nothing. One that its person stopped is not started by a look at its tab; a
button starts it.

Its own page, which its row in the sidebar opens, is an agent's (:class:`BossmanView`), and says
why it stopped where nobody pressed Stop.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar, Literal

from rich.text import Text

from aisquare.cli.ui import names
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.managers import bossman_rows
from aisquare.cli.ui.terminal import TerminalPane
from aisquare.cli.ui.ticks import whole
from aisquare.cli.ui.views.agent import RESTART_ENDS_IT, AgentView
from aisquare.cli.ui.views.project import SPAWN_WORKER, ManagerTab
from aisquare.models import BOSSMAN, FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import bossman as bossman_service
from aisquare.services import fleet as fleet_service


def _how_it_ended(agent: FleetAgent) -> str:
    if agent.ended_by == "stopped":
        return "is stopped"
    return "exited" + (f" ({agent.exit_status})" if agent.exit_status is not None else "")


Left = Literal["back", "rests", "stopped"]
"""What became of Bossman once its row has left the list: it runs again in another, rlx stopped it
for want of a second manager, or somebody did."""


def words_once_left(how: Left) -> str:
    """What Bossman's page says then in its session's place, by the name its row has."""
    name = names.alone(BOSSMAN)
    if how == "back":
        return f"{name} is back. Its row in the sidebar opens it."
    if how == "rests":
        return (
            f"One manager is left, whom you talk to directly, so {name} rests. Its conversation is "
            "kept, and goes on once there are several managers again."
        )
    return f"{name} is stopped. Its conversation is kept, and Restart brings it back."


class BossmanView(AgentView):
    """Bossman's Agent view. rlx stops it by itself once one manager is left, and whoever looks at
    its page then pressed nothing: the page says it, and no toast names a window."""

    def __init__(self, status: FleetAgentStatus, **kwargs: Any) -> None:
        super().__init__(status, **kwargs)
        self.left: Left | None = None
        """What became of it, once its row has left the list."""

    def on_mount(self) -> None:
        self.pane.page_says_gone = True

    def show_left(self, how: Left, last: FleetAgent | None = None) -> None:
        """Its row has left the list. ``last`` is Bossman's row as it is now, where it has ended:
        it may have run in another since, and that is the one its Restart starts again."""
        last = last or self.status.agent
        if (how, last.id) == (self.left, self.status.agent.id):
            return
        if not whole(self) or self._busy():
            return  # its own restart: the new row's view takes this one's place
        self.left = how
        now = {"agent": last, "state": "exited", "detail": None}
        self.refresh_status(self.status.model_copy(update=now))

    def pane_of(self, status: FleetAgentStatus) -> str | None:
        # Its window has gone with its row, and that window's id may be another agent's by now.
        return None if self.left else super().pane_of(status)

    def refresh_status(self, status: FleetAgentStatus) -> None:
        if status.state != "exited":
            self.left = None
        super().refresh_status(status)
        if self.left and whole(self):
            self.pane.placeholder = words_once_left(self.left)
            self.pane.refresh()

    def _name_the_pane(self) -> None:
        super()._name_the_pane()
        if self.left:  # what the page says of it names it too
            self.pane.placeholder = words_once_left(self.left)
            self.pane.refresh()

    def _paint_actions(self) -> None:
        super()._paint_actions()
        if self.left:  # no window is left to stop, and rlx would stop one that rests again
            self.query_one("#agent-stop", GuardedButton).display = False
            self.query_one("#agent-restart", GuardedButton).display = self.left == "stopped"
            self._fit_actions()


class BossmanTab(ManagerTab):
    """Bossman's live session, or the page that starts it."""

    HOLDS: ClassVar[str] = BOSSMAN

    def __init__(self, project: ProjectInfo, **kwargs: Any) -> None:
        super().__init__(project, **kwargs)
        self.starting = False
        self.refused: str | None = None
        """Why it could not be started; its button asks again."""
        self._by_itself = True
        """Whether opening the tab may start it: not again once it was asked to, until it has
        run, so that one refused, or stopped by its person, waits for its button."""
        self._stopped = False
        """Whether it ran and was stopped: a stopped one leaves the list, with its window."""
        self._one_enter = False
        """Whether Enter was pressed since it ended (:meth:`enter`)."""

    def on_mount(self) -> None:
        self.query_one("#manager-pane", TerminalPane).page_says_gone = True

    @property
    def called(self) -> str:
        """The name its person sees it by, on its tab and its button."""
        return names.called(BOSSMAN)

    def start_words(self) -> str:
        return f"Start {self.called}"

    def its_rows(
        self, agents: Sequence[FleetAgentStatus]
    ) -> tuple[FleetAgentStatus | None, FleetAgentStatus | None]:
        return bossman_rows(agents)

    def its_agent(self) -> FleetAgent | None:
        return bossman_service.running_bossman(self.project)

    def its_paused(self) -> FleetAgentStatus | None:
        return None  # the shell's next frame lists it

    def stands_in(self) -> bool:
        return False

    def words_without(self, unavailable: str | None, exited: FleetAgentStatus | None) -> Text:
        """What the page says while nobody runs: sentences, so its plain name (NT1)."""
        project = self.project.root.name or self.project.id
        text = Text()
        if exited is not None and exited.runs_unlisted:
            text.append(f"Bossman {fleet_service.RUNS_UNLISTED_DETAIL}.\n", style="bold")
            text.append(RESTART_ENDS_IT)
            return text
        if exited is not None and exited.state == "paused":
            text.append("Bossman is paused.\n", style="bold")
            text.append(
                "Its conversation is kept. Resume agents brings it back, with every paused agent "
                f"of {project}."
            )
            return text
        if (exited is not None or self._stopped) and not self.starting:
            how = _how_it_ended(exited.agent) if exited is not None else "is stopped"
            text.append(f"Bossman {how}. Its conversation is kept.\n\n")
        text.append(f"Bossman talks to all of {project}'s managers for you.\n", style="bold")
        text.append(
            "Say here what you want. It passes it to the right manager, asks them for you, and "
            "brings back what they say in one short message. You can still talk to any manager "
            "yourself."
        )
        if self.starting:
            text.append("\n\nStarting Bossman…", style="dim")
        elif self.refused or unavailable:
            text.append(f"\n\n{self.refused or unavailable}", style="bold red")
        return text

    def show_frame(self, agents: Sequence[FleetAgentStatus]) -> None:
        self._stopped = self._stopped or self.status is not None  # it was there a frame ago
        super().show_frame(agents)
        if self.status is not None:
            self.starting, self.refused, self._by_itself = False, None, True
            self._stopped = self._one_enter = False
        button = self.query_one("#start-manager", GuardedButton)
        names.reword(self.start_words(), button)
        if self.starting:
            button.display = False

    def open(self) -> None:
        """Its person opened the tab, by a click or Enter: its agent starts, where it does not
        run."""
        if self.status is not None or self.starting or not self._by_itself:
            return
        _live, ended = self.its_rows(self.agents or ())
        if ended is None or ended.state != "paused":
            self._begin(self.its_press(), opened=True)

    def enter(self) -> None:
        """Enter on its tab opens it, but not the Enter of a sentence that its person was typing
        to it as it ended: the keyboard rests on the tabs then (``_rest_keyboard``). The one after
        that does."""
        if self._waits_for is None or self._one_enter:
            self.open()
        self._one_enter = True

    def start(self, press: fleet_service.PersonsPress) -> None:
        self._begin(press, opened=False)

    def _begin(self, press: fleet_service.PersonsPress, *, opened: bool) -> None:
        self.starting, self.refused, self._by_itself = True, None, False
        size = self._pane_size()
        self.show_frame(self.agents or ())
        self.run_worker(
            lambda: (
                bossman_service.start_bossman(self.project, opened=opened, size=size, press=press)
                or bossman_service.stopped_bossman(self.project)
            ),
            name=SPAWN_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def asked_to_start(self, receipt: object) -> None:
        if receipt is None or isinstance(receipt, FleetAgent):
            self.starting = False
            # One its person stopped waits for its button; else it runs, and the next frame has it.
            self._stopped = receipt is not None
            self.show_frame(self.agents or ())

    def asks_first(self) -> None:
        self.starting = False
        self.show_frame(self.agents or ())

    def not_started(self, error: BaseException | None) -> None:
        self.starting, self.refused = False, str(error)
        self.show_frame(self.agents or ())
