"""A stand-in for a start that asks about a project's own code first (``fleet.ProjectAsked``), and
the press that answers it: for the tests of the buttons that start agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from textual.app import App
from textual.pilot import Pilot

from aisquare.cli.ui.project_code import ProjectCodeScreen
from aisquare.core.agent_adapters.types import ProjectPart
from aisquare.core.claude_sharing import TrustScope
from aisquare.services import fleet as fleet_service
from aisquare.services.project_trust import Question
from tests.ui_workers import settle_until

RUNS = ProjectPart("deploy.js", "a plugin", True)
WORK = TrustScope(Path("/work/alpha"), "/work/alpha", ("/work/alpha",))
QUESTION = Question("opencode", WORK, (RUNS,))


class Asks:
    """A stand-in for a start: each press recorded, and asked about ``question`` until one
    carries the answer to it."""

    def __init__(self, question: Question = QUESTION) -> None:
        self.question = question
        self.presses: list[fleet_service.PersonsPress] = []

    def __call__(self, press: object) -> None:
        assert isinstance(press, fleet_service.PersonsPress), "a person's press"
        self.presses.append(press)
        if press.said is None or press.said[0] != self.question:
            raise fleet_service.ProjectAsked(self.question, press)

    def pressed(self, via: str, *answers: bool | None) -> bool:
        """Whether the presses were ``via``'s, one for each of ``answers``."""
        return self.presses == [
            fleet_service.PersonsPress(via=via, said=None if said is None else (QUESTION, said))
            for said in answers
        ]


async def answer_the_question(app: App[Any], pilot: Pilot[None], button: str) -> None:
    await settle_until(app, lambda: isinstance(app.screen, ProjectCodeScreen))
    await pilot.click(f"#project-code-{button}")
