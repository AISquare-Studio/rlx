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
import errno
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.app import UPDATE_HAND_OFF
from aisquare.core import daemons, locking, paths, procs
from aisquare.core import program as prog
from aisquare.core.store import store_session
from aisquare.services import home_migration, lifecycle, upgrade_daemons, watch
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.old_home import make_old_home
from tests.real_rlxd import _rlxd, gives_the_real_rlxd, rlx_program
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
@gives_the_real_rlxd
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
        upgrade_daemons.end_pending_restarts("rlxd")  # a helper a test left waiting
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
    record: daemons.Daemon


def _registered(
    kind: str, *, restartable: bool, host: str | None = None, argv: list[str] | None = None
) -> _Holder:
    """A live record of ``kind`` in the home's registry, of this process (of ``host`` when
    given): its lock held, as a running daemon holds its own."""
    record = daemons.describe_this_process(
        cast(daemons.Kind, kind),
        argv=argv or [sys.executable, "-m", "aisquare", kind],
        restartable=restartable,
    )
    if host is not None:
        record = replace(record, host=host)
    folder = daemons.registry_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = folder / f"{record.id}.lock"
    fd = locking.open_lock_file(lock)
    locking.acquire(fd, wait_s=0)
    (folder / f"{record.id}.json").write_text(json.dumps(record.to_record()), encoding="utf-8")
    return _Holder(record.pid, fd, lock, record)


def _end(holder: _Holder) -> None:
    """The daemon ends as a registered one leaves (``Registration.deregister``): its record,
    its lock let go, then its lock file, each delete tried again while Windows refuses it. A
    reader polling the registry (the restart helper) holds a record open for its read, and
    Python opens files without sharing their deletion: a bare ``unlink`` then fails with
    ``WinError 32``, where rlx's leave and rlxd's (``registry.rs``) wait for the read."""
    daemons.REGISTRY.leave(holder.record.id, holder.fd)


class _Killed(BaseException):
    """A kill -9 at that point, as near as a test in this process gets: nothing catches it, so
    the run stops there, its journal and its pause record left as they were."""


def _killed(*args: Any, **kwargs: Any) -> None:
    raise _Killed


def _no_space(journal: home_migration.Journal) -> None:
    """A full disk, as the move writes its journal again."""
    raise OSError(
        errno.ENOSPC,
        "No space left on device",
        str(home_migration._move_journal_path(journal.root)),
    )


def test_a_refusal_with_the_move_part_way_resumes_nothing_and_keeps_the_record(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's B1, on 0.10.2.1's own path: a run killed after the rename, then one refused as it
    takes the move up (its journal cannot be written), brings nothing back on the home half
    moved and keeps the record; the run after finishes the move and resumes, on ~/.rlx."""
    rewrite = home_migration._MOVE_STEPS["rewrite"]
    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", _killed)
    with pytest.raises(_Killed):
        moving.move()
    assert paths.unfinished_home_move() is not None and home_migration.pause_left() is not None
    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", rewrite)
    resumed: list[Path] = []
    resume = home_migration._resume_everything

    def noted(pause: home_migration.Pause, root: Path, say: Callable[[str], None]) -> Any:
        resumed.append(root)
        return resume(pause, root, say)

    monkeypatch.setattr(home_migration, "_resume_everything", noted)
    save = home_migration._save_move_journal
    monkeypatch.setattr(home_migration, "_save_move_journal", _no_space)

    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()

    assert resumed == [] and refused.value.resumed == []
    assert refused.value.reason.endswith(
        "No space left on device): free space on its disk, or make its folder writable, then "
        "run the move again: it goes on from where it stopped. The home's move is part-way: "
        "nothing is started on it until the move is run again, which finishes it and brings "
        "everything back"
    )
    assert paths.unfinished_home_move() is not None and home_migration.pause_left() is not None
    monkeypatch.setattr(home_migration, "_save_move_journal", save)
    moved = moving.move()
    assert moved is not None and [_same(root, moving.new) for root in resumed] == [True]
    assert home_migration.pause_left() is None and paths.unfinished_home_move() is None


def test_a_part_way_refusal_is_said_part_way_by_move_home_its_json_and_upgrade(
    moving: Moving,
    installed: Installed,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#75's MINOR C: a run that takes up a move left part-way and is refused (its journal
    cannot be written: a full disk) leaves the home half moved. ``rlx move-home`` says the
    move is still part-way, never "the home was not moved"; its JSON says ``rolled_back``
    false and ``part_way`` true; and ``rlx upgrade``, which reads that answer back from the
    mover, says the move is part-way and to run it again, in its JSON too."""
    rewrite = home_migration._MOVE_STEPS["rewrite"]
    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", _killed)
    with pytest.raises(_Killed):
        moving.move()
    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", rewrite)
    save = home_migration._save_move_journal
    monkeypatch.setattr(home_migration, "_save_move_journal", _no_space)
    runner = CliRunner()

    said = runner.invoke(app, ["move-home", "--yes"])
    answered = runner.invoke(app, ["--json", "move-home", "--yes"])
    upgraded = runner.invoke(app, ["upgrade", "--yes"])
    upgraded_json = runner.invoke(app, ["--json", "upgrade", "--yes"])

    text = said.output.replace("\n", " ")
    assert said.exit_code == 1 and "the home's move is still part-way: " in text, text
    assert "No space left on device" in text and "the home was not moved" not in text
    answer = json.loads(answered.stdout.strip().splitlines()[-1])
    assert answered.exit_code == 1 and answer["error"] == "home_move_refused", answer
    assert answer["message"].startswith(home_migration.STILL_PART_WAY), answer
    assert answer["rolled_back"] is False and answer["part_way"] is True
    up = upgraded.output.replace("\n", " ")
    assert upgraded.exit_code == 1 and "✗ the home's move is part-way: " in up, up
    assert f"run {prog.word()} upgrade again to finish it" in up, up
    assert "the home was not moved" not in up and "still part-way" not in up, up
    home = json.loads(upgraded_json.stdout.strip().splitlines()[-1])["home"]
    assert home["rolled_back"] is False and home["part_way"] is True, home
    assert "No space left on device" in home["problem"]
    assert paths.unfinished_home_move() is not None
    monkeypatch.setattr(home_migration, "_save_move_journal", save)
    done = runner.invoke(app, ["--json", "move-home", "--yes"])
    assert done.exit_code == 0, done.output
    assert paths.home_of() == (moving.new, paths.NEW)


def test_a_failure_that_leaves_the_move_part_way_starts_no_service_and_the_next_run_does(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's MINOR D: a step that fails once the move can only go forward (its Keychain
    logins being deleted) leaves it part-way, not rolled back. rlx's service, which the move
    stopped, is not started on the home half moved, as rlxd and the agents are not: the record
    keeps its stop, the failure says so, and the next run finishes the move and starts it."""
    ran = [True]  # the service runs as the first move begins; never again
    started: list[str | None] = []
    monkeypatch.setattr(home_migration, "_stop_the_service", lambda: ran.pop() if ran else False)

    def start() -> str:
        unfinished = paths.unfinished_home_move()
        started.append(None if unfinished is None else str(unfinished))
        return "the rlx service runs again (pid 1)"

    monkeypatch.setattr(home_migration, "_start_the_service_again", start)
    forget = home_migration._MOVE_STEPS["forget"]

    def forget_fails(journal: home_migration.Journal) -> None:
        journal.forgetting = True
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setitem(home_migration._MOVE_STEPS, "forget", forget_fails)

    with pytest.raises(home_migration.MigrationFailed) as failed:
        moving.move()

    assert not failed.value.rolled_back and failed.value.part_way
    assert started == [] and failed.value.resumed == []
    assert failed.value.reason.endswith(
        "The home's move is part-way: rlx's service stays stopped until the move is run again, "
        "which finishes it and brings everything back"
    )
    left = home_migration.pause_left()
    assert left is not None and left.service and paths.unfinished_home_move() is not None
    monkeypatch.setitem(home_migration._MOVE_STEPS, "forget", forget)

    moved = moving.move()

    assert moved is not None and paths.unfinished_home_move() is None
    assert started == [None] and "the rlx service runs again (pid 1)" in moved.notes
    assert home_migration.pause_left() is None


def test_rlxd_is_stopped_before_anything_pauses_and_started_before_anything_resumes(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's MINOR 3 (M1, M5), acceptance (1): rlxd stops before any agent pauses, and starts
    again before any agent resumes."""
    order: list[str] = []
    monkeypatch.setattr(home_migration, "_stop_rlxd", lambda *a: order.append("stop rlxd"))
    monkeypatch.setattr(home_migration, "_pause_everything", lambda *a: order.append("pause"))
    assert moving.move() is not None
    assert order == ["stop rlxd", "pause"]

    order.clear()
    monkeypatch.setattr(home_migration, "_start_rlxd_again", lambda *a: order.append("rlxd"))
    monkeypatch.setattr(home_migration, "resume_line", lambda pause, agent: "go on")
    monkeypatch.setattr(
        home_migration, "_resume_agent", lambda agent, line: order.append(agent.label)
    )
    agent = home_migration.PausedAgent(
        project_id="p1", project="p", agent_id="a1", label="coder-1", role="coder", state="paused"
    )
    pause = home_migration.Pause(
        paused_at=datetime.now(UTC),
        old_root=str(moving.old),
        new_root=str(moving.new),
        named=False,
        agents=[agent],
        rlxd={"id": "0123456789ab"},
        rlxd_stopped=True,
    )
    home_migration._resume_everything(pause, moving.new, lambda line: None)
    assert order == ["rlxd", "coder-1"]


def test_an_rlxd_of_another_host_refuses_the_move_up_front(moving: Moving) -> None:
    """#75's MINOR 3 (M4): an rlxd another host sharing the home runs, which this move cannot
    stop, refuses it, nothing stopped: it is never read as no rlxd."""
    holder = _registered("rlxd", restartable=True, host="elsewhere")
    try:
        found = home_migration.what_pauses()
        with pytest.raises(home_migration.MigrationRefused) as refused:
            moving.move()
    finally:
        _end(holder)
    why = (
        f"rlxd runs on the home from elsewhere (pid {holder.pid}), where the move cannot stop "
        "it: stop it there"
    )
    assert found.blocked[0] == why and refused.value.reason == why
    assert paths.home_of() == (moving.old, paths.OLD)


def test_a_record_of_this_host_of_a_kind_this_release_does_not_know_refuses(
    moving: Moving,
) -> None:
    """#75's MINOR 3 (M10), acceptance (4): a well-formed record of this host, of a kind this
    release does not register, is no process the move stops and starts: it refuses."""
    holder = _registered("scheduler", restartable=True)
    try:
        blocked = home_migration.what_pauses().blocked
    finally:
        _end(holder)
    assert blocked == (
        f"scheduler (pid {holder.pid}), an rlx process from rlx {holder.record.version} this "
        "release does not know, runs on the home: quit it",
    )


def test_only_an_mcp_server_on_stdio_below_a_paused_process_is_left_to_the_pause(
    moving: Moving,
) -> None:
    """#75's MINOR 3 (M13): ``serve --stdio`` ends with the client the pause stops; rlx's HTTP
    server (restartable) does not, so one below a paused process still refuses the move."""
    stdio = _registered("serve", restartable=False)
    http = _registered("serve", restartable=True)
    try:
        handled = home_migration._handled_daemons(
            rlxd=None, watcher=False, stopped=lambda: {os.getpid()}
        )
        blocked = home_migration.what_pauses().blocked
    finally:
        _end(stdio)
        _end(http)
    assert stdio.record.id in handled and http.record.id not in handled
    assert blocked != ()


def test_the_restart_helper_waits_while_a_move_holds_the_home(
    moving: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's B2, the real helper: one an upgrade or a refused move left never starts its daemon
    while a move holds the home (its pause record there): it waits, and starts it once the
    move lets the home go."""
    marker = moving.user / "started"
    holder = _registered(
        "watch",
        restartable=True,
        argv=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
    )
    monkeypatch.setattr(upgrade_daemons, "RESTART_GRACE_SECONDS", 0.2)
    record = home_migration.pause_record_path(paths.home_of()[0])
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}", encoding="utf-8")
    log = upgrade_daemons.restart_when_gone(holder.record)
    try:
        _end(holder)  # the daemon ends
        assert _within(10, lambda: "holds the home (paused): waiting" in _text(log)), _text(log)
        time.sleep(1.0)
        assert not marker.exists(), "started under the move"
        record.unlink()
        assert _within(10, marker.exists), _text(log)
        assert "watch ended; started again" in _text(log)
    finally:
        upgrade_daemons.end_pending_restarts("watch")


def _within(seconds: float, done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)
    return True


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


# --- with the real rlxd (RLXD_BIN) ------------------------------------------------------------


def test_a_running_rlxd_is_stopped_before_the_move_and_runs_again_on_the_new_home(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The case #75 is for: rlxd runs on the old home as the move begins. It is listed among
    what pauses, nothing is moved while it runs (not even its brain), and once the home has
    moved it runs again from a new pid, on ``~/.rlx``: its status, its registry record and
    rlx's own home agree. The record says rlxd is stopped before it is asked to stop, and no
    longer once it runs again (#75's MINOR 3, M6 and M7)."""
    moving = with_rlxd
    pid = moving.start()
    stop, forget = upgrade_daemons.stop_daemon, home_migration._forget_pause
    flags: list[tuple[str, bool]] = []

    def stopping(record: Any, rlxd: Any) -> None:
        left = home_migration.pause_left()
        flags.append(("as it stops", left is not None and left.rlxd_stopped))
        stop(record, rlxd)

    def forgetting(root: Path) -> None:
        left = home_migration._read_pause(root)
        flags.append(("once it runs", left is not None and left.rlxd_stopped))
        forget(root)

    monkeypatch.setattr(upgrade_daemons, "stop_daemon", stopping)
    monkeypatch.setattr(home_migration, "_forget_pause", forgetting)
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
    assert flags == [("as it stops", True), ("once it runs", False)]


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


def test_open_terminals_or_ones_rlxd_cannot_count_refuse_the_move(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's MINOR 3 (M2, M3): rlxd's stop would end its terminals, so one open refuses the
    move up front; and when rlxd cannot say what it runs, the move fails closed, as an upgrade
    does. Nothing is stopped either way."""
    moving = with_rlxd
    pid = moving.start()
    call = upgrade_daemons.Rlxd.call

    def one_open(self: Any, method: str, params: Any = None) -> Any:
        if method == "pty.list":
            return {"ptys": [{"pty_id": "p1", "pid": 7, "argv": ["sh"], "exited": False}]}
        return call(self, method, params)

    monkeypatch.setattr(upgrade_daemons.Rlxd, "call", one_open)
    why = "rlxd has 1 terminal open, which its stop for the move would end: close it"
    assert home_migration.what_pauses().blocked == (why,)
    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()
    assert refused.value.reason == why
    _unmoved_with_rlxd_at(moving, pid)

    def unanswered(self: Any, method: str, params: Any = None) -> Any:
        if method in ("run.list", "pty.list"):
            raise upgrade_daemons.RlxdError("unreachable", "timed out after 2 s")
        return call(self, method, params)

    monkeypatch.setattr(upgrade_daemons.Rlxd, "call", unanswered)
    why = (
        "whether rlxd's runs and terminals would end could not be told (timed out after 2 s): "
        "stop rlxd"
    )
    with pytest.raises(home_migration.MigrationRefused) as unknown:
        moving.move()
    assert unknown.value.reason == why
    _unmoved_with_rlxd_at(moving, pid)


@pytest.mark.parametrize("killed_before", ["rewrite", "check", "forget"])
def test_a_move_left_part_way_and_refused_again_starts_no_rlxd_on_the_half_moved_home(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch, killed_before: str
) -> None:
    """#75's B1, the tester's repro: rlxd runs; the move is killed after its rename (before
    ``rewrite``, ``check`` or ``forget``), rlxd stopped and the record saying so; the next run
    is refused as it takes the move up (its journal cannot be written: a full disk). It starts
    no rlxd on the home half moved and keeps the record; the run after finishes the move and
    starts rlxd on ~/.rlx."""
    moving = with_rlxd
    pid = moving.start()
    step = home_migration._MOVE_STEPS[killed_before]
    monkeypatch.setitem(home_migration._MOVE_STEPS, killed_before, _killed)
    with pytest.raises(_Killed):
        moving.move()
    assert moving.status() is None and paths.unfinished_home_move() is not None
    left = home_migration.pause_left()
    assert left is not None and left.rlxd_stopped
    monkeypatch.setitem(home_migration._MOVE_STEPS, killed_before, step)
    save = home_migration._save_move_journal
    monkeypatch.setattr(home_migration, "_save_move_journal", _no_space)
    moving.said.clear()

    with pytest.raises(home_migration.MigrationRefused) as refused:
        moving.move()

    assert refused.value.resumed == [] and "starting rlxd again" not in moving.said
    assert refused.value.reason.endswith(
        "The home's move is part-way: rlxd stays stopped until the move is run again, which "
        "finishes it and brings everything back"
    )
    assert moving.status() is None and [kind for kind, _ in _live()] == []
    left = home_migration.pause_left()
    assert left is not None and left.rlxd_stopped and paths.unfinished_home_move() is not None
    monkeypatch.setattr(home_migration, "_save_move_journal", save)

    moved = moving.move()

    assert moved is not None and paths.home_of() == (moving.new, paths.NEW)
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in moved.resumed
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.new)
    assert home_migration.pause_left() is None


def test_a_move_left_part_way_and_refused_at_rlxd_s_stop_resumes_and_starts_nothing(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's F1 (tester-pr783b): :func:`home_migration._refused_after_pausing`'s own part-way
    hold. rlxd runs; the move is killed before its ``check``, rlxd stopped and the record
    saying so; the next run is refused at rlxd's stop, as an rlxd of another host runs on the
    home, which no move here can stop. On the home half moved it resumes nothing, starts no
    rlxd and keeps the record; once that rlxd is gone, the next run finishes the move and
    starts rlxd on ~/.rlx."""
    moving = with_rlxd
    pid = moving.start()
    check = home_migration._MOVE_STEPS["check"]
    monkeypatch.setitem(home_migration._MOVE_STEPS, "check", _killed)
    with pytest.raises(_Killed):
        moving.move()
    monkeypatch.setitem(home_migration._MOVE_STEPS, "check", check)
    assert moving.status() is None and paths.unfinished_home_move() is not None
    resumed: list[Path] = []
    resume = home_migration._resume_everything

    def noted(pause: home_migration.Pause, root: Path, say: Callable[[str], None]) -> Any:
        resumed.append(root)
        return resume(pause, root, say)

    monkeypatch.setattr(home_migration, "_resume_everything", noted)
    other = _registered("rlxd", restartable=True, host="elsewhere")
    moving.said.clear()
    try:
        with pytest.raises(home_migration.MigrationRefused) as refused:
            moving.move()
    finally:
        _end(other)

    assert resumed == [] and refused.value.resumed == [] and refused.value.part_way
    assert "starting rlxd again" not in moving.said
    assert refused.value.reason == (
        f"rlxd runs on the home from elsewhere (pid {other.pid}), where the move cannot stop "
        "it: stop it there. The home's move is part-way: rlxd stays stopped until the move is "
        "run again, which finishes it and brings everything back"
    )
    assert moving.status() is None and [kind for kind, _ in _live()] == []
    left = home_migration.pause_left()
    assert left is not None and left.rlxd_stopped and paths.unfinished_home_move() is not None

    moved = moving.move()

    assert moved is not None and paths.home_of() == (moving.new, paths.NEW)
    assert [_same(root, moving.new) for root in resumed] == [True]
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in moved.resumed
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.new)
    assert home_migration.pause_left() is None


@pytest.mark.parametrize("ended_by", ["Ctrl-C", "SIGTERM", "SIGTERM, --json-lines"])
def test_an_upgrade_ended_before_its_mover_s_record_starts_no_rlxd_under_the_move(
    with_rlxd: Moving,
    installed: Installed,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ended_by: str,
) -> None:
    """#75's MINOR A, the tester's repro: ``rlx upgrade --restart-daemons`` stops rlxd,
    installs, and follows the detached mover; Ctrl-C or SIGTERM lands in the mover's first
    second, before it writes the record that holds the home. Here the mover is held just
    before that write, and goes on as rlxd is spawned (or, with none spawned, once the upgrade
    has ended); rlxd's exec is delayed past the move's one check that nothing runs on the home
    (a just-swapped binary's first launch, a loaded machine: 0.5 s and 1.5 s did it in the
    tester's runs); the backup takes 3 s. rlxd was started again on ~/.aisquare and ran under
    the move from its backup on. Now the upgrade holds rlxd for the mover it started, and its
    end says so (MINOR B: never "the daemons it stopped run again"): no rlxd runs at any step,
    and the move is made."""
    moving = with_rlxd
    moving.start()
    installed.latest = "0.10.3"
    # rlxd is kept, not swapped: started again, it reports the version it had.
    monkeypatch.setattr(upgrade_daemons.Around, "swap_rlxd", lambda self: None)
    going_on = threading.Event()
    checked = threading.Event()
    save_pause = home_migration._save_pause
    writes: list[Path] = []

    def held_before_the_record(root: Path, pause: home_migration.Pause) -> None:
        if not writes:
            assert going_on.wait(60), "the mover was never let go"
        writes.append(root)
        save_pause(root, pause)

    monkeypatch.setattr(home_migration, "_save_pause", held_before_the_record)
    what_still_runs = home_migration._what_still_runs

    def the_one_check() -> str | None:
        try:
            return what_still_runs()
        finally:
            checked.set()

    monkeypatch.setattr(home_migration, "_what_still_runs", the_one_check)
    spawn = upgrade_daemons.spawn_daemon

    def exec_delayed(daemon: daemons.Daemon) -> None:
        going_on.set()
        if daemon.kind != "rlxd":
            spawn(daemon)
            return

        def later() -> None:
            checked.wait(60)
            spawn(daemon)

        threading.Thread(target=later, daemon=True).start()

    monkeypatch.setattr(upgrade_daemons, "spawn_daemon", exec_delayed)
    seen: list[tuple[str, list[int]]] = []
    for name, run in dict(home_migration._MOVE_STEPS).items():

        def slow(journal: home_migration.Journal, name: str = name, run: Any = run) -> None:
            seen.append((name, [pid for kind, pid in _live() if kind == "rlxd"]))
            if name == "backup":
                time.sleep(3)
            run(journal)

        monkeypatch.setitem(home_migration._MOVE_STEPS, name, slow)
    failed: list[BaseException] = []

    def the_mover() -> None:
        try:
            moving.move()
        except BaseException as exc:
            failed.append(exc)

    mover = threading.Thread(target=the_mover)

    class Detached:
        """The mover, a thread here (a real one is a process of its own): it runs on after the
        upgrade that started it ends."""

        returncode = None

        def poll(self) -> int | None:
            return None if mover.is_alive() else 0

    def spawn_mover(argv: Any, out: Any) -> Detached:
        mover.start()
        return Detached()

    monkeypatch.setattr(lifecycle, "_spawn_mover", spawn_mover)
    signal_ = KeyboardInterrupt if ended_by == "Ctrl-C" else upgrade_daemons.Interrupted

    def interrupted(seconds: float) -> None:
        raise signal_

    monkeypatch.setattr(lifecycle, "_mover_sleep", interrupted)
    lines = ["--json-lines"] if ended_by.endswith("--json-lines") else []

    result = CliRunner().invoke(app, ["upgrade", "--yes", "--restart-daemons", *lines])
    going_on.set()
    mover.join(120)

    assert result.exit_code != 0 and not mover.is_alive() and failed == [], failed
    assert [name for name, _ in seen] == list(home_migration._MOVE_STEPS)
    assert all(rlxds == [] for _, rlxds in seen), seen
    assert paths.home_of() == (moving.new, paths.NEW)
    assert moving.status() is None and [kind for kind, _ in _live()] == []
    held = "rlxd: not started again while the home's move still runs"
    if lines:
        events = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        ended = [e["data"]["message"] for e in events if e["type"] == "upgrade.error"]
        assert ended == [
            f"the upgrade was ended (SIGTERM); not every daemon it stopped runs again: {held}. "
            "Start it by hand once the home's move ends (rlxd serve --detach for rlxd)"
        ], events
        return
    said = result.output.replace("\n", " ")
    assert f"✗ start_daemons: {held}" in said, said
    if ended_by == "SIGTERM":
        assert "the upgrade was ended (SIGTERM); not every daemon it stopped runs again" in said
        assert "Start it by hand once the home's move ends" in said
        assert "run again" not in said, said


def test_a_helper_a_refused_move_left_never_starts_rlxd_under_the_next_move(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's B2, with the real helper: the first move is refused as rlxd will not stop, which
    leaves a helper waiting to start rlxd again should it end. The next move ends that helper
    before its own stop, so under a slow move (its backup 3 s) no rlxd and no helper runs at
    any step, and after it one rlxd runs, on ~/.rlx: the move's."""
    moving = with_rlxd
    pid = moving.start()
    stop = upgrade_daemons.Rlxd.stop

    def will_not(self: upgrade_daemons.Rlxd) -> None:
        raise upgrade_daemons.RlxdError("stop_failed", "rlxd stop failed")

    monkeypatch.setattr(upgrade_daemons.Rlxd, "stop", will_not)
    monkeypatch.setattr(upgrade_daemons, "STOP_TIMEOUT_SECONDS", 1.0)
    with pytest.raises(home_migration.MigrationRefused):
        moving.move()
    waiting = [claim for claim in upgrade_daemons.pending_restarts() if claim["kind"] == "rlxd"]
    assert [claim["pid"] for claim in waiting] == [pid]
    monkeypatch.setattr(upgrade_daemons.Rlxd, "stop", stop)
    seen: list[tuple[str, list[int], int]] = []
    for name, run in dict(home_migration._MOVE_STEPS).items():

        def slow(journal: home_migration.Journal, name: str = name, run: Any = run) -> None:
            rlxds = [pid for kind, pid in _live() if kind == "rlxd"]
            seen.append((name, rlxds, len(upgrade_daemons.pending_restarts())))
            if name == "backup":
                time.sleep(3)
            run(journal)

        monkeypatch.setitem(home_migration._MOVE_STEPS, name, slow)

    moved = moving.move()

    assert moved is not None and len(seen) == 8
    assert all(rlxds == [] and helpers == 0 for _, rlxds, helpers in seen), seen
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in moved.resumed
    after = moving.status()
    assert after is not None and _same(after["paths"]["home"], moving.new)
    assert [kind for kind, _ in _live()].count("rlxd") == 1
    assert upgrade_daemons.pending_restarts() == ()


def test_a_run_killed_before_rlxd_s_stop_has_the_next_one_stop_it_and_move(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's MINOR 1: killed after its record said rlxd stops, before the stop, the run leaves
    rlxd running. The next run reads rlxd live, whatever the record says: it stops it, moves
    the home, and starts it on ~/.rlx, one rlxd throughout."""
    moving = with_rlxd
    pid = moving.start()
    stop = upgrade_daemons.stop_daemon
    monkeypatch.setattr(upgrade_daemons, "stop_daemon", _killed)
    with pytest.raises(_Killed):
        moving.move()
    left = home_migration.pause_left()
    assert left is not None and left.rlxd_stopped
    running = moving.status()
    assert running is not None and running["pid"] == pid
    monkeypatch.setattr(upgrade_daemons, "stop_daemon", stop)

    moved = moving.move()

    assert moved is not None and paths.home_of() == (moving.new, paths.NEW)
    after = moving.status()
    assert after is not None and after["pid"] != pid
    assert _same(after["paths"]["home"], moving.new)
    assert [kind for kind, _ in _live()].count("rlxd") == 1
    assert f"rlxd runs again, on {paths.shown(moving.new)}" in moved.resumed
    assert home_migration.pause_left() is None


def test_an_rlxd_running_as_the_move_would_start_it_is_said_and_not_asked_twice(
    with_rlxd: Moving, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#75's MINOR 1: killed in the start's wait, once rlxd came up on ~/.rlx and before the
    record said so. The next run finds this host's rlxd running on the home, says so, and
    asks for no second one."""
    moving = with_rlxd
    moving.start()
    start = upgrade_daemons.start_again

    def started_then_killed(daemon: Any, rlxd: Any) -> str | None:
        start(daemon, rlxd)
        raise _Killed

    monkeypatch.setattr(upgrade_daemons, "start_again", started_then_killed)
    with pytest.raises(_Killed):
        moving.move()
    running = moving.status()
    assert running is not None and _same(running["paths"]["home"], moving.new)
    monkeypatch.setattr(upgrade_daemons, "start_again", start)
    asked: list[Any] = []
    monkeypatch.setattr(upgrade_daemons, "spawn_daemon", asked.append)

    moved = moving.move()

    assert moved is not None and moved.finished_earlier
    assert f"rlxd runs already, on {paths.shown(moving.new)} (pid {running['pid']})" in (
        moved.resumed
    )
    now = moving.status()
    assert asked == [] and now is not None and now["pid"] == running["pid"]
    assert home_migration.pause_left() is None


def _unmoved_with_rlxd_at(moving: Moving, pid: int) -> None:
    """Nothing moved or paused, and the same rlxd answering on the old home."""
    assert paths.home_of() == (moving.old, paths.OLD) and not moving.new.exists()
    assert paths.unfinished_home_move() is None
    assert home_migration.pause_left() is None
    now = moving.status()
    assert now is not None and now["pid"] == pid
    assert _same(now["paths"]["home"], moving.old)
