"""The TUI's kept connection to rlxd (#89, the first part of handoff 1.9): one ``rlxd pipe``
process held open, as the TUI holds a ``tmux -C`` client, instead of one ``rlxd call`` process
for every look at an agent on rlxd.

``services.rlxd_host`` asks it first, for the three methods that only read (:data:`READS`) and
so are always safe to ask again: with no connection, or no answer in :data:`ANSWER_SECONDS`,
the same question goes by process, as it always did. A method that acts (``pty.spawn``,
``pty.write``) never comes here: rlxd answers a connection's requests one at a time, so a slow
one would hold up every look behind it, and one that was sent and not answered may have
happened.

Only the TUI turns it on (:func:`keep_connection`): a command asks rlxd once or twice and ends.
Even there the connection exists only while it has something to show:

- It opens when a ``pty.list`` names a live PTY, or a PTY's screen is read, never on its own:
  a home whose agents all run on tmux, or with no rlxd, starts no process for it.
- It opens in the background. Nothing waits for it: until ``hello`` is answered, questions go by
  process.
- It ends :data:`KEPT_SECONDS` after the last such reply.

It says ``hello`` as ``cli``, so it never counts among the clients that keep rlxd up: ``rlx
fleet stop`` in another terminal asks rlxd to stop once, and a TUI that looks on must not be
why it stays (``rlxd_host.wind_down``). When rlxd stops, the connection ends with it.

A connection that ended or went silent is tried again after :data:`AGAIN_SECONDS`; one that
never got as far as ``hello``'s reply, such as an older rlxd without the command, after
:data:`AGAIN_NEVER_SECONDS` (``cli.ui.terminal``'s rules for a ``tmux -C`` client).
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from typing import Any

from aisquare.core.spawn import rlxd_env, untraced_env

_log = logging.getLogger(__name__)

READS = frozenset({"status", "pty.list", "pty.screen"})
"""What is asked on the connection: what only reads, and is answered at once."""
ANSWER_SECONDS = 1.0
"""How long an answer may take before the connection is given up and the question goes by
process, which waits as long as it ever did."""
HELLO_SECONDS = 5.0
"""How long a new connection may take to say ``hello``; nothing waits for it meanwhile."""
KEPT_SECONDS = 10.0
"""How long the connection outlives the last reply that showed a live PTY, or a screen."""
AGAIN_SECONDS = 5.0
"""How long after a connection that had answered ended, another is tried."""
AGAIN_NEVER_SECONDS = 60.0
"""How long after one that never answered."""

HELLO_ID = 0
"""The id of ``hello``'s reply, which ``rlxd pipe`` prints first."""

Envelope = dict[str, Any]


def _spawn_pipe(command: Sequence[str]) -> subprocess.Popen[bytes]:
    """A registered spawn seam (``core.spawn.SEAMS``): one ``rlxd pipe`` for this home, as
    rlxd's own command line runs (``upgrade_daemons.Rlxd``). Away from the terminal's signals,
    so a Ctrl-C there reaches the TUI and never this: its own session, or on Windows no
    console. No model process."""
    argv = [*command, "pipe", "--role", "cli"]
    env = rlxd_env(untraced_env())
    if sys.platform == "win32":
        return subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    return subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        start_new_session=True,
    )


class RlxdPipe:
    """One ``rlxd pipe``: a question from any thread, answered by the reply with its id. A
    thread of its own writes, so a stuck rlxd never blocks who asks, and another reads."""

    def __init__(self, command: Sequence[str]) -> None:
        """Raises :class:`OSError` when no process could be started."""
        self._lock = threading.Lock()
        self._waiting: dict[int, Future[Envelope | None]] = {}
        self._outbox: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._last_id = HELLO_ID
        self._kept_until = time.monotonic() + KEPT_SECONDS
        self.opened_at = time.monotonic()
        self.ready = False
        """``hello`` was answered, and the connection has not ended."""
        self.answered = False
        """``hello`` was answered, whatever became of it since."""
        self.ended = False
        self._process = _spawn_pipe(command)
        reader = threading.Thread(target=self._hear_replies, name="rlxd-pipe-read", daemon=True)
        writer = threading.Thread(target=self._carry_frames, name="rlxd-pipe-write", daemon=True)
        reader.start()
        writer.start()

    @property
    def pid(self) -> int:
        return self._process.pid

    def keep_open(self) -> None:
        """Something is there to show: the connection stays another :data:`KEPT_SECONDS`."""
        self._kept_until = time.monotonic() + KEPT_SECONDS

    def ask_rlxd(self, method: str, params: Mapping[str, Any], seconds: float) -> Envelope | None:
        """rlxd's reply, or ``None``: not connected, ended meanwhile, or silent for
        ``seconds``."""
        answer: Future[Envelope | None] = Future()
        with self._lock:
            if not self.ready:
                return None
            self._last_id += 1
            mine = self._last_id
            self._waiting[mine] = answer
            frame = {"id": mine, "method": method, "params": params}
            self._outbox.put(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
        try:
            return answer.result(seconds)
        except TimeoutError:
            with self._lock:
                self._waiting.pop(mine, None)
            return None

    def let_go(self) -> None:
        """Ends the connection: what waits is answered ``None``. Its process holds nothing,
        so it is ended as it is, however stuck."""
        self._end_waiting()
        self._outbox.put(None)
        with contextlib.suppress(OSError):
            self._process.kill()

    def _end_waiting(self) -> None:
        with self._lock:
            self.ready = False
            self.ended = True
            waiting, self._waiting = list(self._waiting.values()), {}
        for answer in waiting:
            answer.set_result(None)

    def _carry_frames(self) -> None:
        """The writer: each frame as it is asked, until the connection is let go or has had
        nothing to show for :data:`KEPT_SECONDS`."""
        stdin = self._process.stdin
        assert stdin is not None
        while (left := self._kept_until - time.monotonic()) > 0:
            try:
                frame = self._outbox.get(timeout=left)
            except queue.Empty:
                continue  # kept on meanwhile, or over: the loop looks again
            if frame is None:
                break
            try:
                stdin.write(frame)
                stdin.flush()
            except (OSError, ValueError):
                break  # the process is gone; the reader hears its end too
        self._end_waiting()
        with contextlib.suppress(OSError, ValueError):
            stdin.close()  # which ends ``rlxd pipe``

    def _hear_replies(self) -> None:
        """The reader: ``hello``'s reply, then each reply to whoever waits for it."""
        stdout = self._process.stdout
        assert stdout is not None
        with contextlib.suppress(OSError, ValueError):
            for line in stdout:
                if not self._heard_reply(line):
                    break
        self._end_waiting()
        self._outbox.put(None)  # the writer closes stdin, so the process ends whatever it does
        with contextlib.suppress(OSError, ValueError):
            stdout.close()
        self._process.wait()

    def _heard_reply(self, line: bytes) -> bool:
        """Whether to go on: not past a refused ``hello``, or a line that is no frame."""
        try:
            reply = json.loads(line)
        except ValueError:
            return False
        if not isinstance(reply, dict):
            return False
        said = reply.get("id")
        if said == HELLO_ID:
            with self._lock:
                self.answered = self.ready = bool(reply.get("ok")) and not self.ended
            return self.answered
        with self._lock:
            answer = self._waiting.pop(said, None) if isinstance(said, int) else None
        if answer is not None:
            answer.set_result(reply)
        return True  # one nobody waits for any more came too late, and is no news


class KeptConnection:
    """When the TUI has an :class:`RlxdPipe`, and when it has none (the module's rules)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pipe: RlxdPipe | None = None
        self._again_at = 0.0
        self._off = False

    @property
    def pipe(self) -> RlxdPipe | None:
        """The connection there is, whether or not ``hello`` was answered yet."""
        return self._pipe

    def ask(self, method: str, params: Mapping[str, Any]) -> Envelope | None:
        """rlxd's reply to a read, or ``None`` when it must be asked by process."""
        pipe = self._standing()
        if method not in READS or pipe is None:
            return None
        reply = pipe.ask_rlxd(method, params, ANSWER_SECONDS)
        if reply is None:
            if pipe.answered:
                self._give_up(pipe)
            return None
        if reply.get("ok") and shows_something(method, reply.get("data")):
            pipe.keep_open()
        return reply

    def heard_by_process(self, method: str, data: object, command: Sequence[str]) -> None:
        """A process asked and was told ``data``: the connection opens when that is something
        to show. ``command`` is the rlxd command line it asked with."""
        if not shows_something(method, data) or self._standing() is not None:
            return
        with self._lock:
            if self._off or self._pipe is not None or time.monotonic() < self._again_at:
                return
            try:
                self._pipe = RlxdPipe(command)
            except OSError as exc:
                _log.debug("no kept connection to rlxd: %s", exc)
                self._again_at = time.monotonic() + AGAIN_NEVER_SECONDS

    def let_go(self) -> None:
        """Ends the connection for good: the TUI is leaving."""
        with self._lock:
            self._off = True
            pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.let_go()

    def _standing(self) -> RlxdPipe | None:
        """The connection, unless it ended, or has not said ``hello`` in time."""
        pipe = self._pipe
        if pipe is None:
            return None
        late = not pipe.answered and time.monotonic() - pipe.opened_at >= HELLO_SECONDS
        if not pipe.ended and not late:
            return pipe
        self._give_up(pipe)
        return None

    def _give_up(self, pipe: RlxdPipe) -> None:
        """``pipe`` is no use any more: ended, and another tried after a while."""
        with self._lock:
            if self._pipe is not pipe:
                return  # another thread saw it first
            self._pipe = None
            wait = AGAIN_SECONDS if pipe.answered else AGAIN_NEVER_SECONDS
            self._again_at = time.monotonic() + wait
        pipe.let_go()
        _log.debug("the kept connection to rlxd ended; another is tried in %.0f s", wait)


def shows_something(method: str, data: object) -> bool:
    """Whether a reply is worth a connection: a live PTY, or a screen, which something shows."""
    if not isinstance(data, dict):
        return False
    if method == "pty.screen":
        return True
    ptys = data.get("ptys") if method == "pty.list" else None
    return isinstance(ptys, list) and any(
        isinstance(pty, dict) and not pty.get("exited") for pty in ptys
    )


_kept: KeptConnection | None = None


def kept_connection() -> KeptConnection | None:
    """This process's, or ``None`` where it keeps none: everywhere but in the TUI."""
    return _kept


def keep_connection() -> KeptConnection:
    """The TUI starts: from now on ``services.rlxd_host`` asks through a kept connection while
    there is something on rlxd to show. Answered by one :func:`stop_keeping`."""
    global _kept
    stop_keeping()
    _kept = KeptConnection()
    return _kept


def stop_keeping() -> None:
    """The TUI ends: its connection does too, and every question goes by process again."""
    global _kept
    kept, _kept = _kept, None
    if kept is not None:
        kept.let_go()
