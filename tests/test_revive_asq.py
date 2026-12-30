"""asq's half of bringing back killed agents (PK1): the look where no rlx service hosts it, and
the toast that says a batch once.

The look itself is ``services.revive``'s (tests/test_revive.py). Here: an asq frame picks it only
with no service hosting it, at most every ``revive.EVERY`` seconds and only when the store holds
a killed agent; it runs in a worker of its own, one at a time, off the UI thread; and a batch's
notice is said once, never one from before this asq started.
"""

from __future__ import annotations

import sys
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui import app as ui_app
from aisquare.services import revive
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script


def _notice(at: datetime, *, notice_id: str = "rvv_one", **kwargs: Any) -> revive.Notice:
    counts = {"killed": 3, "back": 3, **kwargs}
    return revive.Notice(id=notice_id, at=at, killed_at=at, **counts)


def test_a_frame_takes_the_look_only_with_no_service_and_a_killed_agent_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    due_now = [True]
    worth = [False]
    monkeypatch.setattr(revive, "tui_look_due", lambda: due_now[0])
    monkeypatch.setattr(revive, "worth_a_look", lambda: worth[0])
    notice = _notice(datetime.now(UTC))
    monkeypatch.setattr(revive, "current_notice", lambda: notice)

    assert ui_app._revive_frame(enforce=True) == (False, notice), "nothing killed: no look"
    worth[0] = True
    assert ui_app._revive_frame(enforce=False) == (False, notice), "a service looks: not asq"
    assert ui_app._revive_frame(enforce=True) == (sys.platform != "win32", notice)
    due_now[0] = False
    assert ui_app._revive_frame(enforce=True) == (False, notice), "not again before EVERY"

    def broken() -> bool:
        raise RuntimeError("store busy")

    monkeypatch.setattr(revive, "worth_a_look", broken)
    monkeypatch.setattr(revive, "tui_look_due", lambda: True)
    monkeypatch.setattr(revive, "current_notice", broken)
    assert ui_app._revive_frame(enforce=True) == (False, None), "never raises into the read"


def test_a_frame_that_picks_the_look_runs_it_off_the_ui_thread_in_its_own_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looks: list[bool] = []

    def look() -> revive.Look:
        looks.append(threading.current_thread() is threading.main_thread())
        return revive.Look()

    monkeypatch.setattr(revive, "look_for_killed", look)
    monkeypatch.setattr(ui_app, "_revive_frame", lambda *, enforce: (True, None))

    async def go(pilot: Pilot[None]) -> str | None:
        app = fleet_app(pilot)
        await settle(app)
        worker = app._revive_worker
        return None if worker is None else worker.name

    assert drive(go) == ui_app.REVIVE_WORKER
    assert looks and not any(looks), "never on the UI thread"


def test_one_look_at_a_time_a_frame_while_one_runs_starts_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()
    looks: list[int] = []

    def look() -> revive.Look:
        looks.append(1)
        release.wait(10)
        return revive.Look()

    monkeypatch.setattr(revive, "look_for_killed", look)
    monkeypatch.setattr(ui_app, "_revive_frame", lambda *, enforce: (False, None))

    async def go(pilot: Pilot[None]) -> str:
        app = fleet_app(pilot)
        await settle(app)
        app._look_for_killed()
        worker = app._revive_worker
        assert worker is not None
        app._look_for_killed()  # the first still runs: none
        assert app._revive_worker is worker
        release.set()
        await worker.wait()
        return worker.name

    assert drive(go) == ui_app.REVIVE_WORKER
    assert looks == [1]
    assert ui_app.REVIVE_WORKER in ui_app._waited_reads(), "a quit that waits on it says so"


def test_a_batch_is_said_once_and_one_from_before_asq_started_never(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[tuple[str, str]] = []
    shown: list[revive.Notice | None] = [None]
    monkeypatch.setattr(ui_app, "_revive_frame", lambda *, enforce: (False, shown[0]))

    async def go(pilot: Pilot[None]) -> None:
        app = fleet_app(pilot)
        await settle(app)

        def notify(message: str, **kwargs: Any) -> None:
            said.append((message, str(kwargs.get("severity"))))

        app.notify = notify  # type: ignore[method-assign]
        opened = app._opened_at
        shown[0] = _notice(opened - timedelta(seconds=1), notice_id="rvv_old")
        app.refresh_data()
        await settle(app)
        assert said == [], "from before this asq started: not news here"

        shown[0] = _notice(opened + timedelta(seconds=1))
        for _ in range(3):  # every frame reads it while it is news: said once
            app.refresh_data()
            await settle(app)
        # The same batch, widened by a later look (a kill folded in): news of its own.
        shown[0] = _notice(opened + timedelta(seconds=1), killed=4, back=4)
        app.refresh_data()
        await settle(app)
        shown[0] = _notice(opened + timedelta(seconds=2), notice_id="rvv_two", back=1, left=2)
        app.refresh_data()
        await settle(app)

    drive(go)
    assert [severity for _, severity in said] == ["information", "information", "warning"], said
    assert said[0][0].startswith("3 agents were killed at ") and said[0][0].endswith(
        "; rlx brought them back."
    ), said
    assert said[1][0].startswith("4 agents were killed at "), said
    assert "2 were killed again soon after and wait for you." in said[2][0], said
