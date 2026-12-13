"""The accounts a session ran on, and when it moved from one to the next.

Every process the fleet starts for a session is a ``fleet_agent`` row of its own: the spawn, and
each ``fleet switch``, usage-limit hand-over, restart and resume after it. The row holds the
session, the account slot the launch resolved to and when it started, so a session's rows in
order say which account it ran on at any moment (``ContextStore.session_runs``). They are the
move's own record. Nothing else keeps it: a session resumed on another account keeps its id and
goes on appending to the transcript in the first account's folder, whose ``session-owner`` entry
still names the login that began it, and the board's session row holds one account, the latest.

The usage figures ask it which account each turn ran on (``store.usage_turn_rows``), and their
two writers where to cut what they read (``services.metrics``, ``services.usage_stats``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class SessionRun:
    """One process that ran a session: from ``since`` until the next one's."""

    since: datetime
    slot: int | None
    """The account slot it was launched on; ``None`` when nothing chose one (the window ran on
    whatever its shell had), where the session's own answers."""
    agent: str | None = None


class SessionRuns:
    """A session's runs, oldest first.

    ``own`` in each question is the slot the session is filed under, the one whose folder holds
    its transcript: the answer before its first run (begun by hand, then adopted), for a run
    that chose no account, and for a session the fleet never ran, which has no run at all."""

    def __init__(self, runs: Iterable[SessionRun] = ()) -> None:
        ordered = sorted(runs, key=lambda run: run.since)
        # A hand-off to another agent starts fresh, its row on the session it takes over from
        # until its own begins: that agent never ran this session, and its slot is no account
        # of it.
        whose = next((run.agent for run in ordered if run.agent is not None), None)
        self.runs = tuple(run for run in ordered if run.agent in (None, whose))

    def slot_at(self, moment: datetime, own: int | None) -> int | None:
        """The slot the session ran on at ``moment``."""
        slot: int | None = None
        for run in self.runs:
            if run.since > moment:
                break
            slot = run.slot
        return slot if slot is not None else own

    def moved_since(self, moment: datetime | None, own: int | None) -> bool:
        """Whether the session went on to another account after ``moment`` (``None``: at all).
        Between two accounts it knows: a slot nothing names is no account to have left."""
        slot = self.slot_at(moment, own) if moment is not None else own
        for run in self.runs:
            if run.slot is None or (moment is not None and run.since <= moment):
                continue
            if slot is not None and run.slot != slot:
                return True
            slot = run.slot
        return False
