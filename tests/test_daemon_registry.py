"""The real rlxd binary, read by Python's daemon registry (handoff 0.10.3, 4.1).

While rlxd runs, :func:`aisquare.core.daemons.list_live` lists it, by the lock rlxd holds
(``flock``, or ``LockFileEx`` on byte 0 on Windows, against ``core.locking``'s), and the
resident brain it runs (1.6), whose record's lock rlxd holds too. After a stop both are
gone; after a kill the OS frees rlxd's locks, so both read as dead.

``RLXD_BIN`` names the binary; ``.github/workflows/rlxd.yml`` sets it to the one its job
built. The tests skip when ``RLXD_BIN`` is unset, so the Python suite, which builds no
Rust, passes without it, unless ``RLXD_INTEROP_REQUIRED`` is set (rlxd.yml sets it): then
a missing binary fails instead. ``RLXD_BIN`` set to a file that is not there always fails
(tests/real_rlxd.py).
"""

from __future__ import annotations

import os
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path

from aisquare.core import daemons
from tests.real_rlxd import Rlxd, rlx_program, rlxd  # noqa: F401 - the fixture, by name


def _live() -> list[tuple[str, int]]:
    return [(daemon.kind, daemon.pid) for daemon in daemons.list_live()]


def _eventually(what: str, done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, f"never: {what}"
        time.sleep(0.05)


def test_a_running_rlxd_reads_as_live_and_after_a_stop_is_gone(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    pid, brain = rlxd.start()
    assert sorted(_live()) == [("brain", brain), ("rlxd", pid)]
    records = {record.kind: record for record in daemons.list_live()}
    assert records["rlxd"].restartable is True
    assert Path(records["rlxd"].argv[0]).is_absolute()
    assert records["rlxd"].argv[1:] == ("serve", "--detach")
    # rlxd starts its brain again itself: an upgrade does not.
    assert records["brain"].restartable is False
    assert records["brain"].argv == (rlx_program(), "brain", "--stdio")

    stopped = rlxd.run("stop")
    assert stopped.returncode == 0, stopped
    assert _live() == []
    assert sorted(p.name for p in (rlxd.home / "daemons").iterdir()) == [".gate.lock"]


def test_after_a_kill_rlxd_reads_as_dead(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    pid, brain = rlxd.start()
    assert sorted(_live()) == [("brain", brain), ("rlxd", pid)]
    if sys.platform == "win32":
        # os.kill is TerminateProcess there, as Stop-Process -Force is.
        os.kill(pid, signal.SIGTERM)
    else:
        os.kill(pid, signal.SIGKILL)
    _eventually("the killed rlxd reads as dead", lambda: _live() == [])

