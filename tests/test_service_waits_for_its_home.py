"""rlx's service and its watcher while their home's disk is not connected (0.10.8): each lets go of
the home, waits, and goes on by itself."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from aisquare.core import home_away, locking, selfcli
from aisquare.services import service_host, watch
from aisquare.services.service_host import PartHealth
from tests.test_home_away import Kept, kept

__all__ = ["kept"]  # a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the service is POSIX-only")


def _until(there: Callable[[], bool], what: str, *, within: float = 20.0) -> None:
    deadline = time.monotonic() + within
    while not there():
        assert time.monotonic() < deadline, what
        time.sleep(0.02)


class Ticking:
    """A part that counts its ticks."""

    name = "probe"
    first = 0.0
    every = 0.05

    def __init__(self) -> None:
        self.ticks, self.stopped = 0, False

    def start_part(self) -> None: ...

    def tick_part(self) -> PartHealth:
        self.ticks += 1
        return PartHealth("ok")

    def stop_part(self) -> None:
        self.stopped = True


def test_the_service_lets_go_of_a_home_whose_disk_is_pulled(kept: Kept) -> None:
    part, ended = Ticking(), []

    def body() -> None:
        try:
            service_host.run_service(parts=[part], signals=False)
        except service_host.HomeLeft as exc:
            ended.append(str(exc))

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    _until(lambda: part.ticks > 2, "it runs")
    kept.pull()
    before = kept.everything()
    thread.join(20)

    assert not thread.is_alive() and part.stopped
    assert ended == [
        f"rlx's files are in {kept.folder}, and that disk is not connected. Connect it, then try "
        "again."
    ]
    assert kept.everything() == before, "neither a status nor a log in an empty place"


def test_the_service_waits_for_its_home_and_says_why_once(
    kept: Kept, capfd: pytest.CaptureFixture[str]
) -> None:
    assert service_host.wait_for_the_home(every=0.01, signals=False), "there: no wait"
    assert capfd.readouterr().err == ""
    kept.pull()
    came: list[bool] = []
    waiting = threading.Thread(
        target=lambda: came.append(service_host.wait_for_the_home(every=0.02, signals=False)),
        daemon=True,
    )
    waiting.start()
    time.sleep(0.3)
    assert waiting.is_alive() and not came
    kept.plug()
    waiting.join(20)

    assert came == [True]
    assert capfd.readouterr().err.count("waits: rlx's files are in") == 1

    kept.pull()
    stop = threading.Event()
    stop.set()
    assert not service_host.wait_for_the_home(stop, every=0.01, signals=False)


def test_the_command_runs_through_a_disk_pulled_and_connected_again(kept: Kept) -> None:
    """The real process, which starts itself anew: one pid from the start to the end, as the one
    the system started at login must be."""
    log = kept.person / "stderr"
    env = {**os.environ, "HOME": str(kept.person), "DO_NOT_TRACK": "1"}
    with log.open("wb") as err:
        service = subprocess.Popen(
            selfcli.argv_for(["service", "run", "--at-login"]), env=env, stderr=err
        )
    status = kept.link / "service" / "status.json"
    found = [p for p in (status, *kept.folder.rglob("status.json")) if p.exists()]
    try:
        _until(lambda: any(kept.folder.rglob("status.json")), "it runs", within=40)
        found = list(kept.folder.rglob("status.json"))
        kept.pull()
        before = kept.everything()
        _until(lambda: b"waits: rlx's files are in" in log.read_bytes(), "it waits", within=60)
        assert service.poll() is None and kept.everything() == before
        for left in found:
            kept.disk.with_name("drawer").joinpath(left.relative_to(kept.disk)).unlink(
                missing_ok=True
            )
        kept.plug()
        _until(lambda: any(kept.folder.rglob("status.json")), "it runs again", within=60)
        assert service.poll() is None
    finally:
        service.terminate()
        service.wait(30)
    assert service.returncode == 0
    assert b"Traceback" not in log.read_bytes(), log.read_text("utf-8", "replace")


def test_a_watcher_runs_through_a_disk_pulled_and_connected_again(kept: Kept) -> None:
    """The real process too: nobody starts a watcher that stopped with its disk."""
    log, pid = kept.person / "stderr", watch.pid_path().relative_to(kept.link)
    env = {**os.environ, "HOME": str(kept.person), "DO_NOT_TRACK": "1"}
    with log.open("wb") as err:
        watcher = subprocess.Popen(
            selfcli.argv_for(["watch", "--interval", "1"]),
            env=env,
            stderr=err,
            stdout=subprocess.DEVNULL,
        )
    try:
        _until((kept.folder / pid).exists, "it runs", within=40)
        kept.pull()
        before = kept.everything()
        _until(lambda: b"watcher waits: rlx's files are in" in log.read_bytes(), "it waits")
        assert watcher.poll() is None and kept.everything() == before
        (kept.disk.with_name("drawer") / "rlx-home" / pid).unlink(missing_ok=True)
        kept.plug()
        _until((kept.folder / pid).exists, "it runs again", within=60)
        assert watcher.poll() is None
    finally:
        watcher.terminate()
        watcher.wait(30)
    assert b"Traceback" not in log.read_bytes(), log.read_text("utf-8", "replace")


def test_the_log_of_a_home_that_is_gone_takes_no_more_lines(
    kept: Kept, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    root = logging.getLogger()
    before = list(root.handlers)
    service_host.log_to_file()
    try:
        assert len(root.handlers) == len(before) + 1
        service_host._let_go_of_the_log()
        kept.pull()
        logging.getLogger("aisquare.probe").error("after")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
    assert root.handlers == before and "Logging error" not in capfd.readouterr().err
    service_host._let_go_of_the_log()  # a second time is nothing


class _Nothing:
    """A watcher with nothing to look at."""

    settings = type("Settings", (), {"interval_seconds": 0.01})()

    def tick(self) -> None:
        return None


def test_the_watcher_stops_when_its_home_is_gone(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    said: list[str] = []
    ticks: list[object] = []

    def ticked(report: object) -> None:
        ticks.append(report)
        if len(ticks) == 2:
            kept.pull()

    monkeypatch.setattr(watch, "Watcher", _Nothing)
    with pytest.raises(watch.HomeLeft, match=r"rlx's files are in .* not connected"):
        watch.run(interval=0.01, on_tick=ticked, on_error=said.append)

    assert len(ticks) == 2 and said == []


def test_a_home_moved_to_another_folder_is_let_go_of_too(kept: Kept, tmp_path: Path) -> None:
    home = home_away.Watch()
    assert home.left() is None
    (tmp_path / "other").mkdir()
    kept.folder.rename(tmp_path / "other" / "rlx-home")
    kept.link.unlink()
    kept.link.symlink_to(tmp_path / "other" / "rlx-home")
    assert home.left() is None, "the same folder under another name is the same home"
    kept.link.unlink()
    kept.link.mkdir()
    assert home.left() == "rlx's files are in another folder now."


def test_a_watcher_whose_home_goes_before_it_has_the_lock_takes_no_other(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may wait for the lock, and the home may go meanwhile and another stand in its place, with
    a watcher of its own."""
    takes = locking.acquire

    def after_a_wait(fd: int, *, wait_s: float) -> None:
        monkeypatch.setattr(locking, "acquire", takes)
        kept.pull()
        kept.link.unlink()
        watch.watch_dir().mkdir(parents=True)
        watch.pid_path().write_text("5151", encoding="utf-8")
        watch.release_path().write_text("5151 0.10.8", encoding="utf-8")
        takes(fd, wait_s=wait_s)

    def ticked(report: object) -> None:
        pytest.fail("it looks at a home that is not its own")

    monkeypatch.setattr(watch, "Watcher", _Nothing)
    monkeypatch.setattr(locking, "acquire", after_a_wait)
    with pytest.raises(watch.HomeLeft):
        watch.run(interval=0.01, on_tick=ticked)

    assert watch.pid_path().read_text("utf-8") == "5151", "the other home's watcher is left alone"
    assert watch.release_path().read_text("utf-8") == "5151 0.10.8"
