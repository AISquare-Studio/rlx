"""A fence for the tests that stop and start agents on a real tmux, in real processes
(``tests/test_quit_and_restart_live.py``), so that nothing they start can reach a server but
the test's own: *Quit rlx and stop agents* takes down every ``asq-`` session of the server it
finds.

On 2026-12-18 a process such a test had started outlived it. Its ``TMUX_TMPDIR`` folder was
gone by then, tmux fell back to ``/tmp``, and ``tmux -L asq`` was the owner's live server
(board 13437): three stand-in agents landed on it, and a stop would have taken every real one.

- **One address.** Every fleet tmux call names the test's socket by path (``tmux -S``), never
  by name: :meth:`Fence.up` in the test's process, :func:`fence_this_process` in each one it
  starts. A path in a folder that is gone is an error to tmux, never another server.
- **One tmux.** ``tests/fenced_tmux/tmux`` is first on PATH, in the repository so that it
  outlives the test's folder: it refuses any other socket, for the panes' own processes too.
- **Asked before anything starts** (:func:`check`): a fleet that would use another socket fails
  the test, or ends the process.
- **Nothing goes on after the test** (:meth:`Fence.down`): each process it started is killed by
  its pid, checked by its start time, and waited for, and only then are its pipes closed and the
  folder let go. One held on its stdin ends at its end (:func:`line`) rather than going on, as a
  killed test closes it with no finalizer run, and each ends once its parent is gone. Then the
  servers, by pid, each read to be on this test's socket, even where the test's process is
  killed (``tests/live_tmux_servers.py``). The test's own threads are waited for, and while one
  runs the fence stays up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

from aisquare.core import procs
from aisquare.core import tmux as tmux_core
from aisquare.core.tmux import Completed, TmuxServer
from tests import live_tmux_servers, private_fleets

BIN = Path(__file__).resolve().parent / "fenced_tmux"
GATE = BIN / "tmux"
FOLDER_ENV = "RLX_TEST_TMUX_FOLDER"
REAL_ENV = "RLX_TEST_TMUX_REAL"
REFUSED_ENV = "RLX_TEST_TMUX_REFUSED"
PARENT_ENV = "RLX_TEST_PARENT"

BREACHED = 97
"""How a process ends that would have used another server; and what the gate answers."""
GONE = 98
"""How one ends whose test is over: its stdin closed while it was held, or its parent gone."""


THREADS_END_WITHIN = 30.0
"""How long the end of a test waits for its own threads."""


class Breach(BaseException):
    """A tmux call for another server than the test's. No ``except Exception`` swallows it."""


def _fenced_argv(server: TmuxServer, socket: str, conf: str, *args: str) -> list[str]:
    """``TmuxServer._argv_on``, which addresses a server by name, addressing it by path."""
    return [server.binary(), "-S", str(Path(os.environ[FOLDER_ENV]) / socket), "-f", conf, *args]


def own(argv: Any) -> bool:
    """Whether ``argv`` runs the gate for a socket in the test's folder, the folder there."""
    folder = Path(os.environ[FOLDER_ENV])
    words = [str(word) for word in argv]
    if words == [str(GATE), "-V"]:
        return True
    return (
        words[:2] == [str(GATE), "-S"]
        and len(words) > 2
        and Path(words[2]).parent == folder
        and folder.is_dir()
    )


def check() -> str | None:
    """Why the fleet would not use the test's own server, else ``None``: asked of the very
    command line it would run, before anything is started."""
    from aisquare.services import fleet

    folder = Path(os.environ[FOLDER_ENV])
    if shutil.which("tmux") != str(GATE):
        return f"tmux on PATH is {shutil.which('tmux')}, not the gate"
    owners = {
        Path(base).resolve() / f"tmux-{private_fleets.uid()}" for base in ("/tmp", "/private/tmp")
    }
    if folder.resolve() in owners:
        return f"{folder} is the person's own"
    argv = fleet.server().argv("list-sessions")
    if argv[:3] != [str(GATE), "-S", str(folder / "asq")]:
        return f"the fleet would run {argv[:3]}"
    return None if own(argv) else f"{folder} is not there"


# --- in a process a test starts ------------------------------------------------------------------


def fence_this_process() -> None:
    """Fence a process a test started, first thing it does; end it if that cannot be."""
    TmuxServer._argv_on = _fenced_argv  # type: ignore[method-assign, assignment]
    run = tmux_core._tmux

    def fenced(argv: Any, stdin: bytes | None, *, timeout: float | None = None) -> Completed:
        if not own(argv):
            _end(BREACHED, f"fenced: {argv}")
        return run(argv, stdin, timeout=timeout)

    tmux_core._tmux = fenced
    threading.Thread(target=_end_with_the_parent, name="fence", daemon=True).start()
    why = check()
    if why is not None:
        _end(BREACHED, f"fenced: {why}")


def _end_with_the_parent() -> None:
    parent = int(os.environ[PARENT_ENV])
    while os.getppid() == parent:
        time.sleep(0.05)
    _end(GONE, "the test is gone")


def line() -> str:
    """Wait for the test's next line. An empty read is the end of stdin, so the test is over: the
    process ends here and never goes on."""
    said = sys.stdin.readline()
    if not said:
        _end(GONE, "the test let go")
    return said.strip()


def _end(code: int, why: str) -> NoReturn:
    with suppress(Exception):
        print(why, file=sys.stderr, flush=True)
    os._exit(code)


# --- in the test's process -----------------------------------------------------------------------


@dataclass
class Fence:
    """The test's own socket folder, what it started, and how all of it ends."""

    folder: Path
    real: str
    """The real tmux, for the gate."""
    started: list[tuple[subprocess.Popen[str], str | None]] = field(default_factory=list)
    """Each process, with its start time (``procs.ProcInfo.started``): the pid is its own."""
    over: threading.Event = field(default_factory=threading.Event)
    """Set as the test ends: a thread of it that waits stops there (:meth:`wait_for`)."""
    breaches: list[str] = field(default_factory=list)
    after: subprocess.Popen[bytes] | None = None
    """What ends this test's servers should its process be killed (``live_tmux_servers``): it
    waits on a pipe this process holds, in a session of its own, past a kill of the group."""
    lower: Callable[[], None] = lambda: None
    """Takes the fence of this process down: :meth:`up` does, once no thread of the test runs."""

    @property
    def socket(self) -> Path:
        return self.folder / "asq"

    @property
    def refused(self) -> Path:
        """Where the gate writes down each call it refused, a pane's own process's too."""
        return self.folder.parent / "tmux-refused.log"

    def environment(self) -> dict[str, str]:
        """What fences a process, and every one it starts, the panes' among them."""
        return {
            FOLDER_ENV: str(self.folder),
            REAL_ENV: self.real,
            REFUSED_ENV: str(self.refused),
            PARENT_ENV: str(os.getpid()),
            "PATH": f"{BIN}{os.pathsep}{os.environ['PATH']}",
        }

    def up(self) -> Iterator[Fence]:
        """Fence this process for the test (a fixture's body), and end everything after it."""
        before = set(threading.enumerate())
        kept = {name: os.environ.get(name) for name in self.environment()}
        argv_on, run = TmuxServer._argv_on, tmux_core._tmux

        def fenced(argv: Any, stdin: bytes | None, *, timeout: float | None = None) -> Completed:
            if not own(argv):
                self.breaches.append(str(argv))
                raise Breach(f"a live test addressed another tmux server: {argv}")
            return run(argv, stdin, timeout=timeout)

        def lower() -> None:
            TmuxServer._argv_on = argv_on  # type: ignore[method-assign]
            tmux_core._tmux = run
            for name, value in kept.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

        self.lower = lower
        os.environ.update(self.environment())
        TmuxServer._argv_on = _fenced_argv  # type: ignore[method-assign, assignment]
        tmux_core._tmux = fenced
        quiet = False
        try:
            why = check()
            assert why is None, f"nothing was started: {why}"
            self.after = subprocess.Popen(
                [sys.executable, "-I", live_tmux_servers.__file__, str(self.folder)],
                stdin=subprocess.PIPE,
                start_new_session=True,
            )
            yield self
        finally:
            try:
                self.down()
            finally:
                quiet = self._threads_ended(before)
                if quiet:  # else the fence stays: what still runs is kept in it
                    lower()
        assert quiet, "a thread of this test still runs: the fence was left up"
        with suppress(FileNotFoundError):
            self.breaches += self.refused.read_text(encoding="utf-8").splitlines()
        assert self.breaches == [], self.breaches

    def start(self, code: str, *args: str, env: Mapping[str, str]) -> subprocess.Popen[str]:
        """``code`` in a process of its own, fenced before it runs and ended with the test."""
        child = subprocess.Popen(
            [sys.executable, "-c", f"from tests import live_tmux\n{FIRST}{code}", *args],
            cwd=BIN.parent.parent,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**env, **self.environment()},
        )
        found = procs.inspect(child.pid)
        self.started.append((child, found.started if found is not None else None))
        return child

    def wait_for(self, event: threading.Event, seconds: float) -> None:
        """Wait for ``event`` in a thread of the test's. Once the test is over, or after
        ``seconds``, the thread ends here (:class:`Breach` passes every ``except Exception``)."""
        deadline = time.monotonic() + seconds
        while not event.wait(0.05):
            if self.over.is_set() or time.monotonic() > deadline:
                raise Breach("the test is over: this thread goes no further")

    def down(self) -> None:
        """End every process the test started, then its servers."""
        self.over.set()
        for child, at in self.started:
            if child.poll() is None and _is(child.pid, at):
                with suppress(ProcessLookupError):
                    os.kill(child.pid, live_tmux_servers.KILL)
        for child, _ in self.started:
            child.wait(timeout=10)
        for child, _ in self.started:  # only now: a held one reads its stdin's end as a line
            for pipe in (child.stdin, child.stdout, child.stderr):
                if pipe is not None:
                    with suppress(OSError, ValueError):
                        pipe.close()
        left = live_tmux_servers.end(str(self.folder))
        if self.after is not None and self.after.stdin is not None:
            self.after.stdin.close()
            self.after.wait(timeout=30)
        assert left == {}, left

    def servers(self) -> dict[int, str]:
        """The tmux servers on a socket in this test's folder, by pid (``live_tmux_servers``)."""
        return live_tmux_servers.servers(str(self.folder))

    def _threads_ended(self, before: set[threading.Thread]) -> bool:
        deadline = time.monotonic() + THREADS_END_WITHIN
        for thread in set(threading.enumerate()) - before:
            if thread is not threading.current_thread() and not thread.daemon:
                thread.join(timeout=max(0.0, deadline - time.monotonic()))
        return not [
            thread
            for thread in set(threading.enumerate()) - before
            if thread.is_alive() and not thread.daemon
        ]


FIRST = "live_tmux.fence_this_process()\n"
"""The first line of every process a test starts."""


def _is(pid: int, started: str | None) -> bool:
    """Whether ``pid`` is still the process it was: an unreaped child's pid is nobody else's,
    and its start time says so again."""
    found = procs.inspect(pid)
    return found is None or started is None or found.started == started


def fence_for(private: Path) -> Fence:
    """The fence of a test whose private folder is ``private`` (``no_real_fleet``'s, which the
    suite's own sweep looks through for what a killed run left)."""
    real = shutil.which("tmux")
    assert real is not None, "tmux is not installed"
    folder = private.resolve() / f"tmux-{private_fleets.uid()}"
    folder.mkdir(mode=0o700, exist_ok=True)
    return Fence(folder, real)
