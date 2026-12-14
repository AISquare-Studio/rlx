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
import math
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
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

BEHIND_SECONDS = 10.0
"""How long an answer may take on a connection that goes on delivering a stream's events."""
WRITTEN_SECONDS = 0.2
"""How long the TUI's end waits for what its finishing connections still have to write
(:func:`stop_keeping`): they are this process's threads, and end with it."""
ENDED_SECONDS = 2.0
"""How long after :meth:`RlxdPipe.finish` its process is ended as it is, when it or rlxd is
stuck: no pane that left the screen leaves a process or a thread behind it."""

CLIENT = "rlx"
"""The name a connection's ``hello`` gives, unless it is made with one."""

HELLO_ID = 0
"""The id of ``hello``'s reply, which ``rlxd pipe`` prints first."""

Envelope = dict[str, Any]


def _spawn_pipe(command: Sequence[str], client: str) -> subprocess.Popen[bytes]:
    """A registered spawn seam (``core.spawn.SEAMS``): one ``rlxd pipe`` for this home, as
    rlxd's own command line runs (``upgrade_daemons.Rlxd``), named ``client``. Away from the
    terminal's signals, so a Ctrl-C there reaches the TUI and never this: its own session, or on
    Windows no console. No model process."""
    argv = [*command, "pipe", "--role", "cli", "--client", client]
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


Answer = Callable[[Envelope | None], None]
"""What is told rlxd's reply, or ``None`` when none is coming, on one of the pipe's threads."""


@dataclass
class _Asked:
    """A question on its way, or a stream's, whose reply ends the stream."""

    answer: Answer
    sent: float
    stream: bool = False


class RlxdPipe:
    """One ``rlxd pipe``: a question from any thread, answered by the reply with its id. A
    thread of its own writes, so a stuck rlxd never blocks who asks, and another reads.

    ``lasts`` is how long it stays with nothing to show (:meth:`keep_open`), ``None`` for until
    it is let go. ``on_event`` is told each event of a stream asked for on it, and ``on_end``
    that it ended, once, after everything that waited was answered ``None``: both on its
    reader's thread."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        client: str = CLIENT,
        lasts: float | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        on_end: Callable[[], object] | None = None,
    ) -> None:
        """Raises :class:`OSError` when no process could be started."""
        self._lock = threading.Lock()
        self._waiting: dict[int, _Asked] = {}
        self._outbox: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._last_id = HELLO_ID
        self._lasts = math.inf if lasts is None else lasts
        self._kept_until = time.monotonic() + self._lasts
        self._on_event = on_event
        self._on_end = on_end
        self._finishing = False
        self._written = threading.Event()
        """Everything asked before :meth:`finish` was handed to the process."""
        self.opened_at = time.monotonic()
        self._heard_at = self.opened_at
        """When rlxd last said anything on it, an event included."""
        self.ready = False
        """``hello`` was answered, and the connection has not ended."""
        self.answered = False
        """``hello`` was answered, whatever became of it since."""
        self.ended = False
        self._overdue: threading.Timer | None = None
        self._process = _spawn_pipe(command, client)
        reader = threading.Thread(target=self._hear_replies, name="rlxd-pipe-read", daemon=True)
        writer = threading.Thread(target=self._carry_frames, name="rlxd-pipe-write", daemon=True)
        reader.start()
        writer.start()

    @property
    def pid(self) -> int:
        return self._process.pid

    def keep_open(self) -> None:
        """Something is there to show: the connection stays as long again."""
        self._kept_until = time.monotonic() + self._lasts

    def ask_on_pipe(
        self, method: str, params: Mapping[str, Any], answer: Answer, *, stream: bool = False
    ) -> bool:
        """Asks, ``hello`` answered yet or not: rlxd takes what is sent in order, so nothing
        waits for it. ``False``, with nothing sent, once the connection ended or is ending."""
        with self._lock:
            if self.ended or self._finishing:
                return False
            self._last_id += 1
            self._waiting[self._last_id] = _Asked(answer, time.monotonic(), stream)
            frame = {"id": self._last_id, "method": method, "params": params}
            self._outbox.put(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
        return True

    def ask_rlxd(self, method: str, params: Mapping[str, Any], seconds: float) -> Envelope | None:
        """rlxd's reply, or ``None``: not connected, ended meanwhile, or silent for
        ``seconds``. One that comes later is nobody's."""
        if not self.ready:
            return None
        answer: Future[Envelope | None] = Future()
        if not self.ask_on_pipe(method, params, answer.set_result):
            return None
        try:
            return answer.result(seconds)
        except TimeoutError:
            return None

    def silent_for(self, seconds: float) -> bool:
        """Whether a question waits and rlxd has said nothing at all for ``seconds``. While a
        program floods the stream its events come first, and an answer behind them is on its way:
        given up then, the connection took the Ctrl-C into that flood with it. It has
        :data:`BEHIND_SECONDS`, whatever else is heard."""
        with self._lock:
            sent = [asked.sent for asked in self._waiting.values() if not asked.stream]
        if not sent:
            return False
        now, oldest = time.monotonic(), min(sent)
        return now - max(oldest, self._heard_at) >= seconds or now - oldest >= BEHIND_SECONDS

    def let_go(self) -> None:
        """Ends the connection: what waits is answered ``None``. Its process holds nothing,
        so it is ended as it is, however stuck."""
        self._end_waiting()
        self._outbox.put(None)
        self._end_process()

    def finish(self) -> None:
        """Ends the connection once everything asked on it was answered, or after
        :data:`ANSWER_SECONDS`: a key typed as its pane leaves the screen still arrives. Returns
        at once, whatever is still to be written: a TUI that quits waits for that
        (:func:`stop_keeping`). A process still there after :data:`ENDED_SECONDS`, its writer
        stuck in a write or rlxd in an answer, is ended as it is."""
        with self._lock:
            over, self._finishing = self._finishing or self.ended, True
            if over:
                return
            self._kept_until = min(self._kept_until, time.monotonic() + ANSWER_SECONDS)
        _FINISHING.add(self)
        self._outbox.put(b"")  # the writer looks again: all it was given is written by then
        overdue = threading.Timer(ENDED_SECONDS, self._end_process)
        overdue.daemon = True
        self._overdue = overdue
        overdue.start()

    def wait_written(self, seconds: float) -> None:
        """Waits until what was asked before :meth:`finish` is written, ``seconds`` at most."""
        self._written.wait(max(seconds, 0.0))

    def _end_process(self) -> None:
        with contextlib.suppress(OSError):
            self._process.kill()

    def _end_waiting(self) -> None:
        with self._lock:
            self.ready = False
            self.ended = True
            waiting, self._waiting = list(self._waiting.values()), {}
        for asked in waiting:
            asked.answer(None)

    def _finished(self) -> bool:
        with self._lock:
            return self._finishing and all(asked.stream for asked in self._waiting.values())

    def _carry_frames(self) -> None:
        """The writer: each frame as it is asked, until the connection is let go, has finished,
        or has had nothing to show for as long as it lasts."""
        stdin = self._process.stdin
        assert stdin is not None
        while (left := self._kept_until - time.monotonic()) > 0 and not self._finished():
            try:
                frame = self._outbox.get(timeout=None if left == math.inf else left)
            except queue.Empty:
                continue  # kept on meanwhile, or over: the loop looks again
            if frame is None:
                break
            if not frame:
                self._written.set()  # :meth:`finish`'s, behind all that was asked
                continue
            try:
                stdin.write(frame)
                stdin.flush()
            except (OSError, ValueError):
                break  # the process is gone; the reader hears its end too
        self._written.set()
        self._end_waiting()
        with contextlib.suppress(OSError, ValueError):
            stdin.close()  # which ends ``rlxd pipe``

    def _hear_replies(self) -> None:
        """The reader: ``hello``'s reply, then each reply to whoever waits for it."""
        stdout = self._process.stdout
        assert stdout is not None
        with contextlib.suppress(OSError, ValueError):
            for line in stdout:
                self._heard_at = time.monotonic()
                if not self._heard_reply(line):
                    break
        self._end_waiting()
        self._outbox.put(None)  # the writer closes stdin, so the process ends whatever it does
        with contextlib.suppress(OSError, ValueError):
            stdout.close()
        if self._on_end is not None:
            self._on_end()
        self._process.wait()
        if self._overdue is not None:
            self._overdue.cancel()
        _FINISHING.discard(self)

    def _heard_reply(self, line: bytes) -> bool:
        """Whether to go on: not past a refused ``hello``, or a line that is no frame."""
        try:
            reply = json.loads(line)
        except ValueError:
            return False
        if not isinstance(reply, dict):
            return False
        if "ok" not in reply:
            if self._on_event is not None:
                self._on_event(reply)
            return True
        said = reply.get("id")
        if said == HELLO_ID:
            with self._lock:
                self.answered = self.ready = bool(reply.get("ok")) and not self.ended
            return self.answered
        with self._lock:
            asked = self._waiting.pop(said, None) if isinstance(said, int) else None
            finishing = self._finishing
        if asked is not None:
            asked.answer(reply)
        if finishing:
            self._outbox.put(b"")  # the writer looks whether that was the last
        return True


_FINISHING: set[RlxdPipe] = set()
"""The connections that finish: their panes let go of them, and something may be on its way."""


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
                self._pipe = RlxdPipe(command, lasts=KEPT_SECONDS)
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
    """The TUI ends: its connection does too, and every question goes by process again. What was
    typed into a pane last is on its way first, :data:`WRITTEN_SECONDS` at most for them all."""
    global _kept
    kept, _kept = _kept, None
    if kept is not None:
        kept.let_go()
    until = time.monotonic() + WRITTEN_SECONDS
    for pipe in list(_FINISHING):
        pipe.wait_written(until - time.monotonic())
