"""#89, handoff 1.9: what the TUI's wake on the store costs, over a fleet where nothing shows a
change (``services.store_wake``).

The real app, headless, over 15 agents in 3 projects on a real tmux, with 500 ended rows beside
them as real homes have: first with nobody writing, then with a heartbeat committed every 100 ms,
as a busy fleet's hooks do. Its own CPU and its waited-for children's, tmux's clients among them.

Asserted on every run, as neither swings with the machine:

- the heartbeats start no read of the fleet: as many frames as the 2 s tick makes, and no more;
- the wake's own thread takes at most 0.5% of a core with them (0.06% here).

Asserted on CI, and where ``RLX_TEST_FOLLOW_BUDGET=1`` asks (``tests/test_fleet_ls_follow_cost.py``
says why not on every local run): a quiet minute costs less than :data:`COLD_LS` cold ``rlx fleet
ls --all``, measured beside it.

Not asserted: the whole process's difference, quiet to busy. One window of 15 s reads up to 0.4% of
a core from the next with nothing changed. Six of each on one Mac, 2026-12-14, medians: quiet
1.49% with the wake and 1.46% without it; with the heartbeats 1.68% and 1.51%. The numbers are
said on every run, as a warning.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import warnings
from pathlib import Path
from typing import Any

import pytest

from aisquare.cli.ui import app as ui_app
from aisquare.core.store import store_session
from aisquare.services.store_wake import StoreWake
from tests.live_fleet import LIVE, spawned_fleet
from tests.test_fleet_ls_follow_cost import ASKED, ON_CI, _add_history, _cold_ls

pytestmark = [LIVE, pytest.mark.usefixtures("keychain_fake_for_children")]

MEASURED = 20.0
COLD_LS = 5.0
"""A quiet minute's bound, in cold listings: 2 to 3 here."""
BUSY = 0.005


class StoreWakeCost(UserWarning):
    """The numbers this check measured, said on every run."""


def _cpu() -> float:
    if sys.platform == "win32":  # LIVE skips there; this says so to mypy
        raise NotImplementedError
    import resource  # not at the top: Windows has no such module, and collection would fail there

    mine, waited = (
        resource.getrusage(resource.RUSAGE_SELF),
        resource.getrusage(resource.RUSAGE_CHILDREN),
    )
    return mine.ru_utime + mine.ru_stime + waited.ru_utime + waited.ru_stime


def test_commits_that_show_nothing_cost_next_to_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = spawned_fleet(tmp_path, monkeypatch, 3, 5)
    _add_history(made)
    session = made[0][2][0].session_id
    assert session is not None
    used: dict[str, float] = {}
    thread: dict[str, float] = {}
    polling = [0.0]
    poll = StoreWake.poll

    def timed(self: StoreWake) -> None:
        began = time.thread_time()
        poll(self)
        polling[0] += time.thread_time() - began

    monkeypatch.setattr(StoreWake, "poll", timed)
    frames: dict[str, int] = {}
    writing = [0.0]
    stop = threading.Event()

    def heartbeats() -> None:
        with store_session() as store:
            while not stop.is_set():
                began = time.thread_time()
                store.touch_session(session, cursor=1)
                writing[0] += time.thread_time() - began  # the hooks' cost, not the TUI's
                time.sleep(0.1)

    async def drive() -> None:
        app = ui_app.FleetApp(doctor=lambda: [], accounts=None, headroom=None, wakes=True)
        painted = [0]
        paint = app._paint_fleet

        def counted(*args: Any, **more: Any) -> None:
            painted[0] += 1
            paint(*args, **more)

        monkeypatch.setattr(app, "_paint_fleet", counted)
        async with app.run_test(size=(160, 45)):
            await asyncio.sleep(8)
            for name in ("quiet", "heartbeats"):
                if name == "heartbeats":
                    threading.Thread(target=heartbeats, daemon=True).start()
                painted[0], writing[0], polling[0] = 0, 0.0, 0.0
                before, began = _cpu(), time.monotonic()
                await asyncio.sleep(MEASURED)
                took = time.monotonic() - began
                used[name] = (_cpu() - before - writing[0]) / took
                thread[name] = polling[0] / took
                frames[name] = painted[0]
            stop.set()
            assert app.store_wake is not None and app.store_wake.looks > MEASURED
        await asyncio.sleep(0.2)

    asyncio.run(drive())
    cold = _cold_ls(made[0][0])
    said = (
        f"the TUI over 15 agents: {used['quiet']:.2%} of a core with nobody writing, "
        f"{used['heartbeats']:.2%} with a heartbeat every 100 ms, {thread['heartbeats']:.3%} of "
        "it the wake's own thread; a quiet minute is "
        f"{used['quiet'] * 60 / cold:.1f} cold ls ({cold:.2f} s)"
    )
    warnings.warn(said, StoreWakeCost, stacklevel=1)
    assert frames["heartbeats"] <= MEASURED / 2 + 2, f"a heartbeat was painted: {frames}"
    assert 0 < thread["heartbeats"] <= BUSY, said
    if ON_CI or ASKED:
        assert used["quiet"] * 60 < COLD_LS * cold, said
