"""The Bossman tab: first on the page of a project with two or more managers.

It is the Manager tab (:class:`~aisquare.cli.ui.views.project.ManagerTab`) for another agent, so
what its pane does with a key, a paste or a click, and where the keyboard goes as the agent
comes and goes, has one path. What differs is how it starts: opening the tab starts it, as
nothing is spent on it before, and a page says meanwhile what it is for. To open it is to click
it, or to press Enter on it (:meth:`BossmanTab.open`): the arrow keys show each tab they pass
over, and start nothing. One that its person stopped is not started by a look at its tab; a
button starts it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

from rich.text import Text

from aisquare.cli.ui import names
from aisquare.cli.ui.click_guard import GuardedButton
from aisquare.cli.ui.managers import bossman_rows
from aisquare.cli.ui.views.project import SPAWN_WORKER, ManagerTab
from aisquare.models import BOSSMAN, FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import bossman as bossman_service


def _how_it_ended(agent: FleetAgent) -> str:
    if agent.ended_by == "stopped":
        return "is stopped"
    return "exited" + (f" ({agent.exit_status})" if agent.exit_status is not None else "")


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
        if exited is not None and exited.state == "paused":
            text.append("Bossman is paused.\n", style="bold")
            text.append(
                "Its conversation is kept. Resume agents brings it back, with every paused agent "
                f"of {project}."
            )
            return text
        if exited is not None and not self.starting:
            ended = _how_it_ended(exited.agent)
            text.append(f"Bossman {ended}. Its conversation is kept.\n\n")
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
        super().show_frame(agents)
        if self.status is not None:
            self.starting, self.refused, self._by_itself = False, None, True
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
            self._begin(opened=True)

    def enter(self) -> None:
        """Enter on its tab opens it, but not the Enter of a sentence that its person was typing
        to it as it ended: the keyboard rests on the tabs then (``_rest_keyboard``)."""
        if self._waits_for is None:
            self.open()

    def start(self) -> None:
        self._begin(opened=False)

    def _begin(self, *, opened: bool) -> None:
        self.starting, self.refused, self._by_itself = True, None, False
        size = self._pane_size()
        self.show_frame(self.agents or ())
        self.run_worker(
            lambda: bossman_service.start_bossman(self.project, opened=opened, size=size),
            name=SPAWN_WORKER,
            thread=True,
            exit_on_error=False,
        )

    def asked_to_start(self, receipt: object) -> None:
        if receipt is None:  # one its person stopped: its button starts it
            self.starting = False
            self.show_frame(self.agents or ())

    def not_started(self, error: BaseException | None) -> None:
        self.starting, self.refused = False, str(error)
        self.show_frame(self.agents or ())
