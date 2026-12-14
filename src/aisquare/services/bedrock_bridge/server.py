"""The bridge process: a Messages endpoint on 127.0.0.1 that answers through Bedrock Converse.

**What it answers** (every route but ``HEAD`` and the proof asks for the slot's local token,
in :data:`API_KEY_HEADER` or ``Authorization: Bearer``, as Claude Code sends its
``apiKeyHelper``'s output, and each of the two that is sent must hold it; anything else gets
401):

- ``POST /v1/messages``: streamed (server-sent events) or not, through ConverseStream or
  Converse (``converse``). A body that is no Messages request is a 400; anything that fails
  inside the bridge is still answered (a 500, or an error event in a stream that began).
- ``POST /v1/messages/count_tokens``: 404, which Claude Code takes as a gateway without
  one and counts with its own estimate (Bedrock counts no tokens for Ergo).
- ``HEAD`` (Claude Code's warming probe, ``/api/hello``): 200, empty, no token needed.
- ``GET /_bridge/proof?nonce=<hex>``: no token needed, and none given: the HMAC of the nonce,
  this port and this pid under the slot's token (:func:`proof`), which ``lifecycle`` checks
  before it sends the token to a port, so a program that took the slot's port never gets it.
- ``GET /_bridge/health`` and ``POST /_bridge/stop``: for ``lifecycle``.
- Anything else: 404 in the Messages API's words.

**Streaming.** A streamed reply waits for Bedrock's status (at most :data:`HEADERS_GRACE_S`),
so an error before the stream keeps its own status: Claude Code retries a 429 or a 529 as
such; an error status that comes later goes out as an exception inside the stream would (a
throttle as ``overloaded_error``). Then ``message_start`` goes at once, with an estimate of
the prompt's size, and every event is written as it comes. Ergo can think for 15 to 25
seconds before its first word and then send its reasoning at once, so a ``ping`` goes whenever
nothing has gone out for :data:`PING_EVERY_S`: Claude Code's idle watchdog would otherwise end
the stream. Bedrock's side is read by a worker thread that always says how it ended (an
answer cut off mid-body included); when Claude Code hangs up (Esc) the request to Bedrock is
shut at once (``upstream.Cancel``).

**Secrets in answers.** Every byte of every answer passes :meth:`Handler._clean`, which takes
out the key this request carries and the slot's token: an error Bedrock words with either in
it reaches Claude Code redacted, whether as a status or inside a stream.

**Where it listens.** 127.0.0.1 alone, on the port the slot's last bridge had when it is
free (so the base URL in the slot's settings stays right), else another. Bound without asking
the resolver for the machine's name (a reverse lookup that is slow on some macOS machines).

**When it ends.** After its config's ``idle_seconds`` without a request, but never while a
Claude Code session of the slot runs (:func:`sessions_running`): the slot's settings name this
port, so it is held for them. Also when its slot's config is gone (the slot was removed), on
``/_bridge/stop``, or on SIGTERM.
"""

from __future__ import annotations

import calendar
import contextlib
import hmac
import json
import os
import queue
import random
import signal
import socket
import socketserver
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

from aisquare.core import procs
from aisquare.core.version import __version__
from aisquare.services.bedrock_bridge import converse, eventstream, slot_files, upstream
from aisquare.services.bedrock_bridge.messages import (
    PING,
    RETRIED,
    Event,
    error_body,
    estimate_tokens,
    sse,
)
from aisquare.services.bedrock_bridge.messages import Usage as _Usage

HOST: Final = "127.0.0.1"
PORT_RANGE: Final = (20_000, 32_000)
"""Where a slot's first port is drawn from: below every OS's ephemeral range (Linux from
32768, macOS and Windows from 49152), so an outgoing connection is never handed it while the
bridge is down and the slot's base URL keeps working when it comes back."""
PORT_TRIES: Final = 20
MAX_CONNECTIONS: Final = 64
"""How many connections the bridge answers at once, each on its own thread: Claude Code keeps
a handful (a turn, its side requests, a few subagents). One more is answered at once with a
503 that Claude Code retries, on the accepting thread, so no client (one that opens connection
after connection, or never sends its request) can make the bridge start threads without end."""
WORKER_JOIN_S: Final = 5.0
"""How long a request waits for its upstream worker once Bedrock's request was cut: the cut
ends the worker's read at once, so it is gone well within this."""

WATCH_EVERY_S: Final = 5.0
"""How often the bridge looks whether it is idle or its slot is gone."""
HEADERS_GRACE_S: Final = 5.0
PING_EVERY_S: Final = 10.0
HANGUP_CHECK_S: Final = 0.25
"""How often a stream waiting on a silent Bedrock looks whether Claude Code hung up (Esc), so
Bedrock's request ends then, not at the next ping that fails."""
CLIENT_TIMEOUT_S: Final = 60.0
"""How long a client socket may sit without sending what the bridge reads (a request's line,
headers or body) or taking what it writes: a connection that sends half a request holds a
thread no longer than this."""
MAX_BODY_BYTES: Final = 64 * 1024 * 1024
API_KEY_HEADER: Final = "X-Api-Key"
"""Where Claude Code sends its key helper's output, besides ``Authorization: Bearer``, as its
settings docs spell the header (HTTP names are read without case)."""
HEALTH: Final = "/_bridge/health"
STOP: Final = "/_bridge/stop"
PROOF: Final = "/_bridge/proof"
SESSIONS: Final = "sessions"
SESSION_SLACK_S: Final = 120.0
"""How much later than its session says it began the process holding a session file's pid may
have started and still count as that session: two minutes, for the clock stepping between the
two readings. A pid recycled since started later than that. Counting a stranger's pid only
keeps an idle bridge alive a while; missing a live session would lose the slot's port."""
PLATFORM: Final = sys.platform
"""The system ``core.procs``' start tokens are read for (a test names another)."""
"""Where Claude Code keeps one ``<pid>.json`` per session running in a config dir."""


def proof(token: str, nonce: str, port: int, pid: int) -> str:
    """What the slot's bridge on ``port``, process ``pid``, answers to ``nonce``: its HMAC under
    the slot's token. A listener without the token cannot make it, and a listener that relays
    the nonce to the real bridge on another port gets the wrong one."""
    message = f"rlx-bedrock-bridge:{nonce}:{port}:{pid}".encode()
    return hmac.new(token.encode(), message, "sha256").hexdigest()


def nonce_ok(nonce: str) -> bool:
    return 16 <= len(nonce) <= 128 and all(ch in "0123456789abcdef" for ch in nonce)


TURN_AWAY_S: Final = 0.25
"""How long the accepting thread lingers on a connection it turned away, reading what the
client sends, so the close that follows is a clean one and never a reset that would throw away
the 503 before the client read it. A flood past the cap is accepted no faster than this."""


def _turn_away(sock: Any) -> None:
    """Answer a connection past :data:`MAX_CONNECTIONS` with a 503 Claude Code retries, without
    handling its request: a short write, the bridge's side closed, and what the client sends for
    :data:`TURN_AWAY_S` read and dropped."""
    body = json.dumps(
        error_body(503, "the bridge is answering as many connections as it takes; retry")
    ).encode()
    head = (
        "HTTP/1.1 503 Service Unavailable\r\ncontent-type: application/json\r\n"
        f"content-length: {len(body)}\r\nx-should-retry: true\r\nretry-after: 1\r\n"
        "connection: close\r\n\r\n"
    ).encode()
    with contextlib.suppress(OSError, ValueError):
        sock.settimeout(TURN_AWAY_S)
        sock.sendall(head + body)
        sock.shutdown(socket.SHUT_WR)
        until = time.monotonic() + TURN_AWAY_S
        while (left := until - time.monotonic()) > 0:
            sock.settimeout(left)
            if not sock.recv(65536):
                break


def sessions_running(config_dir: Path) -> list[int]:
    """The pids of the Claude Code sessions running on the slot now. Each keeps
    ``sessions/<pid>.json`` in its config dir while it runs (2.1.318 and later). One whose
    process is gone (killed, so its file stayed) is not counted, nor one whose pid another
    process has now (:func:`_same_session`). A name that is no pid is skipped; nothing in a
    file can raise."""
    try:
        entries = list((config_dir / SESSIONS).iterdir())
    except OSError:
        return []
    found: list[int] = []
    for entry in entries:
        stem = entry.stem
        if entry.suffix != ".json" or not (stem.isascii() and stem.isdigit() and len(stem) < 10):
            continue
        pid = int(stem)
        if pid > 0 and pid != os.getpid() and procs.alive(pid) and _same_session(entry, pid):
            found.append(pid)
    return found


def _same_session(entry: Path, pid: int) -> bool:
    """Whether ``pid`` may still be the session's process: the process that holds it now did
    not start clearly later (:data:`SESSION_SLACK_S`) than the session says it began
    (:func:`session_began`), both in seconds since the epoch (:func:`started_epoch`). A
    process alive since before the session began held the pid then, so it is the session's; a
    pid recycled since started after. Where either side cannot be told (a file being written,
    no start in it, a process the system will not describe, a Linux without its boot time),
    the session counts: holding the port a while longer is the cheap mistake, idling out
    under a running session the dear one."""
    try:
        said: Any = json.loads(entry.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    began = session_began(said)
    if began is None:
        return True
    now = procs.inspect(pid)
    started = started_epoch(now.started, PLATFORM) if now is not None and now.started else None
    if started is None:
        return True
    return started <= began + SESSION_SLACK_S


def session_began(said: object, platform: str | None = None) -> float | None:
    """When the session a ``sessions/<pid>.json`` describes began, in seconds since the epoch:
    its ``startedAt`` (milliseconds since the epoch: 2.1.346 on macOS wrote 1797197919562 with
    ``procStart`` ``Sun Dec 13 21:38:39 2026``, the same second). Without it, ``procStart``
    on macOS only, the one system whose form has been seen (``ps``'s start time, which Claude
    Code asks in UTC, as rlx does; read as the machine's own time too, and the later taken);
    elsewhere its form is unknown and it is not read. ``None`` when nothing can be told."""
    if not isinstance(said, dict):
        return None
    at = said.get("startedAt")
    if isinstance(at, int | float) and not isinstance(at, bool) and 0 < at < 10**14:
        return float(at) / 1000
    start = said.get("procStart")
    if (platform or PLATFORM) != "darwin" or not isinstance(start, str):
        return None
    as_utc = lstart_epoch(start)
    if as_utc is None:
        return None
    # written in UTC (2.1.346), or in the machine's own time by a build that asks ps without
    # TZ=UTC: the later of the two, so a live session is counted either way
    return max(as_utc, as_utc - _utc_offset_s(as_utc))


_MONTHS: Final = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)
_FILETIME_EPOCH_S: Final = 11_644_473_600
"""Seconds from Windows' FILETIME origin (1601-01-01) to the Unix epoch."""


def lstart_epoch(text: str) -> float | None:
    """``ps``'s ``lstart`` (``Wed Dec  9 17:38:25 2026``) read as UTC, which is how rlx's
    ``core.procs`` and Claude Code both have ``ps`` write it, as seconds since the epoch;
    ``None`` when it is not that."""
    words = text.split()
    if len(words) != 5 or words[1] not in _MONTHS:
        return None
    day, clock, year = words[2], words[3].split(":"), words[4]
    if not (day.isascii() and day.isdigit() and year.isascii() and year.isdigit()):
        return None
    if len(clock) != 3 or not all(part.isascii() and part.isdigit() for part in clock):
        return None
    hour, minute, second = (int(part) for part in clock)
    if not (1 <= int(day) <= 31 and hour < 24 and minute < 60 and second < 61):
        return None
    if not 1970 <= int(year) < 3000:
        return None
    month = _MONTHS.index(words[1]) + 1
    return float(calendar.timegm((int(year), month, int(day), hour, minute, second, 0, 0, 0)))


def started_epoch(token: str, platform: str | None = None) -> float | None:
    """When the process whose ``core.procs`` start token is ``token`` began, in seconds since
    the epoch, read the way ``core.procs`` writes it on ``platform``; ``None`` where it cannot
    be told:

    - Windows: the creation time, a ``FILETIME`` (100 ns since 1601);
    - Linux: ``<boot id>.<starttime>``, clock ticks since this boot, added to the boot's own
      time (``btime`` in ``/proc/stat``);
    - macOS and the BSDs: ``ps``'s ``lstart`` in UTC (:func:`lstart_epoch`)."""
    platform = platform or PLATFORM
    if platform == "win32":
        if not (token.isascii() and token.isdigit()):
            return None
        return int(token) / 10_000_000 - _FILETIME_EPOCH_S
    if platform.startswith("linux"):
        _, dot, ticks = token.rpartition(".")
        if not dot or not (ticks.isascii() and ticks.isdigit()):
            return None
        boot, per_second = _boot_epoch(), _ticks_per_second()
        if boot is None or not per_second:
            return None
        return boot + int(ticks) / per_second
    return lstart_epoch(token)


def _utc_offset_s(at: float) -> float:
    """How far this machine's own time is ahead of UTC at ``at``, in seconds (0 when the
    system cannot say)."""
    try:
        return float(time.localtime(at).tm_gmtoff)
    except (OverflowError, OSError, ValueError):
        return 0.0


def _boot_epoch() -> float | None:
    """When this Linux booted, in seconds since the epoch (``btime`` in ``/proc/stat``)."""
    try:
        lines = Path("/proc/stat").read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        name, _, value = line.partition(" ")
        if name == "btime" and value.strip().isdigit():
            return float(value.strip())
    return None


def _ticks_per_second() -> int | None:
    """Linux's clock ticks a second (``starttime``'s unit)."""
    sysconf = getattr(os, "sysconf", None)
    try:
        found = sysconf("SC_CLK_TCK") if sysconf is not None else None
    except (OSError, ValueError):
        return None
    return found if isinstance(found, int) and found > 0 else None


class BridgeServer(ThreadingHTTPServer):
    """One slot's bridge: its config, its token, and what it last did."""

    daemon_threads = True
    request_queue_size = MAX_CONNECTIONS
    """Connections the system holds while the bridge has yet to take them (``socketserver``'s
    own is 5): a burst of Claude Code's (subagents starting together, or a turn while the bridge
    turns another away) waits for it, where past the queue macOS would reset it."""
    allow_reuse_address = sys.platform != "win32"
    """POSIX: rebind the slot's port while old connections linger in TIME_WAIT. Windows'
    SO_REUSEADDR would let another socket bind the same port, so it gets
    SO_EXCLUSIVEADDRUSE instead (:meth:`server_bind`)."""

    def __init__(self, config_dir: Path, port: int) -> None:
        self.config_dir = config_dir
        self.lock = threading.Lock()
        self.last_activity = time.monotonic()
        self.inflight = 0
        self.stopping = False
        self.ended = threading.Event()
        self._config_signature: tuple[int, int] | None = None
        self._config: slot_files.Config | None = None
        self._handlers = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.turned_away = 0
        super().__init__((HOST, port), Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        """A thread for the connection while fewer than :data:`MAX_CONNECTIONS` have one;
        past that a 503 to retry, written here, and the connection closed."""
        if not self._handlers.acquire(blocking=False):
            self.turned_away += 1
            _turn_away(request)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._handlers.release()  # no thread was started to give it back
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._handlers.release()

    def server_bind(self) -> None:
        """Bind as ``socketserver`` does, and no more: ``HTTPServer.server_bind`` then asks the
        resolver for this machine's name (``socket.getfqdn``, a reverse lookup of 127.0.0.1),
        which the bridge never reads and which held a start past its wait on a macOS runner
        (as ``services.native_telemetry``'s receiver once was)."""
        if sys.platform == "win32":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = int(port)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A request that failed outside its handler's own care: its kind in the log, never a
        traceback (its text could quote what a request carried). A client that hung up is no
        failure."""
        failure = sys.exc_info()[1]
        if isinstance(failure, ConnectionError | TimeoutError):
            return
        self.bridge_log(f"a request failed: {type(failure).__name__}")

    # -- what it serves -----------------------------------------------------------------

    def slot_config(self) -> slot_files.Config | None:
        """The slot's config, read again when its file changed (a re-key's new region)."""
        path = slot_files.folder(self.config_dir) / slot_files.CONFIG
        try:
            found = path.stat()
        except OSError:
            return None
        signature = (found.st_mtime_ns, found.st_size)
        if signature != self._config_signature:
            self._config = slot_files.read_config(self.config_dir)
            self._config_signature = signature
        return self._config

    def local_token(self) -> str | None:
        return slot_files.read_token(self.config_dir)

    def known_secrets(self) -> list[str | None]:
        """What no log line or state may hold: the token and the slot's key as its file is now
        (a request's own key is added by its handler)."""
        config = self.slot_config()
        key = slot_files.read_key(config.key_path) if config is not None else None
        return [self.local_token(), key]

    def bridge_log(self, line: str, secrets_: Iterable[str | None] = ()) -> None:
        said = slot_files.redacted(line, [*secrets_, *self.known_secrets()])
        slot_files.log_line(self.config_dir, said)

    def remember_error(self, status: int, words: str, secrets_: Iterable[str | None] = ()) -> None:
        """Keep Bedrock's last error in the state file, for the doctor's row."""
        state = slot_files.read_state(self.config_dir)
        if state is None or state.pid != os.getpid():
            return
        said = slot_files.redacted(f"{status}: {words}", [*secrets_, *self.known_secrets()])
        slot_files.write_state(
            self.config_dir, replace(state, last_error=said[:300], last_error_at=time.time())
        )

    def remember_ok(self) -> None:
        state = slot_files.read_state(self.config_dir)
        if state is None or state.pid != os.getpid() or state.last_error_at is None:
            return
        if state.last_ok_at is not None and state.last_ok_at >= state.last_error_at:
            return
        slot_files.write_state(self.config_dir, replace(state, last_ok_at=time.time()))

    # -- activity -----------------------------------------------------------------------

    def request_began(self) -> bool:
        """Count a request in; ``False`` once the bridge took a stop, and so answers no more."""
        with self.lock:
            if self.stopping:
                return False
            self.inflight += 1
            self.last_activity = time.monotonic()
            return True

    def stop_when(self, *, idle_only: bool) -> bool:
        """Take a stop (the caller answers it, then :meth:`end_bridge`): ``False`` when
        ``idle_only`` and a request is in flight. Checked and taken under the lock
        :meth:`request_began` counts under, so no request slips between the check and the
        stop: one that comes after is refused, and Claude Code retries it."""
        with self.lock:
            if idle_only and self.inflight:
                return False
            self.stopping = True
        return True

    def request_finished(self) -> None:
        with self.lock:
            self.inflight -= 1
            self.last_activity = time.monotonic()

    def idle_for(self) -> float:
        with self.lock:
            return 0.0 if self.inflight else time.monotonic() - self.last_activity

    def end_bridge(self) -> None:
        """Stop serving, from any thread but the serving one; a request that comes after is
        refused (Claude Code retries it), never begun and then cut."""
        with self.lock:
            self.stopping = True
        if not self.ended.is_set():
            self.ended.set()
            threading.Thread(target=self.shutdown, daemon=True).start()


@dataclass
class _Stats:
    """What one streamed request's log line says besides its outcome, for the live check."""

    pings: int = 0
    longest_gap: float = 0.0
    last_upstream: float = 0.0

    def heard(self) -> None:
        now = time.monotonic()
        self.longest_gap = max(self.longest_gap, now - self.last_upstream)
        self.last_upstream = now


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    protocol_version = "HTTP/1.1"
    server_version = "rlx-bedrock-bridge"
    sys_version = ""

    _secrets: tuple[str, ...] = ()
    _answered: bool = False
    _said: str = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(CLIENT_TIMEOUT_S)  # half a request holds no thread for long

    def log_message(self, format: str, *args: object) -> None:
        pass  # the bridge logs its own lines (BridgeServer.log), never a header

    # -- plumbing -----------------------------------------------------------------------

    def _fresh(self) -> None:
        """A new request on this connection: nothing kept from the last one."""
        self._secrets, self._answered, self._said = (), False, ""

    def _keep_secret(self, secret: str | None) -> None:
        if secret and len(secret) >= 8 and secret not in self._secrets:
            self._secrets = (*self._secrets, secret)

    def _clean(self, data: bytes) -> bytes:
        """The one place every answer's bytes pass (a whole body, or one streamed chunk) before
        they go out: the key this request carries and the slot's token taken out, so an error
        Bedrock words with either in it reaches Claude Code redacted, HTTP or in-stream."""
        for secret in self._secrets:
            data = data.replace(secret.encode(), slot_files.REDACTED.encode())
        return data

    def _header(self, name: str, value: str) -> None:
        """A header of an answer, through :meth:`_clean` like its body (a request id is
        Bedrock's to word), and printable ASCII only."""
        cleaned = self._clean(value.encode("utf-8", "replace")).decode("ascii", "replace")
        self.send_header(name, "".join(ch for ch in cleaned if " " <= ch <= "~")[:256])

    def _remember(self, status: int, words: str) -> None:
        self.server.remember_error(status, words, self._secrets)

    def _log(self, line: str) -> None:
        self.server.bridge_log(line, self._secrets)

    def _route(self) -> str:
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _send_json(
        self,
        status: int,
        data: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        body = self._clean(json.dumps(data, separators=(",", ":")).encode("utf-8"))
        self._answered = True
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        for name, value in (headers or {}).items():
            self._header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _error(
        self,
        status: int,
        words: str,
        *,
        retry: bool | None = None,
        retry_after: str | None = None,
        kind: str | None = None,
        request_id: str | None = None,
    ) -> None:
        """An error as the Messages API words one; ``x-should-retry`` says whether Claude Code
        should retry (by the status unless ``retry`` says)."""
        found = error_body(status, words)
        if kind is not None:
            found["error"]["type"] = kind
        if request_id:
            found["request_id"] = request_id
        again = status in RETRIED if retry is None else retry
        headers = {"x-should-retry": "true" if again else "false"}
        if retry_after and again:
            headers["retry-after"] = retry_after
        if request_id:
            headers["request-id"] = request_id
        self._send_json(status, found, headers=headers)

    def _authorized(self) -> bool:
        expected = self.server.local_token()
        if expected is None:
            return False
        self._keep_secret(expected)
        offered: list[str] = []
        if (key := self.headers.get(API_KEY_HEADER)) is not None:
            offered.append(key.strip())
        if (bearer := self.headers.get("authorization")) is not None:
            scheme, _, value = bearer.strip().partition(" ")
            offered.append(value.strip() if scheme.lower() == "bearer" else "")
        # every token header sent must hold the token: one right beside one wrong is refused
        return bool(offered) and all(
            hmac.compare_digest(each.encode(), expected.encode()) for each in offered
        )

    def _local_host(self) -> bool:
        """The Host header names this loopback listener: a page in a browser that a DNS name
        rebinds to 127.0.0.1 sends its own name, and is refused before the token is looked at."""
        host = (self.headers.get("host") or "").strip().lower()
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]", 1)[0] + "]"
        return name in ("127.0.0.1", "localhost", "[::1]")

    def _refused(self) -> bool:
        if not self._local_host():
            self.close_connection = True  # its body is unread
            self._error(403, "the bridge answers only requests made to 127.0.0.1")
            return True
        if not self._authorized():
            self.close_connection = True  # its body is unread
            self._log(f"{self.command} {self._route()} 401 no or wrong local token")
            self._error(
                401,
                "this rlx bridge needs its local token; start Claude Code on the Ergo slot "
                "through rlx",
            )
            return True
        return False

    def _body(self) -> dict[str, Any] | None:
        length = self.headers.get("content-length")
        if length is None or not length.isdigit():
            self.close_connection = True
            self._error(411, "a request body needs a content-length")
            return None
        size = int(length)
        if size > MAX_BODY_BYTES:
            self.close_connection = True
            self._error(413, "the request is larger than the bridge takes")
            return None
        try:
            found: Any = json.loads(self.rfile.read(size) or b"{}")
        except RecursionError:
            self._error(400, "the request body is nested deeper than the bridge reads")
            return None
        except ValueError:
            self._error(400, "the request body is not JSON")
            return None
        if not isinstance(found, dict):
            self._error(400, "the request body is not a JSON object")
            return None
        return found

    # -- routes -------------------------------------------------------------------------

    def do_HEAD(self) -> None:
        self._fresh()
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        self._fresh()
        route = self._route()
        if route == PROOF:
            self._prove()
            return
        if self._refused():
            return
        if route == HEALTH:
            with self.server.lock:
                inflight = self.server.inflight
            self._send_json(
                200,
                {
                    "ok": True,
                    "pid": os.getpid(),
                    "port": self.server.port,
                    "slot": str(self.server.config_dir),
                    "version": __version__,
                    "inflight": inflight,
                },
            )
            return
        self._error(404, f"the bridge has no {route}")

    def _prove(self) -> None:
        """The proof that this listener holds the slot's token, asked without it."""
        if not self._local_host():
            self._error(403, "the bridge answers only requests made to 127.0.0.1")
            return
        nonce = (parse_qs(urlsplit(self.path).query).get("nonce") or [""])[0]
        token = self.server.local_token()
        if not nonce_ok(nonce) or token is None:
            self._error(400, "a proof needs a nonce of hex digits, and a slot with a token")
            return
        self._send_json(200, {"proof": proof(token, nonce, self.server.port, os.getpid())})

    def do_POST(self) -> None:
        self._fresh()
        if self._refused():
            return
        route = self._route()
        if route == STOP:
            idle_only = "if_idle=1" in self.path.partition("?")[2].split("&")
            if not self.server.stop_when(idle_only=idle_only):
                self._error(409, "the bridge is answering a request; ask again once it is idle")
                self._log("stop refused: a request is in flight")
                return
            self._send_json(200, {"ok": True})
            self._log("stop asked")
            self.server.end_bridge()
            return
        if not self.server.request_began():
            self.close_connection = True
            self._error(503, "the slot's bridge is stopping; retrying reaches the next one")
            return
        started = time.monotonic()
        try:
            body = self._body()
            if body is None:
                return
            if route != "/v1/messages":  # count_tokens too: Claude Code then estimates itself
                self._error(404, f"the bridge has no {route}")
                return
            outcome = self._messages(body)
            session = (self.headers.get("x-claude-code-session-id") or "-")[:64]
            self._log(
                f"POST {route} {outcome} stream={int(bool(body.get('stream')))} "
                f"session={session} {time.monotonic() - started:.2f}s{self._said}"
            )
        except (ConnectionError, TimeoutError):
            self._log(f"POST {route} client hung up {time.monotonic() - started:.2f}s")
            self.close_connection = True
        except Exception as exc:  # never a request left without an answer
            self._log(f"POST {route} failed in the bridge: {type(exc).__name__}")
            self.close_connection = True
            if not self._answered:
                with contextlib.suppress(OSError):
                    self._error(500, f"the bridge failed on this request ({type(exc).__name__})")
        finally:
            self.server.request_finished()

    # -- /v1/messages -------------------------------------------------------------------

    def _messages(self, body: dict[str, Any]) -> str:
        """Answer one Messages request; what happened, for the log line."""
        config = self.server.slot_config()
        if config is None:
            self._error(500, "the bridge's slot has no config: start the agent again through rlx")
            return "500 no config"
        key = slot_files.read_key(config.key_path)
        if key is None:
            words = (
                "the Amazon Ergo slot's Bedrock key file is missing or does not hold one key: "
                + converse.REKEY
            )
            self._remember(400, words)
            self._error(400, words, retry=False, kind="invalid_request_error")
            return "400 no key"
        self._keep_secret(key)
        try:
            endpoint = upstream.endpoint_in_use(config.region)
            translated = converse.request(body)
        except (converse.Refused, upstream.EndpointRefused) as exc:
            self._error(400, str(exc))
            return "400 refused"
        except (TypeError, AttributeError, KeyError, ValueError, RecursionError) as exc:
            self._error(400, "the request body is not a Messages API request")
            return f"400 not a Messages request ({type(exc).__name__})"
        model = str(body.get("model") or config.profile)
        call = _Call(endpoint, converse.path(config.profile, stream=bool(body.get("stream"))), key)
        if not body.get("stream"):
            return self._whole(call, translated, model)
        return self._streamed(call, translated, model, body)

    def _failed(
        self, status: int, headers: dict[str, str], raw: bytes, *, in_stream: bool = False
    ) -> converse.Mapped:
        mapped = converse.upstream_error(
            status, headers, raw, in_stream=in_stream, secrets=self._secrets
        )
        self._remember(mapped.status, mapped.words)
        return mapped

    def _send_failed(self, mapped: converse.Mapped, request_id: str | None) -> None:
        self._error(
            mapped.status,
            mapped.words,
            retry=mapped.retry,
            retry_after=mapped.retry_after,
            kind=mapped.kind,
            request_id=request_id,
        )

    def _whole(self, call: _Call, translated: converse.Translated, model: str) -> str:
        try:
            response = upstream.post(call.endpoint, call.path, translated.body, call.key)
        except upstream.UpstreamUnreachable as exc:
            self._remember(502, str(exc))
            self._error(502, str(exc))
            return "502 unreachable"
        request_id = response.headers.get("x-amzn-requestid")
        try:
            raw = response.read()
        except upstream.UpstreamBroken as exc:
            if response.status < 400:
                self._remember(502, str(exc))
                self._error(502, str(exc))
                return "502 broken answer"
            raw = b""  # an error status whose body broke off: said by its status alone
        if response.status >= 400:
            mapped = self._failed(response.status, response.headers, raw)
            self._send_failed(mapped, request_id)
            return f"{mapped.status} upstream={response.status}"
        try:
            reply: Any = json.loads(raw)
            message = converse.message(
                reply if isinstance(reply, dict) else {}, model, translated.names, request_id
            )
        except ValueError:
            self._error(502, "Amazon Bedrock's answer was not JSON")
            return "502 not json"
        except converse.Failed as failed:
            self._remember(failed.status, failed.words)
            self._error(failed.status, failed.words, kind=failed.kind, request_id=request_id)
            return f"{failed.status} {failed.kind}"
        self.server.remember_ok()
        self._send_json(200, message)
        return f"200 upstream={response.status}"

    # Streamed: one worker thread opens the request and reads its frames into a queue; this
    # thread writes, and pings when nothing has gone out for PING_EVERY_S.

    def _streamed(
        self, call: _Call, translated: converse.Translated, model: str, body: dict[str, Any]
    ) -> str:
        inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        cancel = upstream.Cancel()
        worker = threading.Thread(
            target=_pump_upstream,
            args=(call, translated.body, inbox, cancel),
            daemon=True,
            name="bedrock-bridge-upstream",
        )
        stats = _Stats(last_upstream=time.monotonic())
        worker.start()
        estimate = _Usage(input_tokens=estimate_tokens(body))
        translator: converse.StreamTranslator | None = None
        try:
            kind, item = self._awaited(inbox, worker, HEADERS_GRACE_S)
            if kind == "unreachable":
                self._remember(502, str(item))
                self._error(502, str(item))
                return "502 unreachable"
            if kind == "failed":
                status, headers, raw = item
                mapped = self._failed(status, headers, raw)
                self._send_failed(mapped, headers.get("x-amzn-requestid"))
                return f"{mapped.status} upstream={status}"
            if kind == "broken":
                words = "Amazon Bedrock's answer broke off before it began"
                self._remember(502, words)
                self._error(502, words)
                return "502 broken before the stream"
            request_id = item.get("x-amzn-requestid") if kind == "opened" else None
            translator = converse.StreamTranslator(
                model, translated.names, request_id, secrets=tuple(self._secrets)
            )
            self._begin_stream(request_id)
            last_out = time.monotonic()
            self._write(translator.message_start(estimate))
            while True:
                if kind not in ("quiet", "opened"):
                    stats.heard()
                elif kind == "quiet":
                    stats.pings += 1
                try:
                    wrote, outcome = self._step(translator, kind, item)
                except (ConnectionError, TimeoutError):
                    raise
                except Exception as exc:  # a failure of the bridge's own, in the stream
                    words = f"the bridge failed in this stream ({type(exc).__name__})"
                    self._write(translator.out.stream_error(500, words, "api_error"))
                    return f"500 in stream ({type(exc).__name__})"
                if wrote:
                    last_out = time.monotonic()
                if outcome is not None:
                    return outcome
                wait = max(0.0, PING_EVERY_S - (time.monotonic() - last_out))
                kind, item = self._awaited(inbox, worker, wait)
        finally:
            cancel.cut()  # Bedrock's request ends at once: Claude Code hung up, or it is done
            worker.join(WORKER_JOIN_S)  # and so does the thread reading it
            if translator is not None:
                self._said = (
                    f" pings={stats.pings} gap={stats.longest_gap:.1f}s {translator.described()}"
                )
                self._end_stream()

    def _awaited(
        self, inbox: queue.Queue[tuple[str, Any]], worker: threading.Thread, wait: float
    ) -> tuple[str, Any]:
        """The worker's next word within ``wait`` (:func:`_next`), looking every
        :data:`HANGUP_CHECK_S` whether Claude Code hung up meanwhile: then
        :class:`ConnectionResetError`, and the caller's ``finally`` cuts Bedrock's request."""
        deadline = time.monotonic() + wait
        while True:
            left = max(0.0, deadline - time.monotonic())
            kind, item = _next(inbox, worker, min(HANGUP_CHECK_S, left))
            if kind != "quiet" or time.monotonic() >= deadline:
                return kind, item
            if self._client_left():
                raise ConnectionResetError("Claude Code hung up")

    def _client_left(self) -> bool:
        """Whether Claude Code closed its end: its socket reads as ended. Bytes waiting (a next
        request) are not a hang-up and are left where they are."""
        sock: socket.socket = self.connection
        try:
            import select

            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                return False
            waiting: bytes = sock.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True
        return not waiting

    def _step(
        self, translator: converse.StreamTranslator, kind: str, item: Any
    ) -> tuple[bool, str | None]:
        """One thing from the upstream worker, written: (whether bytes went out, the outcome
        when the stream is over)."""
        if kind == "quiet":
            return self._write([PING]), None
        if kind == "opened":
            return False, None
        if kind == "unreachable":
            self._remember(502, str(item))
            return self._write(
                translator.out.stream_error(502, str(item), "api_error")
            ), "502 in stream"
        if kind == "failed":
            status, headers, raw = item
            mapped = self._failed(status, headers, raw, in_stream=True)
            events = translator.out.stream_error(mapped.status, mapped.words, mapped.error_type)
            return self._write(events), f"{mapped.status} upstream={status} (in stream)"
        if kind == "broken":
            words = "ModelStreamErrorException: Amazon Bedrock's stream broke off"
            self._remember(502, words)
            return self._write(
                translator.out.stream_error(502, words, "api_error")
            ), "502 broken stream"
        if kind == "event":
            try:
                wrote = self._write(translator.feed_event(item))
            except converse.Failed as failed:
                self._remember(failed.status, failed.words)
                if translator.text_tool_calls:
                    self._log("Ergo wrote a tool call as text: the turn was ended")
                return self._write(translator.fail_stream(failed)), f"{failed.status} {failed.kind}"
            if translator.out.stopped:
                self.server.remember_ok()
                return wrote, f"200 stop={translator.stop}"
            return wrote, None
        # "end": Bedrock's body is over
        wrote = self._write(translator.finish_stream())
        if translator.stop is not None:
            self.server.remember_ok()
        return wrote, f"200 stop={translator.stop}"

    def _begin_stream(self, request_id: str | None) -> None:
        self._answered = True
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        if request_id:
            self._header("request-id", request_id)
        self.end_headers()

    def _write(self, events: Iterable[Event]) -> bool:
        data = self._clean(sse(events))
        if data:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        return bool(data)

    def _end_stream(self) -> None:
        try:
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True


@dataclass(frozen=True)
class _Call:
    endpoint: str
    path: str
    key: str


def _next(
    inbox: queue.Queue[tuple[str, Any]], worker: threading.Thread, wait: float
) -> tuple[str, Any]:
    """The worker's next word within ``wait`` seconds; ``quiet`` when it said nothing, and
    ``broken`` when it has ended without its last word (it never should: the stream must not
    wait on a worker that is gone)."""
    try:
        return inbox.get(timeout=wait)
    except queue.Empty:
        if not worker.is_alive() and inbox.empty():
            return "broken", None
        return "quiet", None


def _pump_upstream(
    call: _Call,
    body: dict[str, Any],
    inbox: queue.Queue[tuple[str, Any]],
    cancel: upstream.Cancel,
) -> None:
    """Open the ConverseStream and put what comes into ``inbox``: ``opened`` (its headers) and
    each ``event``, then always one last word, whatever happens: ``unreachable``, ``failed``
    (an error status, its body), ``end``, or ``broken`` (a frame that is no frame, a body cut
    off mid-way, the connection shut under the read, any failure here)."""
    last: tuple[str, Any] = ("broken", None)
    response: upstream.Response | None = None
    try:
        try:
            response = upstream.post(
                call.endpoint,
                call.path,
                body,
                call.key,
                accept="application/vnd.amazon.eventstream",
                cancel=cancel,
            )
        except upstream.UpstreamUnreachable as exc:
            last = ("unreachable", str(exc))
            return
        if cancel.is_cut():
            return  # Claude Code hung up while Bedrock's head came
        if response.status >= 400:
            try:
                raw = response.read()
            except upstream.UpstreamBroken:
                raw = b""  # said by its status alone
            last = ("failed", (response.status, response.headers, raw))
            return
        inbox.put(("opened", response.headers))
        for message in eventstream.messages(response.raw.read):
            inbox.put(("event", message))
        last = ("end", None)
    except Exception:
        last = ("broken", None)
    finally:
        if response is not None:
            with contextlib.suppress(Exception):
                response.close()
        inbox.put(last)


# --- the process -------------------------------------------------------------------------


def _ports(preferred: int | None) -> list[int]:
    picks = [preferred] if preferred else []
    picks += [random.randrange(*PORT_RANGE) for _ in range(PORT_TRIES)]
    return [*picks, 0]


def bind_slot(config_dir: Path) -> BridgeServer:
    """A server for the slot on the port its last bridge had, if free; else a new one."""
    state = slot_files.read_state(config_dir)
    last: OSError | None = None
    for port in _ports(state.port if state is not None else None):
        try:
            return BridgeServer(config_dir, port)
        except OSError as exc:
            last = exc
    raise last or OSError("no port to listen on")


def _watch_slot(server: BridgeServer, idle_seconds: float) -> None:
    """Every few seconds: end the bridge when its slot is forgotten, or idle with no Claude
    Code session of the slot running. A look that fails is logged by kind and tried again:
    the watcher never ends before the bridge does."""
    every = max(0.01, min(WATCH_EVERY_S, idle_seconds / 4))
    kept = False
    while not server.ended.wait(every):
        try:
            kept = _look(server, idle_seconds, kept)
        except Exception as exc:
            server.bridge_log(f"the slot watcher's look failed ({type(exc).__name__}); again soon")


def _look(server: BridgeServer, idle_seconds: float, kept: bool) -> bool:
    """One look of :func:`_watch_slot`; whether the idle bridge is being kept for a session."""
    if server.slot_config() is None:
        server.bridge_log("the slot's bridge config is gone: ending")
        server.end_bridge()
        return kept
    if server.idle_for() < idle_seconds:
        return False
    running = sessions_running(server.config_dir)
    if not running:
        server.bridge_log(f"idle for {idle_seconds:.0f}s: ending")
        server.end_bridge()
    elif not kept:
        server.bridge_log(
            f"idle for {idle_seconds:.0f}s, but {len(running)} Claude Code session(s) "
            "of the slot run: keeping the port their settings name"
        )
        return True
    return kept


def serve_slot(config_dir: Path) -> int:
    """Run the slot's bridge until it ends; the process's exit status."""
    config = slot_files.read_config(config_dir)
    if config is None or slot_files.read_token(config_dir) is None:
        slot_files.log_line(config_dir, "start refused: no config or no token in the slot")
        return 2
    server = bind_slot(config_dir)
    me = procs.inspect(os.getpid())
    slot_files.write_state(
        config_dir,
        slot_files.State(
            pid=os.getpid(),
            port=server.port,
            started_at=time.time(),
            version=__version__,
            proc_start=me.started if me is not None else "",
        ),
    )
    server.bridge_log(f"listening on {HOST}:{server.port} for {config.profile} in {config.region}")
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: server.end_bridge())
    watcher = threading.Thread(target=_watch_slot, args=(server, config.idle_seconds), daemon=True)
    watcher.start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.ended.set()
        server.server_close()
        state = slot_files.read_state(config_dir)
        if state is not None and state.pid == os.getpid():
            slot_files.write_state(config_dir, replace(state, pid=0))
        server.bridge_log("ended")
    return 0
