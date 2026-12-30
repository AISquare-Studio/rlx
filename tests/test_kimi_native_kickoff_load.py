"""#117 (1), live: ten Kimi Code spawns under a synthetic load each receive their kickoff.

Run it with Kimi Code 2.9.0 installed::

    AISQUARE_TEST_KIMI=1 AISQUARE_TEST_KIMI_LOAD=1 pytest -s tests/test_kimi_native_kickoff_load.py

Each spawn is a real ``kimi`` in a fleet window of the test's own tmux server, on the native
suite's loopback model (:class:`tests.test_claude_native.Stub`: a fake key, no account, nothing
leaves the machine), its home, workspace and rlx home a ``mkdtemp`` under ``/var/tmp``, removed
after (:func:`tests.test_kimi_native.kimi_kit`).

The load is :data:`BUSY` busy loops, each pinned with ``taskset -c 0-7``: within the cores the
fleet runs on, never more, and only while the launches run. Under load the kickoff was typed
before Kimi Code drew its prompt, and was lost. Now the spawn waits for that prompt, reads the
kickoff back off its box, and presses Enter again once at most (``fleet._type_prompt``): every
spawn's receipt says typed and acknowledged, its row reads ``acked`` (its ``UserPromptSubmit``),
and the model received its task's kickoff.

Not CI's: its native job runs ``AISQUARE_TEST_KIMI`` alone. Ten launches under load are a
measurement on the owner's machine, said in the review with what it printed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from aisquare.services import fleet, team
from tests.test_claude_native import Stub
from tests.test_kimi_native import AGENT, kimi_kit

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AISQUARE_TEST_KIMI") != "1"
        or os.environ.get("AISQUARE_TEST_KIMI_LOAD") != "1",
        reason="opt-in live Kimi Code measurement under load (#117)",
    ),
    pytest.mark.usefixtures("real_kimi"),  # conftest hides `kimi` from every other test (107)
]

LAUNCHES = 10
BUSY = 8
"""Busy loops of the load, one a core of the fleet's: with its own work, a load near 10."""
WARM = 8.0
"""The one-minute load the launches wait for (90 s at most), which climbs behind the loops."""
CORES = "0-7"
"""The cores the fleet runs on, and the load with it: never another (the owner's CPU rule)."""


@pytest.fixture
def stub() -> Iterator[Stub]:
    with Stub() as running:
        yield running


@contextmanager
def _load() -> Iterator[None]:
    taskset = shutil.which("taskset")
    assert taskset, "the load is pinned with taskset"
    busy = [
        subprocess.Popen([taskset, "-c", CORES, sys.executable, "-c", "while True: pass"])
        for _ in range(BUSY)
    ]
    try:
        deadline = time.monotonic() + 90
        while _loadavg()[0] < WARM and time.monotonic() < deadline:
            time.sleep(2)
        yield
    finally:
        for process in busy:
            process.kill()
        for process in busy:
            process.wait(10)


def _loadavg() -> tuple[float, str]:
    """The one-minute load, and the processes runnable now of all (``/proc/loadavg``: Linux's,
    as ``taskset`` is)."""
    with open("/proc/loadavg", encoding="ascii") as held:
        fields = held.read().split()
    return float(fields[0]), fields[3]


def test_ten_kimi_spawns_under_load_each_receive_their_kickoff(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with kimi_kit(stub, monkeypatch) as kit, _load():
        for launch in range(LAUNCHES):
            task, _ = team.add_task(f"load kickoff {launch}: say ok", role="coder")
            began = time.monotonic()
            receipt = fleet.spawn(
                kit.project, "coder", agent=AGENT, task_id=task.id, worktree=False
            )
            typed_in = time.monotonic() - began
            row, pane = receipt.agent, receipt.agent.pane_id
            assert (receipt.prompt_typed, receipt.prompt_acked) == ("yes", True), receipt.notes
            assert kit.row(row.label).first_prompt == "acked"
            title = task.title

            def heard(title: str = title) -> bool:
                return any(title in turn.said for turn in kit.turns())

            assert kit.until(heard, 120, f"launch {launch}'s kickoff at the model", pane)
            print(
                f"launch {launch}: kickoff typed and acknowledged {typed_in:.1f} s after its "
                f"spawn began, load {_loadavg()[0]:.1f} ({_loadavg()[1]} running); "
                f"receipt notes {receipt.notes}",
                flush=True,
            )
            fleet.stop(kit.project, row.label, force=True)
