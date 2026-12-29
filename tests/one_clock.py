"""One clock for the store and the services in a test, moved by the test: ``clock[0]``.

A failure the hooks write counts only if it is not older than its session's last hook, and
the hook stamps that itself just before it writes the failure: its touch of the session, in
the store. With the store on the real clock and the services on a pinned one, a runner slow
enough for the real clock to pass the pinned one (a slow setup, a long loop of failures, a
pause inside the hook) made the failure older than its own touch, and the tick saw nothing
waiting. On one clock both stamps are the test's, however slow the runner.
"""

from __future__ import annotations

from datetime import datetime, tzinfo

import pytest

from aisquare.core import store as store_module
from aisquare.services import net_back
from aisquare.services import team as team_service


def one_clock(monkeypatch: pytest.MonkeyPatch, start: datetime) -> list[datetime]:
    """The store's ``datetime.now``, ``team._now`` and ``net_back._now`` all read ``clock[0]``,
    which starts at ``start``; the list is returned for the test to move."""
    clock = [start]

    class _TheTestsClock(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> _TheTestsClock:
            return clock[0].astimezone(tz)  # type: ignore[return-value]

    monkeypatch.setattr(store_module, "datetime", _TheTestsClock)
    monkeypatch.setattr(team_service, "_now", lambda: clock[0])
    monkeypatch.setattr(net_back, "_now", lambda: clock[0])
    return clock
