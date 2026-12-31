"""The fence of the live tests (``tests/live_tmux.py``): what it refuses, and that nothing a test
starts outlives it. Where a hole would show, the real tmux is a stand-in that writes down what
it is asked, so no test here can reach a server by failing."""

from __future__ import annotations

import contextlib
import inspect
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aisquare.core import procs
from aisquare.core import tmux as tmux_core
from aisquare.core.tmux import TmuxServer
from aisquare.services import fleet as fleet_service
from tests import live_tmux, live_tmux_servers

if sys.platform == "win32":
    pytest.skip("rlx runs no tmux on Windows", allow_module_level=True)


def _until(condition: Callable[[], object], what: str, seconds: float = 30.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"{what}: not within {seconds:.0f} s"
        time.sleep(0.02)


STANDIN = """#!/bin/sh
# Stands for the real tmux: writes down what it was asked, and the socket tmux would use, by
# tmux's own rule (a TMUX_TMPDIR that is not there is /tmp), and does nothing else.
if [ "$*" = -V ]; then
    socket=none # the program's version: no server is asked
elif [ "$1" = -S ]; then
    socket=$2
else
    base=${TMUX_TMPDIR:-/tmp}
    [ -d "$base" ] || base=/tmp
    [ "$1" = -L ] && name=$2 || name=default
    socket=$base/tmux-$(id -u)/$name
fi
printf 'socket=%s TMUX_TMPDIR=%s argv=%s\\n' "$socket" "${TMUX_TMPDIR-unset}" "$*" >>'ASKED'
"""


@pytest.fixture
def asked(tmp_path: Path) -> Path:
    """What the stand-in for the real tmux was asked, a line each."""
    return tmp_path / "asked"


def _sockets(asked: Path) -> list[str]:
    """The socket of each call that reached the stand-in, but the one for tmux's version."""
    lines = asked.read_text(encoding="utf-8").splitlines() if asked.exists() else []
    sockets = [line.split()[0].removeprefix("socket=") for line in lines]
    return [socket for socket in sockets if socket != "none"]


@contextlib.contextmanager
def _gone(folder: Path) -> Iterator[None]:
    """``folder`` out of the way, as a test's is once the suite has removed it; put back after."""
    away = folder.with_name(f"{folder.name}-away")
    folder.rename(away)
    try:
        yield
    finally:
        away.rename(folder)


@pytest.fixture
def fence(no_real_fleet: Any, tmp_path: Path, asked: Path) -> live_tmux.Fence:
    standin = tmp_path / "real" / "tmux"
    standin.parent.mkdir()
    standin.write_text(STANDIN.replace("ASKED", str(asked)), encoding="utf-8")
    standin.chmod(0o755)
    made = no_real_fleet.private.resolve() / "own"
    made.mkdir()
    return live_tmux.Fence(made, str(standin))


@pytest.fixture
def up(fence: live_tmux.Fence) -> Iterator[live_tmux.Fence]:
    yield from fence.up()


Raise = Callable[[live_tmux.Fence], "Generator[live_tmux.Fence]"]


def _raised_by_hand() -> Iterator[Raise]:
    # Last raised, first lowered, and each of them though another fails: a fence puts back
    # what it found, so in any other order one that is lowered puts another one back.
    with contextlib.ExitStack() as raised:

        def up(fence: live_tmux.Fence) -> Generator[live_tmux.Fence]:
            running = cast("Generator[live_tmux.Fence]", fence.up())
            # Its own end, which says a refused call or a thread that still runs, where
            # ``close`` says neither. Nothing, where the test ended it.
            raised.callback(next, running, None)
            next(running)
            return running

        yield up


@pytest.fixture
def by_hand(no_real_fleet: Any) -> Iterator[Raise]:
    """A fence a test raises, and ends itself: lowered however the test ends, and before its
    folder goes. Left up by one failed assertion, it sent every later test of the worker to
    that folder (46 red tests after one, in CI)."""
    yield from _raised_by_hand()


def _gate(fence: live_tmux.Fence, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(live_tmux.GATE), *args],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **fence.environment()},
    )


def test_the_gate_runs_tmux_for_the_tests_own_socket_alone(
    fence: live_tmux.Fence, asked: Path
) -> None:
    assert _gate(fence, "-S", str(fence.socket), "list-sessions").returncode == 0
    assert _sockets(asked) == [str(fence.socket)], "the premise"

    for args in (
        ("-L", "asq", "list-sessions"),
        ("-L", str(fence.socket), "kill-server"),
        ("-S", "/private/tmp/tmux-501/asq", "kill-server"),
        ("-S", f"{fence.folder}/../tmux/asq", "kill-server"),
        ("list-sessions",),
        (),
    ):
        refused = _gate(fence, *args)
        assert refused.returncode == live_tmux.BREACHED and "refused" in refused.stderr, args
    assert len(_sockets(asked)) == 1, "the real tmux ran for none of them"


def test_the_gate_refuses_once_the_folder_is_gone(fence: live_tmux.Fence, asked: Path) -> None:
    """Where tmux itself, asked by name, falls back to the person's own server."""
    with _gone(fence.folder):
        refused = _gate(fence, "-S", str(fence.socket), "list-sessions")

    assert refused.returncode == live_tmux.BREACHED and not asked.exists()


def test_the_fleet_names_its_server_by_path(up: live_tmux.Fence, asked: Path) -> None:
    fleet_service.server().run("list-sessions")
    fleet_service.server_for("other").run("list-sessions")

    assert _sockets(asked) == [f"{up.folder}/asq", f"{up.folder}/other"]
    assert " -L " not in asked.read_text(encoding="utf-8")


def test_a_server_elsewhere_fails_the_test_that_asks(
    fence: live_tmux.Fence, by_hand: Raise, asked: Path
) -> None:
    """``except Exception`` does not swallow it, and the fixture says it again at the end."""
    running = by_hand(fence)

    with pytest.raises(live_tmux.Breach):
        try:
            TmuxServer("asq").at(Path("/private/tmp/tmux-501/asq")).run("kill-server")
        except Exception:
            pytest.fail("swallowed")
    with pytest.raises(AssertionError, match="tmux-501"):
        next(running, None)
    assert not asked.exists()


def test_nothing_starts_where_the_fleet_would_use_another_socket(
    fence: live_tmux.Fence, monkeypatch: pytest.MonkeyPatch, asked: Path
) -> None:
    monkeypatch.setattr(
        fleet_service, "server", lambda config=None: TmuxServer("asq").at(Path("/elsewhere/asq"))
    )
    with pytest.raises(AssertionError, match="nothing was started: the fleet would run"):
        next(fence.up())

    child = fence.start("print('went on')", env=os.environ)
    out, _err = child.communicate(timeout=60)
    assert child.returncode == 0 and out.strip() == "went on", "the child's own fleet is fenced"
    fence.down()
    assert not asked.exists()


def test_a_process_asks_for_the_tests_own_server_or_ends(up: live_tmux.Fence, asked: Path) -> None:
    ask = "from pathlib import Path\nfrom aisquare.services import fleet\n"
    inside = up.start(ask + "fleet.server().run('list-sessions')\nprint('done')", env=os.environ)
    out, err = inside.communicate(timeout=60)
    assert inside.returncode == 0 and out.strip() == "done", err
    assert _sockets(asked) == [str(up.socket)]

    outside = up.start(
        ask + "fleet.server().at(Path('/elsewhere/asq')).run('kill-server')\nprint('went on')",
        env=os.environ,
    )
    out, err = outside.communicate(timeout=60)
    assert outside.returncode == live_tmux.BREACHED and out == "" and "/elsewhere/asq" in err
    assert len(_sockets(asked)) == 1


HELD = """
from aisquare.services import fleet
print("held", flush=True)
live_tmux.line()
print("went on", flush=True)
print("got", fleet.server().run("list-sessions"), flush=True)
"""


def _held(fence: live_tmux.Fence) -> subprocess.Popen[str]:
    child = fence.start(HELD, env=os.environ)
    assert child.stdout is not None and child.stdout.readline().strip() == "held"
    return child


def test_a_process_released_after_the_folder_is_gone_reaches_nothing(
    up: live_tmux.Fence, asked: Path
) -> None:
    """The escape of 2026-12-18 (board 13437): tmux fell back to the owner's live server. Here it
    only asks, and is ended before any tmux is run."""
    child = _held(up)
    with _gone(up.folder.parent):  # the whole of TMUX_TMPDIR, as the suite removes it
        out, err = child.communicate("go on\n", timeout=60)

    assert child.returncode == live_tmux.BREACHED and out.split() == ["went", "on"], (out, err)
    assert not asked.exists(), "no tmux was run, the stand-in's included"


CLOSES = """
from pathlib import Path
from aisquare.services import fleet, quit_choices
def record(targets, sockets, *args, **kwargs):
    for at in sockets:
        print("would close on", fleet._server_at(at).argv("x")[1:3], flush=True)
fleet._kill_fleet_sessions = record
print("held", flush=True)
live_tmux.line()
quit_choices.stop_agents()
"""
"""A whole *Quit rlx and stop agents*, the closing of sessions only written down."""


@pytest.mark.parametrize("folder", ["there", "gone"])
def test_a_stop_would_close_sessions_on_the_tests_own_server_alone(
    up: live_tmux.Fence, asked: Path, folder: str
) -> None:
    """What would have taken every real agent: the sweep of each ``asq-`` session it finds."""
    child = up.start(CLOSES, env=os.environ)
    assert child.stdout is not None and child.stdout.readline().strip() == "held"

    with _gone(up.folder.parent) if folder == "gone" else contextlib.nullcontext():
        out, err = child.communicate("go on\n", timeout=60)

    if folder == "gone":
        assert child.returncode == live_tmux.BREACHED and out == "" and not asked.exists(), err
    else:
        assert child.returncode == 0, err
        assert set(out.splitlines()) == {f"would close on ['-S', '{up.socket}']"}
        assert set(_sockets(asked)) == {str(up.socket)}


def test_a_held_process_ends_when_the_test_lets_go(up: live_tmux.Fence, asked: Path) -> None:
    """Its stdin closed, it read an empty line and went on with its stop."""
    child = _held(up)
    assert child.stdin is not None
    child.stdin.close()

    assert child.wait(timeout=30) == live_tmux.GONE
    assert child.stdout is not None and child.stdout.read() == "" and not asked.exists()


def test_a_process_ends_with_the_test_process_however_that_ends(
    fence: live_tmux.Fence, tmp_path: Path
) -> None:
    """A run killed for good (SIGKILL) runs no finalizer: the test's process here is a child."""
    pid = tmp_path / "pid"
    test = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "from tests import live_tmux\n"
            f"fence = live_tmux.Fence(Path({str(fence.folder)!r}), {fence.real!r})\n"
            "child = fence.start('import time\\ntime.sleep(120)', env=os.environ)\n"
            f"Path({str(pid)!r}).write_text(str(child.pid))\n"
            "time.sleep(120)\n",
        ],
        cwd=live_tmux.BIN.parent.parent,
    )
    _until(lambda: pid.exists() and pid.read_text(), "the process it starts")
    started = int(pid.read_text())
    assert procs.alive(started)
    time.sleep(1.0)  # past its first line: it watches its parent

    test.send_signal(signal.SIGKILL)
    test.wait(timeout=30)

    _until(lambda: not procs.alive(started), "its process ending by itself")


@pytest.mark.parametrize("how", [None, AssertionError("failed"), KeyboardInterrupt()])
def test_every_process_ends_with_its_test_however_it_ends(
    fence: live_tmux.Fence, by_hand: Raise, how: BaseException | None
) -> None:
    """Passed, failed, or a Ctrl-C: one held, one at work, and one that had ended."""
    running = by_hand(fence)
    held = _held(fence)
    working = fence.start("import time\ntime.sleep(120)", env=os.environ)
    ended = fence.start("pass", env=os.environ)
    ended.wait(timeout=60)
    assert held.poll() is None and working.poll() is None

    if how is None:
        next(running, None)
    else:
        with pytest.raises(type(how)):
            running.throw(how)

    assert held.returncode in (live_tmux.GONE, -signal.SIGKILL)
    assert working.returncode == -signal.SIGKILL and ended.returncode == 0
    assert vars(TmuxServer)["_argv_on"] is not live_tmux._fenced_argv, "taken down again"


def _standing() -> tuple[object, ...]:
    """What a fence changes in this process, as it is now."""
    names = (live_tmux.FOLDER_ENV, live_tmux.REAL_ENV, "PATH")
    return vars(TmuxServer)["_argv_on"], tmux_core._tmux, *map(os.environ.get, names)


def test_a_fence_raised_by_hand_is_lowered_when_its_test_fails_before_it_ends_it(
    fence: live_tmux.Fence,
) -> None:
    before = _standing()
    fixture = _raised_by_hand()
    try:
        next(fixture)(fence)
        held = _held(fence)
        assert vars(TmuxServer)["_argv_on"] is live_tmux._fenced_argv, "the premise: it is up"
    finally:  # the test is over, and never came to its own next(running, None)
        next(fixture, None)

    assert held.returncode in (live_tmux.GONE, -signal.SIGKILL)
    assert _standing() == before


@pytest.mark.parametrize("failing", [None, 0, 1], ids=["none", "the first", "the second"])
def test_two_fences_raised_by_hand_are_both_lowered_though_the_end_of_one_fails(
    fence: live_tmux.Fence, monkeypatch: pytest.MonkeyPatch, failing: int | None
) -> None:
    other = live_tmux.Fence(fence.folder.with_name("other"), fence.real)
    other.folder.mkdir()
    both = (fence, other)
    if failing is not None:
        down = both[failing].down

        def fails() -> None:
            down()
            raise AssertionError("one did not end")

        monkeypatch.setattr(both[failing], "down", fails)
    before = _standing()
    fixture = _raised_by_hand()
    said, raised = None, []
    try:
        up = next(fixture)
        for each in both:
            raised.append(up(each))
        assert os.environ[live_tmux.FOLDER_ENV] == str(other.folder), "the premise: both are up"
    finally:
        try:
            next(fixture, None)
        except AssertionError as failed:
            said = str(failed)

    # Ended, each of them: one left waiting puts a fence back whenever Python frees it.
    assert [inspect.getgeneratorstate(each) for each in raised] == [inspect.GEN_CLOSED] * 2
    assert _standing() == before
    assert said == (None if failing is None else "one did not end")


def test_a_refused_call_is_said_though_the_test_never_ended_its_fence(
    fence: live_tmux.Fence,
) -> None:
    fixture = _raised_by_hand()
    try:
        next(fixture)(fence)
        subprocess.run(["tmux", "-L", "asq", "list-sessions"], check=False)
    finally:
        with pytest.raises(AssertionError, match="-L asq list-sessions"):
            next(fixture, None)


def test_a_call_the_gate_refused_fails_the_test(
    fence: live_tmux.Fence, by_hand: Raise, asked: Path
) -> None:
    """A pane's own program looks tmux up for itself, and nobody reads what it was told."""
    running = by_hand(fence)
    assert subprocess.run(["tmux", "-L", "asq", "list-sessions"], check=False).returncode == 97

    with pytest.raises(AssertionError, match="-L asq list-sessions"):
        next(running, None)
    assert not asked.exists()


def test_the_fence_stays_up_while_a_thread_of_the_test_runs(
    fence: live_tmux.Fence, by_hand: Raise, monkeypatch: pytest.MonkeyPatch, asked: Path
) -> None:
    """The app's own restart runs in a thread. One held ends where it is; one that cannot be
    ended is kept inside the fence, and the test fails."""
    running = by_hand(fence)
    went_on: list[str] = []

    def held() -> None:
        try:
            fence.wait_for(threading.Event(), 60)
            went_on.append("held")
        except live_tmux.Breach:
            pass

    first = threading.Thread(target=held)
    first.start()
    let_go = threading.Event()
    second = threading.Thread(target=let_go.wait, args=(60,))
    second.start()
    monkeypatch.setattr(live_tmux, "THREADS_END_WITHIN", 0.5)
    argv_on = TmuxServer._argv_on
    try:
        with pytest.raises(AssertionError, match="the fence was left up"):
            next(running, None)
        assert not first.is_alive() and went_on == []
        assert TmuxServer._argv_on is argv_on, "still fenced"
        assert fleet_service.server().argv("x")[1:3] == ["-S", str(fence.socket)]
    finally:
        let_go.set()
        second.join()
        fence.lower()


KILLED = """
import os, sys, time
from pathlib import Path
from aisquare.services import fleet
from tests import live_tmux
fence = live_tmux.Fence(Path(sys.argv[1]), sys.argv[2])
running = fence.up()
next(running)
srv = fleet.server()
srv.run("new-session", "-d", "-s", "one", "--", "sleep", "300")
pids = [srv.run("display-message", "-p", "#{pid}"), srv.run("display-message", "-p", "#{pane_pid}")]
child = fence.start("import time\\nprint('up', flush=True)\\ntime.sleep(300)", env=os.environ)
assert child.stdout.readline() == "up\\n"  # past its fence, which ends it where the folder is gone
if sys.argv[4] == "gone":
    fence.folder.rename(fence.folder.with_name("away"))
time.sleep(1)
Path(sys.argv[3]).write_text(" ".join(pid.strip() for pid in [*pids, str(child.pid)]))
time.sleep(300)
"""


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
@pytest.mark.parametrize("folder", ["there", "gone"])
@pytest.mark.parametrize("sign", ["SIGTERM", "SIGKILL"])
def test_a_test_process_killed_for_good_leaves_no_server_and_no_process(
    no_real_fleet: Any, tmp_path: Path, sign: str, folder: str
) -> None:
    """A timeout, or a gate that ends the whole group: no finalizer runs."""
    fence = live_tmux.fence_for(no_real_fleet.private)
    said = tmp_path / "pids"
    test = subprocess.Popen(
        [sys.executable, "-c", KILLED, str(fence.folder), fence.real, str(said), folder],
        cwd=live_tmux.BIN.parent.parent,
        start_new_session=True,
    )
    _until(lambda: said.exists() and len(said.read_text().split()) == 3, "what it starts", 60)
    pids = [int(pid) for pid in said.read_text().split()]
    assert all(procs.alive(pid) for pid in pids), "the premise"

    os.killpg(test.pid, getattr(signal, sign))
    test.wait(timeout=30)

    _until(lambda: not any(procs.alive(pid) for pid in pids), "the server, its pane, its process")


def test_a_command_line_that_is_no_utf8_hides_no_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ps`` lists every process of the machine, and an argument may be any bytes: one such
    process anywhere, and no server was found and none was ended."""
    listed = (
        b"  261 /usr/bin/python3 -c pass caf\xe9\xff\n"
        b" 4242 tmux -S /private/own/asq -f /dev/null new-session -d\n"
        b" 4250 tmux -S /elsewhere/asq -f /dev/null new-session -d\n"
    )
    prints = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({listed!r})"]
    ps = SimpleNamespace(run=lambda _argv, **how: subprocess.run(prints, **how))
    monkeypatch.setattr(live_tmux_servers, "subprocess", ps)

    assert list(live_tmux_servers.servers("/private/own")) == [4242]


def _argv(pid: int) -> tuple[str, ...]:
    """What ``pid`` runs now; nothing where that cannot be told."""
    found = procs.invocation(pid)
    return found.argv if found is not None else ()


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux is not installed")
@pytest.mark.parametrize("folder", ["there", "gone"])
def test_the_tests_servers_end_with_it_even_when_their_folder_is_gone(
    no_real_fleet: Any, by_hand: Raise, folder: str
) -> None:
    """On a real tmux: found by its command line, and ended by its pid."""
    fence = live_tmux.fence_for(no_real_fleet.private)
    running = by_hand(fence)
    srv = fleet_service.server()
    srv.run("new-session", "-d", "-s", "one", "--", "sleep", "300")
    pid = int(srv.run("display-message", "-p", "#{pid}"))
    pane = int(srv.run("display-message", "-p", "-t", "one", "#{pane_pid}"))
    # tmux answers once it has forked for the pane. Until that process runs its program it has
    # the server's command line, and is found beside it (red once in CI, on Linux).
    _until(lambda: _argv(pane) == ("sleep", "300"), "the pane's program")
    assert list(fence.servers()) == [pid], "the premise: it alone is this test's"
    with _gone(fence.folder) if folder == "gone" else contextlib.nullcontext():
        next(running, None)
        assert fence.servers() == {}
    _until(lambda: not procs.alive(pid) and not procs.alive(pane), "the server and its pane")
