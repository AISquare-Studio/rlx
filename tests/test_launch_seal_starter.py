"""``core.launch_seal``'s starter: the process a start's record names, and whether it is gone.

A record with no row in the store is a start under way while that process runs, and one cut off
once it is gone; *Quit rlx and stop agents* and *Restart agents* close the window of the second
kind alone (``fleet.end_cut_off_starts``, live in ``tests/test_quit_and_restart_live.py``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.core import launch_seal, procs
from aisquare.models import LaunchSpec


def _record(starter: launch_seal.Starter | None) -> launch_seal.LaunchRecord:
    return launch_seal.LaunchRecord(
        id="agt-1",
        project_id="prj_a",
        project_root="/a",
        role="coder",
        agent="claude-code",
        binary="claude",
        cwd="/a",
        spec=LaunchSpec(binary="claude"),
        label="coder-1",
        starter=starter,
    )


def test_the_process_that_runs_a_start_is_not_gone_and_its_record_keeps_it() -> None:
    record = _record(launch_seal.this_process())
    assert record.starter is not None and record.starter.pid == os.getpid()
    assert launch_seal.write(record) is None

    launch_seal.relabel("agt-1", "coder-2")  # a rewrite keeps what it does not change

    (kept,) = launch_seal.written_since(datetime.now(tz=UTC) - timedelta(minutes=1))
    assert (kept.label, kept.starter) == ("coder-2", record.starter)
    assert not launch_seal.starter_gone(kept)


def test_a_process_that_has_ended_is_gone() -> None:
    ended = subprocess.Popen([sys.executable, "-c", ""])
    ended.wait(timeout=60)

    assert launch_seal.starter_gone(_record(launch_seal.Starter(pid=ended.pid, started="then")))
    assert launch_seal.starter_gone(_record(launch_seal.Starter(pid=ended.pid)))


def test_a_pid_another_process_has_now_is_not_the_starter() -> None:
    assert procs.inspect(os.getpid()) is not None, "the premise: this process can be asked about"
    assert launch_seal.starter_gone(_record(launch_seal.Starter(pid=os.getpid(), started="then")))


@pytest.mark.parametrize("how", ["no starter", "no start time", "not to be asked about"])
def test_a_starter_that_cannot_be_told_is_not_taken_for_gone(
    how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A record of an rlx that kept none, one written where ``ps`` is refused, and a process
    that will not be inspected: the start is left alone."""
    starter = launch_seal.Starter(pid=os.getpid(), started=None if "time" in how else "then")
    if "asked" in how:
        monkeypatch.setattr(procs, "inspect", lambda pid: None)

    assert not launch_seal.starter_gone(_record(None if how == "no starter" else starter))
