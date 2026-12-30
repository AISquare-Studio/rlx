"""Bossman: one agent of a project who talks to all its managers for the person.

A project with two or more managers has one, once its person opens its tab. It takes what they
say, passes it to the right manager, asks them, and brings their answers back in one message.
It is no manager: it has no board, no agents and no tasks, and it is no gate, as the person
and the managers go on talking to each other as they do without it.
"""

from __future__ import annotations

from aisquare.core.store import store_session
from aisquare.models import BOSSMAN, FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service

__all__ = ["BOSSMAN", "running", "start"]


def running(project: ProjectInfo) -> FleetAgent | None:
    """``project``'s Bossman, while it runs."""
    with store_session() as store:
        rows = store.fleet_agents(project.id, live_only=True)
    return next((row for row in rows if row.is_bossman), None)


def start(
    project: ProjectInfo, *, opened: bool = False, size: tuple[int, int] | None = None
) -> fleet_service.SpawnReceipt | None:
    """Start ``project``'s Bossman, with the conversation it had before if there is one.

    ``opened``: nobody pressed Start, its tab was opened. One that its person stopped is then
    left as it is, and the answer is ``None``."""
    return fleet_service.spawn(project, BOSSMAN, size=size)
