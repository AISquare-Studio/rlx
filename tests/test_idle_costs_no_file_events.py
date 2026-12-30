"""FS2: rlx costs macOS's file-event service next to nothing while nothing changes.

fseventsd takes a limited number of batches of file changes before it stops freeing memory
(``core.file_events``), and grew to 51 GB on a Mac that ran a fleet for eight days. Three quarters
of the batches rlx's own files cost it said nothing new: every rlx process replaced its record
every five seconds for the time in it, and the service its status. Now a heartbeat is written in
place, in a file held open (``core.instances._InPlace``), and the status when it says something
else. The stretch is counted whole, so that a write per tick does not come back somewhere else.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import atomic, instances, paths
from aisquare.services import service_host
from aisquare.services.service_host import PartHealth, ServiceHost

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="rlx runs no fleet there")
STRETCH = Path(__file__).with_name("writes_of_a_stretch.py")
MINUTES = 10


# --- the stretch -----------------------------------------------------------------------------


def _stretch(tmp_path: Path, *, minutes: int, turns: int) -> dict[str, int]:
    """How often each file of a home was changed over ``minutes``, five sessions taking
    ``turns`` turns a minute each; the records by their folder."""
    work = tmp_path / "work"
    work.mkdir()
    done = subprocess.run(
        [sys.executable, str(STRETCH), str(minutes), str(turns), str(work)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    said = json.loads(done.stdout.splitlines()[-1])
    assert said["live"] == 2, "the service and the window read as live all along"
    found: dict[str, int] = {}
    for name, count in said["changes"].items():
        records = name.startswith(str(paths.instances_dir().relative_to(paths.aisquare_home())))
        key = "records" if records else name
        found[key] = found.get(key, 0) + count
    return found


@posix_only
def test_ten_idle_minutes_change_one_file_once_a_minute(tmp_path: Path) -> None:
    """The status, for its times. It was 360 changes: 120 of the status and 240 heartbeats."""
    changed = _stretch(tmp_path, minutes=MINUTES, turns=0)
    status = changed.pop("service/status.json")
    assert MINUTES - 1 <= status <= MINUTES
    if sys.platform == "darwin":  # the one system whose service pays for them
        assert changed.pop("records", 0) == 0
    else:
        assert changed.pop("records") == 2 * MINUTES * 12
    assert changed == {}, "and nothing else is written while nothing happens"


@posix_only
def test_a_turn_costs_what_it_records_and_no_more(tmp_path: Path) -> None:
    """Five sessions, a turn a minute each: the database alone changes, by what a turn records
    (the prompt, its metric's start and end, and the session's state twice)."""
    changed = _stretch(tmp_path, minutes=2, turns=1)
    changed.pop("records", None)
    changed.pop("service/status.json", None)
    turns = 2 * 5
    assert 0 < changed.pop("rlx.db") <= 5 * turns
    spool = str(paths.feature_use_path().relative_to(paths.aisquare_home()))
    assert changed.pop(spool, 0) <= 2 * turns
    assert changed == {}


# --- the heartbeat ---------------------------------------------------------------------------


@pytest.fixture
def registered(monkeypatch: pytest.MonkeyPatch) -> Iterator[instances.Registration]:
    """This process registered as on macOS, wherever the test runs."""
    if sys.platform == "win32":
        pytest.skip("no record is held open on Windows")
    monkeypatch.setattr(sys, "platform", "darwin")
    with instances.gate():
        registration = instances.register(instances.describe_this_process(kind="native"))
    yield registration
    registration.deregister()


def _record(registration: instances.Registration) -> Path:
    return instances.registry_dir() / f"{registration.instance.id}.json"


def _read(path: Path) -> instances.Instance:
    found = instances.Instance.from_record(json.loads(path.read_text(encoding="utf-8")))
    assert found is not None
    return found


def test_a_heartbeat_is_written_in_place_and_reads_whole(
    registered: instances.Registration,
) -> None:
    path = _record(registered)
    registered.beat()
    inode, before = path.stat().st_ino, _read(path)
    for _ in range(20):
        registered.beat()
        now = _read(path)
        assert now == registered.instance and now.heartbeat >= before.heartbeat
        before = now
    assert path.stat().st_ino == inode, "the same file: nothing was renamed over it"
    assert [each.name for each in path.parent.iterdir() if each.suffix == ".tmp"] == []
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_a_reader_never_finds_half_a_heartbeat(registered: instances.Registration) -> None:
    """Beat after beat as fast as they go, read meanwhile as every reader does, 0.10.6 too."""
    path = _record(registered)
    registered.beat()
    done, torn, reads = threading.Event(), [], [0]

    def read() -> None:
        last = registered.instance.started_at
        while not done.is_set():
            found = instances.Instance.from_record(json.loads(path.read_text(encoding="utf-8")))
            if found is None or not last <= found.heartbeat <= datetime.now(UTC):
                torn.append(found)
                return
            last, reads[0] = found.heartbeat, reads[0] + 1

    readers = [threading.Thread(target=read, daemon=True) for _ in range(3)]
    for each in readers:
        each.start()
    for _ in range(2000):
        registered.beat()
    done.set()
    for each in readers:
        each.join(20)
    assert torn == [] and reads[0] > 0


def test_a_record_too_long_for_one_page_is_replaced_as_before(
    registered: instances.Registration, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instances, "_PAGE_BYTES", 100)
    registered.beat(kind="ssh")
    assert registered._record_file._fd is None and _read(_record(registered)).kind == "ssh"
    registered.beat()
    assert _read(_record(registered)) == registered.instance


def test_a_heartbeat_on_a_whole_second_is_as_long_as_any_other() -> None:
    """``isoformat`` leaves out microseconds that are 0: the next time would not fit."""
    whole = datetime(2026, 12, 30, 12, 0, 0, tzinfo=UTC)
    elsewhere = whole.astimezone(tz=None)
    later = whole + timedelta(microseconds=7)
    said = [instances._beaten(at) for at in (whole, elsewhere, later)]
    assert said[0] == said[1] and len({len(each) for each in said}) == 1
    assert datetime.fromisoformat(said[0]) == whole


def test_a_started_at_of_the_same_moment_is_left_alone(
    registered: instances.Registration,
) -> None:
    """The first beat may fall on the start itself: the time written over is the heartbeat's."""
    at = instances._beaten(registered.instance.started_at)
    body = json.dumps(registered.instance.to_record())
    around = instances._around(body, at)
    assert around is not None and around[0].endswith('"heartbeat": "')


def test_another_kind_a_lost_record_and_a_strangers_are_replaced_whole(
    registered: instances.Registration,
) -> None:
    path = _record(registered)
    registered.beat()
    registered.beat(kind="ssh")
    assert _read(path).kind == "ssh"
    registered.beat()
    path.unlink()
    registered.beat()
    assert _read(path) == registered.instance, "deleted, it is back at the next beat"
    registered.beat()
    path.write_text("{}", encoding="utf-8")
    os.replace(path, path.with_suffix(".aside"))
    path.with_suffix(".aside").replace(path.with_suffix(".gone"))
    path.write_text("not a record", encoding="utf-8")  # another file, put in its place
    registered.beat()
    assert _read(path) == registered.instance


def test_leaving_lets_go_of_the_record(registered: instances.Registration) -> None:
    registered.beat()
    held = registered._record_file._fd
    assert held is not None
    registered.deregister()
    with pytest.raises(OSError):
        os.fstat(held)
    assert not _record(registered).exists()


def test_elsewhere_a_heartbeat_replaces_the_record_as_before(
    registered: instances.Registration, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    registered.beat()
    first = _record(registered).stat().st_ino
    keep = os.open(_record(registered), os.O_RDONLY)  # its inode is not used again meanwhile
    registered.beat()
    os.close(keep)
    assert _record(registered).stat().st_ino != first
    assert registered._record_file._fd is None


# --- the service's status --------------------------------------------------------------------


class Part:
    name, every, first = "probe", 5.0, 0.0

    def __init__(self) -> None:
        self.detail = "as before"

    def start_part(self) -> None: ...

    def stop_part(self) -> None: ...

    def tick_part(self) -> PartHealth:
        return PartHealth("ok", self.detail)


def test_the_status_is_written_when_it_says_something_else(tmp_path: Path) -> None:
    now, part = [100.0], Part()
    written = tmp_path / "service" / "status.json"
    host = ServiceHost([part], clock=lambda: now[0], status_path=written)
    host.start_parts()

    def look() -> dict[str, Any]:
        host.tick_parts()
        now[0] += service_host.STATUS_SECONDS
        found: dict[str, Any] = json.loads(written.read_text(encoding="utf-8"))
        return found

    first = look()
    assert look() == look() == first, "only its times moved: not written"
    part.detail = "something new"
    changed = look()
    assert changed["parts"]["probe"]["detail"] == "something new", "said at the next look"
    written.unlink()
    assert look()["parts"] != {}, "gone, it is put back"


def test_the_statuss_times_are_never_much_over_a_minute_old(tmp_path: Path) -> None:
    now = [100.0]
    written = tmp_path / "status.json"
    host = ServiceHost([Part()], clock=lambda: now[0], status_path=written)
    host.start_parts()
    seen = []
    for _ in range(int(3 * 60 / service_host.STATUS_SECONDS)):
        host.tick_parts()
        seen.append(json.loads(written.read_text(encoding="utf-8"))["written_at"])
        now[0] += service_host.STATUS_SECONDS
    assert len(set(seen)) == 3, "once a minute while nothing else changes"


def test_a_status_that_could_not_be_written_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [100.0]
    written = tmp_path / "status.json"
    host = ServiceHost([Part()], clock=lambda: now[0], status_path=written)
    host.start_parts()
    real, refuse = atomic.write_replacing, [True]

    def write(*args: Any, **kwargs: Any) -> Any:
        if refuse[0]:
            raise OSError("full")
        return real(*args, **kwargs)

    monkeypatch.setattr(atomic, "write_replacing", write)
    host.tick_parts()
    assert not written.exists()
    refuse[0] = False
    now[0] += service_host.STATUS_SECONDS
    host.tick_parts()
    assert written.exists(), "the next look writes it: the failed one is not taken as said"
