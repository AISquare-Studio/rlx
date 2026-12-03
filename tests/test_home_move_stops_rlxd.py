"""The home's move stops rlxd before it moves anything, and starts it again on the new home (#75).

0.10.2.1's move pauses every agent, the watcher, Remote, rlx's other windows and its service,
but it knew no rlxd. In 0.11.0, rlxd and its brain register in the home's daemon registry
(``core.daemons``), so the move either moved the home under a running rlxd (0.10.2) or refused
it as "a later release's process" (0.10.2.1, which also refused 0.11.0's own registered watcher
and an agent's MCP server). Now the move reads rlxd first (``home_migration.rlxd_on_home``),
stops it before any agent pauses, and starts it again from its record, told the home where the
move left it by #74's rule (``core.spawn.rlxd_env``): the new one after a move, the old one
after a move refused or rolled back.

The rlxd here is the real one (``RLXD_BIN``, a debug build), run in a user home of its own,
laid out before 0.10.2, on a short path (a Unix socket's path must fit about 100 bytes). Those
tests skip without ``RLXD_BIN``, as tests/real_rlxd.py's do; rlxd.yml's interop step runs them
through tests/test_daemon_registry.py. The others run in every suite. Nothing here reads or
writes this machine's home, fleet, tmux or Keychain: the home has no account to copy.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.app import UPDATE_HAND_OFF
from aisquare.core import daemons, locking, paths, procs
from aisquare.core.store import store_session
from aisquare.services import home_migration, upgrade_daemons, watch
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.old_home import make_old_home
from tests.real_rlxd import _rlxd, rlx_program
from tests.test_home_migration import Installed, installed  # noqa: F401 - the fixture, by name


@dataclass
class Moving:
    """A user home of its own, with rlx's home laid out before 0.10.2 at ``~/.aisquare``."""

    user: Path
    binary: Path | None = None
    """The real rlxd (``RLXD_BIN``), for the tests that run one."""
    said: list[str] = field(default_factory=list)
    """What the move said, line by line."""
    at_the_first_step: list[tuple[str, int]] = field(default_factory=list)
    """The registry's live records as the move's first step began: what ran under the move."""

    @property
    def old(self) -> Path:
        return self.user / ".aisquare"

    @property
    def new(self) -> Path:
        return self.user / ".rlx"

    def rlxd(self, *args: str) -> subprocess.CompletedProcess[str]:
        """``rlxd <args>`` as a process of this user would run it: no home variable, so rlxd
        finds the home by its own rule (#74), ``~/.rlx`` if it exists, else ``~/.aisquare``."""
        assert self.binary is not None
        env = {
            name: value
            for name, value in os.environ.items()
            if name not in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
        }
        return subprocess.run(
            [str(self.binary), *args],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )

    def start(self) -> int:
        """Starts rlxd on the home as it is, which returns once its brain runs: rlxd's pid."""
        started = self.rlxd("serve", "--detach")
        assert started.returncode == 0, started
        pid = json.loads(started.stdout)["data"]["pid"]
        assert isinstance(pid, int)
        return pid

    def status(self) -> dict[str, Any] | None:
        """``rlxd status --json``'s data, or ``None`` when no rlxd answers on the home."""
        said = self.rlxd("status", "--json")
        try:
            envelope = json.loads(said.stdout)
        except ValueError:
            return None
        return envelope.get("data") if envelope.get("ok") else None

    def move(self) -> home_migration.Moved | None:
        """The pausing move (``rlx move-home --yes``'s), what it says kept in :attr:`said`."""
        return home_migration.move_home(pause=True, say=self.said.append)


def _same(left: str | Path, right: str | Path) -> bool:
    return Path(left).resolve() == Path(right).resolve()


def _live() -> list[tuple[str, int]]:
    return sorted((daemon.kind, daemon.pid) for daemon in daemons.list_live(prune=False))


@pytest.fixture
def moving(monkeypatch: pytest.MonkeyPatch) -> Iterator[Moving]:
    """The user's home on a short path, rlx's laid out before 0.10.2 with its store made; each
    move step's start noted (:attr:`Moving.at_the_first_step`)."""
    user = Path(tempfile.mkdtemp(prefix="rlxm-"))
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("USERPROFILE", str(user))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR, "TMUX_PANE"):
        monkeypatch.delenv(name, raising=False)
    make_old_home(user)
    with store_session():
        pass  # the store, made in the old layout, as the first command on the home makes it
    assert paths.home_of() == (user / ".aisquare", paths.OLD)
    built = Moving(user)
    backup = home_migration._MOVE_STEPS["backup"]

    def noted(journal: home_migration.Journal) -> None:
        built.at_the_first_step.extend(_live())
        backup(journal)

    monkeypatch.setitem(home_migration._MOVE_STEPS, "backup", noted)
    try:
        yield built
    finally:
        shutil.rmtree(user, ignore_errors=True)


@pytest.fixture
def with_rlxd(moving: Moving, monkeypatch: pytest.MonkeyPatch) -> Iterator[Moving]:
    """:func:`moving` with the real rlxd installed beside rlx (``RLXD_BIN``, as
    ``upgrade_daemons.installed_rlxd`` finds it): its children's programs are this checkout's
    ``rlx`` and no ``claude``, in this process's environment too, so the rlxd the move starts
    again has them. Every rlxd still running at the end is stopped, on either home."""
    moving.binary = _rlxd()
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: moving.binary)
    monkeypatch.setenv("RLXD_CLAUDE_BIN", str(moving.user / "no-claude"))
    monkeypatch.setenv("RLXD_RLX_BIN", rlx_program())
    started: list[int] = []
    try:
        yield moving
    finally:
        started += [pid for kind, pid in _live() if kind == "rlxd"]
        for home in (moving.new, moving.old):
            if home.is_dir() and not home.is_symlink():
                done = moving.rlxd("stop")
                if done.returncode != 0:
                    break
        for pid in started:
            if procs.alive(pid):
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)


# --- the move with no rlxd: as 0.10.2.1's ------------------------------------------------------


def test_with_no_rlxd_running_or_installed_the_move_is_0_10_2_1_s(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlxd not installed, none running: nothing of rlxd is read, stopped, started or said."""
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: None)
    found = home_migration.what_pauses()
    assert found.blocked == () and found.rlxd is None
    assert not any("rlxd" in line for line in found.lines())

    moved = moving.move()

    assert moved is not None and _same(moved.new_root, moving.new)
    assert paths.home_of() == (moving.new, paths.NEW)
    assert not any("rlxd" in line for line in [*moving.said, *moved.resumed, *moved.notes])
    assert _live() == []


# --- 0.11.0's own registry: what the pause stops is not "a later release's process" ------------


def test_the_registered_watcher_the_pause_stops_refuses_nothing_and_anything_left_refuses(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.10.2.1 read 0.11.0's daemon registry as a later release's and refused the move for the
    watcher it would itself stop (#756's merge, probed). Now a registered watcher the pause
    stops is left to the pause; registered, it is named in rlx's words, never as a process this
    release does not know; and an MCP server no paused agent runs still refuses, up front."""
    holder = _registered("watch", restartable=True)
    try:
        # The watcher runs, as its own lock says (``watch.running_pid``): the pause stops it.
        monkeypatch.setattr(watch, "running_pid", lambda: holder.pid)
        stopped = home_migration.what_pauses()
        # Registered, yet no watcher the pause would stop: it refuses, in rlx's words.
        monkeypatch.setattr(watch, "running_pid", lambda: None)
        left = home_migration.what_pauses()
    finally:
        _end(holder)
    assert stopped.blocked == () and stopped.watcher == holder.pid
    assert left.blocked == (f"the watcher (pid {holder.pid}) runs on the home: quit it",)
    server = _registered("serve", restartable=False)
    try:
        blocked = home_migration.what_pauses().blocked
    finally:
        _end(server)
    assert blocked == (f"rlx's MCP server (pid {server.pid}) runs on the home: quit it",)


def test_an_mcp_server_below_a_process_the_pause_stops_is_left_to_it() -> None:
    """``serve --stdio`` ends with its client: one below a pid the pause stops (an agent's pane,
    a session it ends) is handled; one below none is not."""
    parent = subprocess.Popen(
        [sys.executable, "-c", "import subprocess, sys, time; "
         "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
         "print(c.pid, flush=True); time.sleep(30)"],
        stdout=subprocess.PIPE,
        text=True,
    )  # fmt: skip
    try:
        assert parent.stdout is not None
        child = int(parent.stdout.readline())
        assert home_migration._runs_below(child, {parent.pid})
        assert home_migration._runs_below(parent.pid, {parent.pid})
        assert not home_migration._runs_below(os.getpid(), {parent.pid})
        assert not home_migration._runs_below(child, set())
    finally:
        parent.kill()
        parent.wait()


@dataclass
class _Holder:
    pid: int
    fd: int
    lock: Path


def _registered(kind: str, *, restartable: bool) -> _Holder:
    """A live record of ``kind`` in the home's registry, of this process: its lock held, as a
    running daemon holds its own."""
    record = daemons.describe_this_process(
        cast(daemons.Kind, kind),
        argv=[sys.executable, "-m", "aisquare", kind],
        restartable=restartable,
    )
    folder = daemons.registry_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = folder / f"{record.id}.lock"
    fd = locking.open_lock_file(lock)
    locking.acquire(fd, wait_s=0)
    (folder / f"{record.id}.json").write_text(json.dumps(record.to_record()), encoding="utf-8")
    return _Holder(record.pid, fd, lock)


def _end(holder: _Holder) -> None:
    os.close(holder.fd)
    for path in (holder.lock, holder.lock.with_suffix(".json")):
        path.unlink(missing_ok=True)


# --- with the real rlxd (RLXD_BIN) ------------------------------------------------------------


def test_a_running_rlxd_is_stopped_before_the_move_and_runs_again_on_the_new_home(
    with_rlxd: Moving,
) -> None:
    """The case #75 is for: rlxd runs on the old home as the move begins. It is listed among
    what pauses, nothing is moved while it runs (not even its brain), and once the home has
    moved it runs again from a new pid, on ``~/.rlx``: its status, its registry record and
    rlx's own home agree."""
    moving = with_rlxd
    pid = moving.start()
    before = moving.status()
    assert before is not None and _same(before["paths"]["home"], moving.old)
    found = home_migration.what_pauses()
    assert found.blocked == () and found.rlxd is not None and found.rlxd.pid == pid
    assert "rlxd, the app's daemon" in found.lines() and found.anything

    moved = moving.move()

    assert moved is not None and _same(moved.new_root, moving.new)
    assert moving.at_the_first_step == [], "nothing of rlxd ran under the move"
    assert not procs.alive(pid) or pid not in [p for _, p in _live()]
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.new)
    assert paths.home_of() == (moving.new, paths.NEW)
    assert ("rlxd", after["pid"]) in _live(), "registered in the new home's registry"
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in moved.resumed
    assert moving.said.index("stopping rlxd") < moving.said.index("starting rlxd again")
    assert home_migration.pause_left() is None


def test_an_rlxd_the_move_could_not_start_again_refuses_it_with_nothing_stopped(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlxd not installed beside rlx, yet one runs (a build of its own): the move could stop it
    but never start it again, so it refuses up front, and rlxd runs on as it was."""
    moving = with_rlxd
    pid = moving.start()
    monkeypatch.setattr(upgrade_daemons, "installed_rlxd", lambda: None)
    why = (
        f"rlxd (pid {pid}) runs on the home, and the move could not start it again after it "
        "(no rlxd is installed beside rlx to start it again): stop it"
    )
    assert home_migration.what_pauses().blocked == (why,)

    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()

    assert refused.value.reason == why
    _unmoved_with_rlxd_at(moving, pid)


def test_rlxd_with_a_run_in_flight_refuses_the_move_even_one_begun_after_the_read(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rlxd's stop would end its runs: one in flight refuses the move up front, as ``rlx
    upgrade`` refuses without ``--wait-runs``; one begun between the read and the stop refuses
    it there, with nothing stopped."""
    moving = with_rlxd
    pid = moving.start()
    run = {"run_id": "run_1", "kind": "start", "state": "running"}
    monkeypatch.setattr(upgrade_daemons, "_runs_now", lambda rlxd: (run,))
    why = "rlxd has 1 run in flight, which its stop for the move would end: let it finish"
    assert home_migration.what_pauses().blocked == (why,)
    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()
    assert refused.value.reason == why
    _unmoved_with_rlxd_at(moving, pid)

    asked: list[int] = []

    def begun_after_the_read(rlxd: Any) -> tuple[dict[str, Any], ...]:
        asked.append(1)
        return () if len(asked) == 1 else (run,)

    monkeypatch.setattr(upgrade_daemons, "_runs_now", begun_after_the_read)
    with pytest.raises(home_migration.MigrationRefused) as late:
        moving.move()
    assert late.value.reason == why and len(asked) == 2
    _unmoved_with_rlxd_at(moving, pid)


def test_an_rlxd_that_will_not_stop_refuses_the_move_and_runs_on(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlxd stop`` fails and rlxd still runs when the wait for it ends: the move does not
    start, nothing is paused, and rlxd runs on, on the old home, a helper set to start it again
    should it end later (as an upgrade's is)."""
    moving = with_rlxd
    pid = moving.start()

    def stop_fails(self: upgrade_daemons.Rlxd) -> None:
        raise upgrade_daemons.RlxdError("stop_failed", "rlxd stop failed")

    helped: list[int] = []

    def helper(daemon: Any) -> Path:
        helped.append(daemon.pid)
        return moving.user / "restart.log"

    monkeypatch.setattr(upgrade_daemons.Rlxd, "stop", stop_fails)
    monkeypatch.setattr(upgrade_daemons, "STOP_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(upgrade_daemons, "restart_when_gone", helper)

    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()

    assert refused.value.reason == (
        f"rlxd (pid {pid}) did not stop within 1 s: it runs on, and starts again should it end"
    )
    assert helped == [pid]
    assert "starting rlxd again" not in moving.said, "never stopped, so never started"
    _unmoved_with_rlxd_at(moving, pid)


def test_an_rlxd_that_does_not_start_again_is_said_plainly_and_the_move_stays_made(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The move is made; rlxd, stopped for it, does not start again (its program gone, say):
    the move says so, with how to start it, and is not undone for it."""
    moving = with_rlxd
    pid = moving.start()
    gone = OSError(2, "No such file or directory", str(moving.binary))

    def cannot_start(daemon: Any) -> None:
        raise gone

    monkeypatch.setattr(upgrade_daemons, "spawn_daemon", cannot_start)

    moved = moving.move()

    assert moved is not None and _same(moved.new_root, moving.new)
    assert paths.home_of() == (moving.new, paths.NEW)
    assert (
        f"rlxd did not start again on {paths.shown(moving.new)} ({gone}): start it by hand "
        "(rlxd serve --detach)"
    ) in moved.resumed
    assert moving.status() is None and not procs.alive(pid) and _live() == []
    assert home_migration.pause_left() is None


def test_whatever_raises_as_rlxd_starts_again_is_said_and_the_move_stays_made(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start of rlxd after the move never raises into it: whatever goes wrong there (here
    its registry unreadable) is said in the same plain line, and the move, made, stays made."""
    moving = with_rlxd
    moving.start()

    def unreadable(daemon: Any, rlxd: Any) -> str | None:
        raise RuntimeError("the daemon registry could not be read")

    monkeypatch.setattr(upgrade_daemons, "start_again", unreadable)

    moved = moving.move()

    assert moved is not None and paths.home_of() == (moving.new, paths.NEW)
    assert (
        f"rlxd did not start again on {paths.shown(moving.new)} (the daemon registry could not "
        "be read): start it by hand (rlxd serve --detach)"
    ) in moved.resumed
    assert home_migration.pause_left() is None


def test_a_move_rolled_back_starts_rlxd_again_on_the_old_home(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step fails and the move rolls back: rlxd, stopped first, runs again on the home as it
    was, from a new pid."""
    moving = with_rlxd
    pid = moving.start()

    def fails(journal: home_migration.Journal) -> None:
        raise RuntimeError("the check found a row it cannot replay")

    monkeypatch.setitem(home_migration._MOVE_STEPS, "check", fails)

    with pytest.raises(home_migration.MigrationFailed) as failed:
        moving.move()

    assert failed.value.rolled_back
    assert f"rlxd runs again, on {paths.shown(moving.old)}" in failed.value.resumed
    assert paths.home_of() == (moving.old, paths.OLD) and not moving.new.exists()
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.old)


def test_the_app_s_move_home_row_stops_rlxd_first_and_starts_it_on_the_new_home(
    with_rlxd: Moving,
    installed: Installed,  # noqa: F811
) -> None:
    """rlx.app's ⬆ Move rlx's home runs ``rlx upgrade --one-click`` (``UPDATE_HAND_OFF``): on
    the latest release that is the move alone, by the detached mover's ``move-home --yes`` (here
    run in this process), which stops rlxd before anything else and starts it on ``~/.rlx``."""
    moving = with_rlxd
    pid = moving.start()

    result = CliRunner().invoke(app, list(UPDATE_HAND_OFF))

    assert result.exit_code == 0, result.output
    assert [argv[-4:] for argv in installed.captured if "move-home" in argv] == [
        ["--json", "move-home", "--yes", "--progress"]
    ]
    said = result.output
    assert said.index("… stopping rlxd") < said.index("… starting rlxd again")
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in said
    assert moving.at_the_first_step == []
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.new)


def _unmoved_with_rlxd_at(moving: Moving, pid: int) -> None:
    """Nothing moved or paused, and the same rlxd answering on the old home."""
    assert paths.home_of() == (moving.old, paths.OLD) and not moving.new.exists()
    assert paths.unfinished_home_move() is None
    assert home_migration.pause_left() is None
    now = moving.status()
    assert now is not None and now["pid"] == pid
    assert _same(now["paths"]["home"], moving.old)
