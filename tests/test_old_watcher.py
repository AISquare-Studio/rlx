"""NW3: a watcher that an older release left running gives its place to one of this release.

``rlx watch --detach`` outlives every update and goes on with the code it started with: one was
found two releases back, and told a manager of itself that had fixed this since. The first start of
the app or of the service puts a new one in its place now.

The first part runs on a real tmux, behind ``tests/live_tmux.py``: the old watcher is a stand-in
that holds the home's lock as a watcher does, the new one the real command with no look of its own.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.app import FleetApp
from aisquare.core import locking, login_session, selfcli
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxServer
from aisquare.core.version import __version__
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import lifecycle, quit_choices, service_host, updates, watch
from tests import live_tmux, toast_log
from tests import test_fleet_service as fleet_suite
from tests import test_quit_and_restart as quit_suite
from tests.ui_workers import settle_until

claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

ROOT = Path(__file__).resolve().parent.parent

OLD = """
import os, signal, sys, time
from aisquare.core import locking
from aisquare.services import watch
release, lets_go = sys.argv[1:3]
watch.watch_dir().mkdir(parents=True, exist_ok=True)
fd = locking.open_lock_file(watch.lock_path())
locking.acquire(fd, wait_s=0)
if release != "-":
    watch.release_path().write_text(f"{os.getpid()} {release}\\n", encoding="utf-8")
watch.pid_path().write_text(str(os.getpid()), encoding="utf-8")
asked = []
signal.signal(signal.SIGTERM, lambda *_: asked.append(1))
signal.signal(signal.SIGHUP, lambda *_: (time.sleep(0.5), os._exit(1)))  # its window is gone
while not asked or not os.path.exists(lets_go):
    time.sleep(0.05)
for path in (watch.pid_path(), watch.release_path()):
    path.unlink(missing_ok=True)
"""
"""A watcher of ``release``: asked to stop, it goes on with its look until ``lets_go`` is there."""

NEW = f"""
import os, sys
os.environ["DO_NOT_TRACK"] = "1"
sys.path.insert(0, {str(ROOT)!r})
from tests import live_tmux
os.environ[live_tmux.PARENT_ENV] = str(os.getppid())  # this pane's server
live_tmux.fence_this_process()
from datetime import UTC, datetime
from types import SimpleNamespace
from aisquare.services import watch
watch.Watcher = lambda: SimpleNamespace(
    settings=SimpleNamespace(interval_seconds=1.0),
    tick=lambda: watch.TickReport(datetime.now(tz=UTC), [], []),
)
from aisquare.cli.app import app
app(sys.argv[1:])
"""
"""The command rlx opens the new watcher's window with, fenced, and with nothing to look at."""


def _until(condition: Callable[[], object], what: str, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"{what}: not within {seconds:.0f} s"
        time.sleep(0.05)


def _runs(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Old:
    """The old watcher, in a window of rlx's own or in a terminal of the person's."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.lets_go = tmp_path / "the-look-is-over"
        self.lets_go.touch()
        self.opened: list[list[str]] = []
        self.theirs: subprocess.Popen[bytes] | None = None

        real = selfcli.argv_for

        def argv_for(args: Sequence[str], **how: Any) -> list[str]:
            if args[0] != "watch":
                return real(args, **how)
            self.opened.append(list(args))
            return [sys.executable, "-c", NEW, *args]

        monkeypatch.setattr(selfcli, "argv_for", argv_for)

    @property
    def server(self) -> TmuxServer:
        return fleet_service.server()

    def starts(self, release: str = "0.10.5", *, theirs: bool = False) -> int:
        command = [sys.executable, "-c", OLD, release, str(self.lets_go)]
        if theirs:
            self.theirs = subprocess.Popen(command)
        else:
            self.server.spawn_window(
                watch.DETACHED_SESSION, name="watch", cwd=ROOT, command=command
            )
        _until(lambda: (watch.running_pid() or -1) > 0, "the old watcher's start")
        pid = watch.running_pid()
        assert pid is not None
        return pid

    def windows(self) -> int:
        return len(self.server.windows_or_raise(watch.DETACHED_SESSION))


@pytest.fixture
def fence(no_real_fleet: Any) -> Iterator[live_tmux.Fence]:
    yield from live_tmux.fence_for(no_real_fleet.private).up()


@pytest.fixture
def old(fence: live_tmux.Fence, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Old]:
    monkeypatch.setattr(login_session, "remote_session", lambda: False)
    made = Old(tmp_path, monkeypatch)
    try:
        yield made
    finally:
        if made.theirs is not None:
            made.theirs.kill()
            made.theirs.wait()


live = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")


@live
@pytest.mark.parametrize("release", ["0.10.5", "-"], ids=["named", "before-it-was-recorded"])
def test_an_old_one_gives_its_place_to_a_new_one_on_the_same_server(release: str, old: Old) -> None:
    """Its window was the last one of rlx's tmux server, which ends with its last window: a new
    server started over SSH cannot reach the Mac's Keychain, nor can its agents."""
    pid = old.starts(release)
    server = quit_choices.server_pid(old.server)
    assert server is not None

    assert watch.renew() is None

    _until(lambda: watch.watch_status().release == __version__, "the new watcher")
    _until(lambda: not _runs(pid) and old.windows() == 1, "the old one's end")
    assert old.opened == [["watch", "--take-over", str(pid)]]
    assert quit_choices.server_pid(old.server) == server, "the server it stood on"
    new = watch.running_pid()
    assert watch.renew() is None and watch.running_pid() == new, "and there it stays"
    assert len(old.opened) == 1


@live
def test_one_that_is_at_a_look_ends_it_first_and_a_second_start_opens_no_other(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "TAKES_OVER_WITHIN", 1.0)
    old.lets_go.unlink()
    pid = old.starts()

    assert watch.renew() is None and watch.running_pid() == pid
    assert watch.renew() is None and len(old.opened) == 1, "the app's start and the service's"

    old.lets_go.touch()
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


@live
def test_another_homes_watcher_in_the_session_is_none_that_takes_over(old: Old) -> None:
    """Two homes share rlx's tmux server: neither watcher was ever replaced, and nobody was told."""
    old.server.spawn_window(watch.DETACHED_SESSION, name="watch", cwd=ROOT, command=["sleep", "60"])
    old.server.spawn_window(watch.DETACHED_SESSION, name="watch", cwd=ROOT, command=["true"])
    pid = old.starts()

    assert watch.renew() is None

    _until(lambda: watch.watch_status().release == __version__, "the new watcher")
    _until(lambda: not _runs(pid) and old.windows() == 3, "the old one's end")
    assert len(old.opened) == 1


@live
def test_one_that_another_start_replaced_meanwhile_is_no_persons(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app's start and the service's come together after an update: between its two questions
    the other had done it, and the app said that the old one runs in a terminal."""
    pid = old.starts(theirs=True)
    asked = fleet_service.server().windows_or_raise

    def replaced(server: TmuxServer, session: str) -> object:
        watch.pid_path().write_text(str(os.getpid()), encoding="utf-8")
        return asked(session)

    monkeypatch.setattr(type(fleet_service.server()), "windows_or_raise", replaced)

    assert watch.renew() is None and old.opened == [] and _runs(pid)


@live
def test_where_the_new_one_does_not_start_the_old_one_goes_on(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = old.starts()
    monkeypatch.setattr(selfcli, "argv_for", lambda args: [sys.executable, "-c", "raise OSError"])

    assert watch.renew() == (
        "The fleet watcher still runs rlx 0.10.5, as a new one did not start: restart it from the "
        "Doctor"
    )
    assert watch.running_pid() == pid and _runs(pid) and old.windows() == 1


@live
@pytest.mark.parametrize("beside", [False, True], ids=["no-server", "beside-a-detached-window"])
def test_a_persons_own_in_a_terminal_is_not_touched(beside: bool, old: Old) -> None:
    pid = old.starts(theirs=True)
    if beside:
        old.server.spawn_window(
            watch.DETACHED_SESSION, name="watch", cwd=ROOT, command=["sleep", "60"]
        )

    assert watch.renew() == (
        "The fleet watcher still runs rlx 0.10.5, in a terminal of your own: stop it there and "
        "start it again"
    )
    time.sleep(0.3)
    assert old.opened == [] and watch.running_pid() == pid and _runs(pid)


@live
def test_over_ssh_it_is_left_as_it_is(old: Old, monkeypatch: pytest.MonkeyPatch) -> None:
    pid = old.starts()
    monkeypatch.setattr(login_session, "remote_session", lambda: True)

    assert watch.renew() == (
        "The fleet watcher still runs rlx 0.10.5. Over SSH rlx leaves it as it is: open rlx at the "
        "Mac, which restarts it"
    )
    time.sleep(0.3)
    assert old.opened == [] and watch.running_pid() == pid and _runs(pid)


# --- and it comes back with the agents ------------------------------------------------------------


def _quit() -> None:
    quit_choices.stop_agents()
    _until(lambda: watch.running_pid() is None, "its end, with rlx's tmux server")


def _quit_and_start_again() -> object:
    _quit()
    return quit_choices.bring_back_waiting()


BOTH = pytest.mark.parametrize(
    "door",
    [quit_choices.restart_agents, _quit_and_start_again],
    ids=["restart-agents", "quit-and-the-next-start"],
)


@live
@pytest.mark.usefixtures("keychain_fake_for_children")
@pytest.mark.parametrize("agents", [0, 1])
@BOTH
def test_a_detached_one_comes_back_with_the_agents(
    door: Callable[[], object],
    agents: int,
    old: Old,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its window is on the server that the stop of every agent ends: no watch line and no pass of
    Tidy came any more, and nobody was told."""
    claude_on_path.write_text(quit_suite._BOXED_CLAUDE, encoding="utf-8")
    monkeypatch.setattr(fleet_service, "_started_since", lambda session_id, launched: True)
    if agents:
        pane = fleet_service.spawn(project, "coder", worktree=False).agent.pane_id
        _until(lambda: "fake claude:" in "".join(old.server.capture(pane).lines), "the coder")
    pid = old.starts()
    server = quit_choices.server_pid(old.server)

    door()

    assert old.opened[-1] == ["watch"] and old.opened.count(["watch"]) == 1
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")
    assert not _runs(pid) and old.windows() == 1
    assert quit_choices.server_pid(old.server) not in (None, server)
    running = watch.running_pid()
    quit_choices.bring_back_waiting()
    assert watch.running_pid() == running and old.opened.count(["watch"]) == 1, "once"
    assert watch.noted_to_run() is None, "one that ends later is not started again"


@live
@pytest.mark.parametrize("theirs", [True, False], ids=["in-a-terminal-of-theirs", "none-ran"])
def test_one_in_a_terminal_runs_on_and_where_none_ran_none_starts(theirs: bool, old: Old) -> None:
    pid = old.starts(theirs=True) if theirs else None

    quit_choices.restart_agents()
    quit_choices.stop_agents()

    assert quit_choices.bring_back_waiting() is None
    assert old.opened == [] and watch.running_pid() == pid
    if old.theirs is not None:
        quit_choices.stop_agents()
        old.theirs.kill()  # the person ends it while rlx is quit
        old.theirs.wait()
        assert quit_choices.bring_back_waiting() is None
        assert old.opened == [] and watch.running_pid() is None


@live
def test_one_that_was_stopped_on_purpose_after_the_quit_stays_so(old: Old) -> None:
    old.starts()
    _quit()
    watch.stop_detached()

    assert quit_choices.bring_back_waiting() is None
    assert old.opened == [] and watch.running_pid() is None


@live
def test_one_that_could_not_start_is_said_and_tried_at_the_next_start(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuses(*_: object, **__: object) -> None:
        raise TmuxError("no window")

    old.starts()
    with monkeypatch.context() as patched:
        patched.setattr(fleet_service, "open_window", refuses)
        said = quit_choices.restart_agents().lines()
    assert "left: the watcher: no window; rlx's next start tries it again" in said

    assert quit_choices.bring_back_waiting() is None
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


@live
def test_one_that_ends_as_it_starts_is_said_and_leaves_no_window(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody was told, and each later start took five seconds and left one more dead window."""
    fails = [sys.executable, "-c", "raise OSError('no room')"]
    line = "left: the watcher: it ended as it started: OSError: no room; rlx's next start tries it"
    old.starts()
    with monkeypatch.context() as patched:
        patched.setattr(selfcli, "argv_for", lambda args: fails)
        assert f"{line} again" in quit_choices.restart_agents().lines()
        for _ in range(2):
            again = quit_choices.bring_back_waiting()
            assert again is not None and again.lines() == [f"{line} again"]
            assert not old.server.answers() or old.windows() == 0
        told = CliRunner().invoke(app, ["watch", "--detach"])
        assert told.exit_code == 1 and "no watcher runs: it ended as it started" in told.output

    assert quit_choices.bring_back_waiting() is None
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


@live
def test_one_that_is_slow_to_start_is_said_and_keeps_its_window(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a busy machine it is up a moment later: closed, it was gone until rlx's next start."""
    slow = [sys.executable, "-c", "import time; time.sleep(60)"]
    old.starts()
    monkeypatch.setattr(selfcli, "argv_for", lambda args: slow)

    said = quit_choices.restart_agents().lines()

    assert "left: the watcher: it is not up yet, after 5 s; rlx's next start tries it again" in said
    assert old.windows() == 1 and watch.noted_to_run() is not None


@live
def test_one_that_is_still_ending_is_said_and_started_at_the_next_start(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its place was taken for filled, and nothing ran once it had ended."""
    pid = old.starts()
    with monkeypatch.context() as patched:
        patched.setattr(watch, "TAKES_OVER_WITHIN", 0.0)
        said = quit_choices.restart_agents().lines()
    line = "left: the watcher: the one before it has not ended yet; rlx's next start tries it again"
    assert line in said and old.opened == []

    _until(lambda: not _runs(pid), "the old one's end")
    quit_choices.bring_back_waiting()
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


@live
@pytest.mark.parametrize("meanwhile", ["a stop on purpose", "another start"])
def test_what_happens_as_it_is_about_to_start_counts(
    meanwhile: str, old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    old.starts()
    _quit()
    noted = watch.noted_to_run()
    assert noted is not None
    if meanwhile == "a stop on purpose":
        watch.stop_detached()
    else:
        detach = watch.detach
        monkeypatch.setattr(watch, "detach", lambda: (detach(), detach())[1])

    watch.start_again(noted)

    assert watch.noted_to_run() is None
    assert len(old.opened) == (meanwhile == "another start")
    assert (watch.running_pid() is None) == (meanwhile == "a stop on purpose")


@live
def test_a_lock_that_cannot_be_read_stops_no_restart(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> None:
        raise PermissionError("watch.lock")

    monkeypatch.setattr(watch, "running_pid", refused)

    quit_choices.restart_agents()
    quit_choices.stop_agents()

    assert watch.noted_to_run() is None and old.opened == []


@live
def test_a_restart_that_was_cut_off_leaves_it_to_the_next_start(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    old.starts()
    with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
        patched.setattr(quit_choices, "bring_back", cut)
        quit_choices.restart_agents()

    quit_choices.bring_back_waiting()
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


@live
def test_over_ssh_it_waits_for_a_start_at_the_mac(
    old: Old, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that an SSH login starts cannot reach the Keychain, nor can its agents."""
    old.starts()
    _quit()
    with monkeypatch.context() as patched:
        patched.setattr(login_session, "remote_session", lambda: True)
        assert quit_choices.bring_back_waiting() is None
        assert old.opened == [] and watch.running_pid() is None

    quit_choices.bring_back_waiting()
    _until(lambda: watch.watch_status().release == __version__, "the new watcher")


# --- which one is old, and what is said -----------------------------------------------------------


@pytest.fixture
def runs() -> Iterator[Callable[[str | None], None]]:
    """A watcher of a given release on this home, by what it leaves there: pid 4242."""
    watch.watch_dir().mkdir(parents=True, exist_ok=True)
    fd = locking.open_lock_file(watch.lock_path())
    locking.acquire(fd, wait_s=0)

    def of(release: str | None) -> None:
        watch.release_path().unlink(missing_ok=True)
        if release is not None:
            watch.release_path().write_text(f"4242 {release}\n", encoding="utf-8")
        watch.pid_path().write_text("4242", encoding="utf-8")

    try:
        yield of
    finally:
        os.close(fd)


def test_only_an_older_one_is_replaced(
    runs: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a way back, the newer one is the person's to restart, as the update says."""
    monkeypatch.setattr(watch, "__version__", "0.10.8")
    asked: list[str] = []
    monkeypatch.setattr(fleet_service, "server", lambda *_: _NoTmux(asked))
    for same_or_newer in ("0.10.8", "0.10.9", "0.11.0.dev0"):
        runs(same_or_newer)
        assert watch.renew() is None and asked == [], same_or_newer
    for release in ("0.10.7", "0.10.8.dev0", None):
        runs(release)
        assert watch.renew() is None and asked.pop() == "tmux", "no word where tmux does not answer"


class _NoTmux:
    def __init__(self, asked: list[str]) -> None:
        asked.append("tmux")

    def windows_or_raise(self, session: str) -> list[object]:
        raise RuntimeError("tmux does not answer")


def test_none_runs_or_one_that_has_not_said_who_it_is() -> None:
    assert not watch.Status(None, None).older_than("0.10.8")
    assert not watch.Status(-1, None).older_than("0.10.8")


def test_one_that_finds_another_in_its_place_ends(
    runs: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two that were opened at one moment: the first takes over, and no signal goes to it."""
    runs(__version__)
    sent: list[int] = []
    monkeypatch.setattr(os, "kill", lambda pid, _signal: sent.append(pid))

    with pytest.raises(watch.AlreadyWatching):
        watch.run(on_tick=lambda _: None, after=4141)
    assert sent == []


def test_one_that_waits_has_asked_the_old_one_once(
    runs: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs("0.10.5")
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, number: sent.append((pid, number)))
    monkeypatch.setattr(watch, "OLD_ENDS_WITHIN", 0.5)

    with pytest.raises(watch.AlreadyWatching):
        watch.run(on_tick=lambda _: None, after=4242)
    assert sent == [(4242, signal.SIGTERM)]


def test_the_app_says_it_once_for_each_watcher_and_release(
    runs: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The service has nobody to tell, and must not take the word from the app."""
    runs("0.10.5")
    monkeypatch.setattr(watch, "_renew", lambda: "it is yours to restart")
    assert watch.renew() is not None

    assert watch.renew_at_the_apps_start() == "it is yours to restart"
    assert watch.renew_at_the_apps_start() is None
    monkeypatch.setattr(watch, "__version__", "99.0.0")
    assert watch.renew_at_the_apps_start() is not None, "the next update"
    with store_session() as store:
        assert store.get_meta(watch.LEFT_SAID) == "4242 99.0.0"


@pytest.mark.parametrize("said", ["The fleet watcher is yours to restart", None])
def test_the_apps_start_asks_it_off_the_ui_thread_and_shows_the_line(said: str | None) -> None:
    on: list[threading.Thread] = []

    def renew() -> str | None:
        on.append(threading.current_thread())
        return said

    app = FleetApp(renew_the_watcher=renew)
    toasts = toast_log.record(app)

    async def run() -> None:
        async with app.run_test() as pilot:
            await settle_until(app, lambda: bool(on) and (said is None or said in toasts))
            await pilot.pause()

    asyncio.run(run())
    assert len(on) == 1 and on[0] is not threading.main_thread()
    assert [each for each in toasts if "watcher" in each] == ([said] if said else [])


@pytest.mark.skipif(sys.platform == "win32", reason=service_host.NOT_HERE)
def test_the_service_asks_it_as_it_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, stop = threading.Event(), threading.Event()
    monkeypatch.setattr(watch, "renew", lambda: asked.set())
    monkeypatch.setattr(service_host, "default_parts", lambda: [])
    stop.set()

    service_host.run_service(stop=stop, signals=False)

    assert asked.wait(10)


def test_the_updates_words_leave_an_older_one_to_the_start(
    runs: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reopened app restarts it, so its toast sends nobody to the Doctor; a newer one, after
    a way back, it still names."""
    monkeypatch.setattr(updates, "__version__", "0.10.8")
    for release, named in (("0.10.7", None), ("0.10.9", "rlx 0.10.9")):
        runs(release)
        assert updates._watcher_left(updates.Press(previous="0.10.6", agents=())) == named


BY_A_START = (
    "; the next start of rlx or its service restarts it, or do it now: `rlx watch --restart`"
)
BY_HAND = "; restart it on rlx 0.10.8: `rlx watch --restart`"


@pytest.mark.parametrize(
    ("runs_on", "in_rlxs_window", "service", "ssh", "then"),
    [
        ("0.10.7", True, None, False, BY_A_START),
        ("0.10.7", True, "0.10.8", False, None),
        ("0.10.7", True, "0.10.8", None, None),
        ("0.10.7", True, "0.10.7", False, BY_A_START),
        ("0.10.7", True, "0.10.8", True, BY_A_START),
        ("0.10.7", False, "0.10.8", False, BY_HAND),
        ("0.10.9", True, "0.10.8", False, BY_HAND),
    ],
    ids=[
        "no-service",
        "the-service-takes-it-over",
        "the-same-on-linux",
        "a-service-not-yet-on-the-new-release",
        "over-ssh",
        "in-a-terminal-of-theirs",
        "a-newer-one",
    ],
)
def test_the_upgrades_last_line_is_said_where_nothing_takes_the_watcher_over(
    runs_on: str,
    in_rlxs_window: bool,
    service: str | None,
    ssh: bool | None,
    then: str | None,
    runs: Callable[[str | None], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It sent the person to restart what the service had replaced in the same second."""
    found = None if service is None else SimpleNamespace(version=service)
    monkeypatch.setattr(service_host, "running_service", lambda: found)
    monkeypatch.setattr(login_session, "remote_session", lambda: ssh)
    monkeypatch.setattr(watch, "_window_of", lambda pid: "%1" if in_rlxs_window else None)
    runs(runs_on)

    line = None if then is None else f"the fleet watcher (pid 4242) still runs rlx {runs_on}{then}"
    assert lifecycle._watcher_left(watch, "0.10.8") == line


@live
def test_a_start_replaces_the_one_in_rlxs_window_and_not_one_in_a_terminal(old: Old) -> None:
    old.starts()
    assert watch.a_start_replaces(watch.watch_status(), __version__)
    assert not watch.a_start_replaces(watch.watch_status(), "0.10.5"), "its own release"


@live
def test_nor_does_it_one_in_a_terminal_of_the_persons(old: Old) -> None:
    old.starts(theirs=True)
    assert not watch.a_start_replaces(watch.watch_status(), __version__)
