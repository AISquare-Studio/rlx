"""Who comes back: the agents *Quit rlx and stop agents* or *Restart agents* stopped, each
until it is back (QR1).

One mark per agent in the store's meta, under its fleet row's id, so each is written and
struck on its own: two processes (the app and the menu bar) never write over each other's, and
a stop or a restart cut off anywhere leaves exactly the agents that are not back yet.

- Written as each agent is about to stop (:func:`write_down`, ``services.quit_choices``).
- Struck once it is back (``fleet.restart``), whoever brought it: the next start of rlx, a
  *Restart agents*, *Resume agents* or ``fleet resume``. Struck too when a person stops it for
  good (``fleet.stop`` of a paused agent), and when it turns out to run on.
- Read by the next start and by both questions' counts (:func:`waiting`), by ``fleet``'s resume
  and restart (an agent on the list comes back though its task closed), and by the service for
  its menu bar (``services.service_tray``).

Nothing here loads the fleet.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from aisquare.core.store import ContextStore, store_session

PREFIX = "quit:comes-back:"
"""The store meta key of an agent on the list is this and its fleet row's id."""


@dataclass(frozen=True)
class Kept:
    """One agent on the list: its row, its project, and its label and role to say."""

    agent_id: str
    project_id: str
    label: str
    role: str
    paused: bool = True
    """Whether its stop pauses it, as every agent's does that the pause itself stopped: then it
    comes back only while that pause holds. ``False`` for one the shutdown stops."""
    ended: bool = True
    """Whether its row has ended: a stop cut off before the agent's turn left it running."""
    state: str = "waiting"
    """What its session said it was doing before the stop: what it is doing still when that stop
    was cut off (``fleet.undo_a_cut_off_stop``)."""
    at: datetime = field(default_factory=lambda: datetime.now(UTC))
    """When its stop began: any start of it since is one to bring it back."""


def key(agent_id: str) -> str:
    return f"{PREFIX}{agent_id}"


def write_down(kept: Kept) -> None:
    """Put ``kept`` on the list, over what it said of the same agent."""
    said = {
        "at": kept.at.isoformat(),
        "project": kept.project_id,
        "label": kept.label,
        "role": kept.role,
        "paused": kept.paused,
        "state": kept.state,
    }
    with store_session() as store:
        store.set_meta(key(kept.agent_id), json.dumps(said))


def strike(store: ContextStore, agent_ids: Iterable[str]) -> None:
    """Take ``agent_ids`` off the list; one that is not on it is no error."""
    for agent_id in agent_ids:
        store.delete_meta(key(agent_id))


def sweep() -> None:
    """Drop each mark that is history: its row is gone, or its label was started again by
    something that was cut off before it could strike the mark (:func:`waiting` reads neither)."""
    with store_session() as store:
        marked = listed_ids(store)
        if marked:
            strike(store, marked - {row.id for row in store.fleet_label_heads()})


def on_the_list(store: ContextStore, agent_id: str) -> bool:
    return store.get_meta(key(agent_id)) is not None


def listed_ids(store: ContextStore) -> frozenset[str]:
    """The row ids on the list, in one read."""
    return frozenset(name.removeprefix(PREFIX) for name in store.list_meta(PREFIX))


def waiting() -> tuple[Kept, ...]:
    """The agents on the list: what the next start brings back, however long ago the quit was,
    as it said it would. Left out: one whose mark does not read, and one whose label was
    started again since, so that its row is history (``store.fleet_label_heads``)."""
    with store_session() as store:
        marks = store.list_meta(PREFIX)
        if not marks:
            return ()
        rows = {row.id: row for row in store.fleet_label_heads()}
    found: list[Kept] = []
    for name, raw in marks.items():
        agent_id = name.removeprefix(PREFIX)
        row = rows.get(agent_id)
        try:
            said = json.loads(raw)
            paused, state = said["paused"] is not False, str(said["state"])
            at = datetime.fromisoformat(str(said["at"]))
        except (ValueError, KeyError, TypeError):
            continue
        if row is not None:
            ended = row.ended_at is not None
            found.append(
                Kept(agent_id, row.project_id, row.label, row.role, paused, ended, state, at)
            )
    return tuple(found)


def waiting_roots() -> tuple[str, ...]:
    """The project root of each stopped agent on the list, one per agent: what the menu bar's
    *Restart agents* counts beside the running ones (``lifecycle.running_fleet_tally``)."""
    stopped = [kept for kept in waiting() if kept.ended]
    if not stopped:
        return ()
    with store_session() as store:
        roots = {
            project_id: str(project.root) if (project := store.get_project(project_id)) else ""
            for project_id in {kept.project_id for kept in stopped}
        }
    return tuple(roots[kept.project_id] for kept in stopped)
