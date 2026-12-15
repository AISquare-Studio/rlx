"""#89 part 5, handoff 1.9: what Remote's wake on the store costs (``remote_needs``).

The real server, through its lifespan as ``rlx remote serve`` and the service run it, over 15 agents
in 3 projects on a real tmux with 500 ended rows beside them, and phones on its socket: one, then
three. Measured without the wake (the scan every 3 s alone, as before) and with it; quiet, with a
heartbeat committed every 100 ms as a busy fleet's hooks do, and with a question asked on the board
every second, a need that changes without end. Its own CPU and its waited-for children's, tmux's
clients among them; what the writers spend is theirs, not Remote's.

Asserted on every run, as none of it swings with the machine:

- heartbeats start no scan: as many as the scan every 3 s makes, and no more;
- the wake's own turns take at most 0.5% of a core with them;
- three phones share one scan and one look: as many scans as one phone;
- a need that changes every second costs a scan a second at most, and more than the 3 s scan's.

Asserted on CI, and where ``RLX_TEST_FOLLOW_BUDGET=1`` asks (``tests/test_fleet_ls_follow_cost.py``
says why not on every local run): a quiet minute with one phone costs less than :data:`COLD_LS`
cold ``rlx fleet ls --all``, measured beside it. The numbers are said on every run, as a warning.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
import warnings
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import TeamEvent
from aisquare.services import remote_needs
from aisquare.services.remote_needs import NEEDS_SCAN_SECONDS, NEEDS_WOKEN_GAP, RemoteNeedsWatcher
from aisquare.services.remote_server import Runtime, build_app
from aisquare.services.store_wake import StoreWake
from tests.live_fleet import LIVE, spawned_fleet
from tests.remote_kit_helpers import base, make_client, make_runtime, receive_within, unlock
from tests.test_fleet_ls_follow_cost import ASKED, ON_CI, _add_history, _cold_ls
from tests.test_remote_needs import _server_sources

pytestmark = [LIVE, pytest.mark.usefixtures("keychain_fake_for_children")]

MEASURED = 12.0
COLD_LS = 10.0
"""A quiet minute's bound with one phone, in cold listings."""
BUSY = 0.005
"""The most of a core the wake's own turns may take with the heartbeats."""


class RemoteWakeCost(UserWarning):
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


def _first_needs(ws: Any) -> None:
    """Read the socket up to its first ``needs_you`` frame: the first scan has run."""
    for _ in range(200):
        message = receive_within(ws, 15.0)
        assert message["type"] == "websocket.send", message
        if json.loads(message["text"])["type"] == "needs_you":
            return
    raise AssertionError("no needs_you frame")


class Writer:
    """Something committing every ``every`` seconds on a thread of its own, its CPU kept apart."""

    def __init__(self, write: Callable[[Any], None], every: float) -> None:
        self._write = write
        self._every = every
        self._stop = threading.Event()
        self.spent = 0.0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        with store_session() as store:
            while not self._stop.is_set():
                began = time.thread_time()
                self._write(store)
                self.spent += time.thread_time() - began
                self._stop.wait(self._every)

    @contextlib.contextmanager
    def writing(self) -> Iterator[Writer]:
        self._thread.start()
        try:
            yield self
        finally:
            self._stop.set()
            self._thread.join(5.0)


def test_a_phone_costs_no_more_at_rest_and_heartbeats_start_no_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = spawned_fleet(tmp_path, monkeypatch, 3, 5)
    _add_history(made)
    project, _root, agents = made[0]
    session = agents[0].session_id
    assert session is not None
    runtime: Runtime = make_runtime()
    scans = [0]
    scan = RemoteNeedsWatcher._needs_scan_now

    def counted(self: RemoteNeedsWatcher) -> list[remote_needs.NeedsItem]:
        scans[0] += 1
        return scan(self)

    monkeypatch.setattr(RemoteNeedsWatcher, "_needs_scan_now", counted)
    polling = [0.0]
    poll = StoreWake.poll

    def poll_timed(self: StoreWake) -> None:
        began = time.thread_time()
        poll(self)
        polling[0] += time.thread_time() - began

    monkeypatch.setattr(StoreWake, "poll", poll_timed)

    def no_wake() -> StoreWake:
        raise OSError("measured without the wake")

    asked = [0]

    def beat(store: Any) -> None:
        store.touch_session(session, cursor=1)

    def ask(store: Any) -> None:
        asked[0] += 1
        store.add_team_event(
            TeamEvent(
                id=f"evt_cost_{asked[0]}",
                project_id=project.id,
                session_id=session,
                kind="question",
                text=f"Which cache, {asked[0]}?",
                created_at=datetime.now(UTC),
            )
        )

    def measured(phones: int, *, wake: bool = True, write: Any = None, every: float = 0.1) -> float:
        with monkeypatch.context() as patched:
            if not wake:
                patched.setattr(remote_needs, "_needs_store_wake", no_wake)
            app = build_app(runtime, sources=_server_sources(), dist_dir=tmp_path)
            with make_client(app) as first, contextlib.ExitStack() as sockets:
                clients = [first, *(make_client(app) for _ in range(phones - 1))]
                for client in clients:
                    assert unlock(client, runtime).status_code == 200
                url = f"{base(runtime)}/ws"
                for ws in [sockets.enter_context(c.websocket_connect(url)) for c in clients]:
                    _first_needs(ws)
                time.sleep(NEEDS_SCAN_SECONDS)
                writer = Writer(write or (lambda store: None), every if write else 3600.0)
                with writer.writing():
                    scans[0], polling[0] = 0, 0.0
                    before, began = _cpu(), time.monotonic()
                    time.sleep(MEASURED)
                    took = time.monotonic() - began
                    used = (_cpu() - before - writer.spent) / took
                count = scans[0]
                turns[(phones, wake, write)] = polling[0] / took
            for device in runtime.device_ids():
                runtime.revoke_device(device)
        counts[(phones, wake, write)] = count
        return used

    counts: dict[tuple[int, bool, Any], int] = {}
    turns: dict[tuple[int, bool, Any], float] = {}
    before = measured(1, wake=False)
    quiet = measured(1)
    three = measured(3)
    beating = measured(1, write=beat, every=0.1)
    busy = measured(1, write=ask, every=1.0)
    cold = _cold_ls(project)
    timed = MEASURED / NEEDS_SCAN_SECONDS
    said = (
        f"Remote over 15 agents and 500 ended rows: one phone {before:.2%} of a core before the "
        f"wake, {quiet:.2%} with it; three phones {three:.2%}; a heartbeat every 100 ms "
        f"{beating:.2%}; a question every second {busy:.2%}. Scans in {MEASURED:.0f} s: "
        f"{counts[(1, False, None)]} before, {counts[(1, True, None)]} quiet, "
        f"{counts[(3, True, None)]} with three phones, {counts[(1, True, beat)]} with heartbeats, "
        f"{counts[(1, True, ask)]} with a question a second; the wake's own turns "
        f"{turns[(1, True, beat)]:.3%} with the heartbeats; a quiet minute is "
        f"{quiet * 60 / cold:.1f} cold ls ({cold:.2f} s)"
    )
    warnings.warn(said, RemoteWakeCost, stacklevel=1)
    assert counts[(1, True, beat)] <= timed + 1, f"a heartbeat started a scan: {said}"
    assert 0 < turns[(1, True, beat)] <= BUSY, said
    assert abs(counts[(3, True, None)] - counts[(1, True, None)]) <= 1, said
    assert timed + 2 <= counts[(1, True, ask)] <= MEASURED / NEEDS_WOKEN_GAP + 1, said
    if ON_CI or ASKED:
        assert quiet * 60 < COLD_LS * cold, said
