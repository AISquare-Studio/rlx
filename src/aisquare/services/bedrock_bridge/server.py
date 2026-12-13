"""The bridge process: a Messages endpoint on 127.0.0.1 that answers through Bedrock Converse.

**What it answers** (every route but ``HEAD`` asks for the slot's local token, in
:data:`API_KEY_HEADER` or ``Authorization: Bearer``, as Claude Code sends its ``apiKeyHelper``'s
output; anything else gets 401):

- ``POST /v1/messages``: streamed (server-sent events) or not, through ConverseStream or
  Converse (``converse``).
- ``POST /v1/messages/count_tokens``: 404, which Claude Code takes as a gateway without
  one and counts with its own estimate (Bedrock counts no tokens for Ergo).
- ``HEAD`` (Claude Code's warming probe, ``/api/hello``): 200, empty, no token needed.
- ``GET /_bridge/health`` and ``POST /_bridge/stop``: for ``lifecycle``.
- Anything else: 404 in the Messages API's words.

**Streaming.** A streamed reply waits for Bedrock's status (at most :data:`HEADERS_GRACE_S`),
so an error before the stream keeps its own status: Claude Code retries a 429 or a 529 as
such. Then ``message_start`` goes at once, with an estimate of the prompt's size, and every
event is written as it comes. Ergo can think for 15 to 25 seconds before its first word and
then send its reasoning at once, so a ``ping`` goes whenever nothing has gone out for
:data:`PING_EVERY_S`: Claude Code's idle watchdog would otherwise end the stream.

**Where it listens.** 127.0.0.1 alone, on the port the slot's last bridge had when it is
free (so the base URL in the slot's settings stays right), else another.

**When it ends.** After its config's ``idle_seconds`` without a request, when its slot's
config is gone (the slot was removed), on ``/_bridge/stop``, or on SIGTERM.
"""

from __future__ import annotations

import hmac
import json
import os
import queue
import random
import signal
import socket
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Final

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

WATCH_EVERY_S: Final = 5.0
"""How often the bridge looks whether it is idle or its slot is gone."""
HEADERS_GRACE_S: Final = 5.0
PING_EVERY_S: Final = 10.0
MAX_BODY_BYTES: Final = 64 * 1024 * 1024
API_KEY_HEADER: Final = "X-Api-Key"
"""Where Claude Code sends its key helper's output, besides ``Authorization: Bearer``, as its
settings docs spell the header (HTTP names are read without case)."""
HEALTH: Final = "/_bridge/health"
STOP: Final = "/_bridge/stop"


class BridgeServer(ThreadingHTTPServer):
    """One slot's bridge: its config, its token, and what it last did."""

    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"
    """POSIX: rebind the slot's port while old connections linger in TIME_WAIT. Windows'
    SO_REUSEADDR would let another socket bind the same port, so it gets
    SO_EXCLUSIVEADDRUSE instead (:meth:`server_bind`)."""

    def __init__(self, config_dir: Path, port: int) -> None:
        self.config_dir = config_dir
        self.lock = threading.Lock()
        self.last_activity = time.monotonic()
        self.inflight = 0
        self.ended = threading.Event()
        self._config_signature: tuple[int, int] | None = None
        self._config: slot_files.Config | None = None
        super().__init__((HOST, port), Handler)

    def server_bind(self) -> None:
        if sys.platform == "win32":
            exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
            if exclusive is not None:
                self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        super().server_bind()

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
        """What no log line, state or error may hold: the token and the slot's key."""
        config = self.slot_config()
        key = slot_files.read_key(config.key_path) if config is not None else None
        return [self.local_token(), key]

    def bridge_log(self, line: str) -> None:
        slot_files.log_line(self.config_dir, slot_files.redacted(line, self.known_secrets()))

    def remember_error(self, status: int, words: str) -> None:
        """Keep Bedrock's last error in the state file, for the doctor's row."""
        state = slot_files.read_state(self.config_dir)
        if state is None or state.pid != os.getpid():
            return
        said = slot_files.redacted(f"{status}: {words}", self.known_secrets())[:300]
        slot_files.write_state(
            self.config_dir, replace(state, last_error=said, last_error_at=time.time())
        )

    def remember_ok(self) -> None:
        state = slot_files.read_state(self.config_dir)
        if state is None or state.pid != os.getpid() or state.last_error_at is None:
            return
        if state.last_ok_at is not None and state.last_ok_at >= state.last_error_at:
            return
        slot_files.write_state(self.config_dir, replace(state, last_ok_at=time.time()))

    # -- activity -----------------------------------------------------------------------

    def request_began(self) -> None:
        with self.lock:
            self.inflight += 1
            self.last_activity = time.monotonic()

    def request_finished(self) -> None:
        with self.lock:
            self.inflight -= 1
            self.last_activity = time.monotonic()

    def idle_for(self) -> float:
        with self.lock:
            return 0.0 if self.inflight else time.monotonic() - self.last_activity

    def end_bridge(self) -> None:
        """Stop serving, from any thread but the serving one."""
        if not self.ended.is_set():
            self.ended.set()
            threading.Thread(target=self.shutdown, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    protocol_version = "HTTP/1.1"
    server_version = "rlx-bedrock-bridge"
    sys_version = ""

    def log_message(self, format: str, *args: object) -> None:
        pass  # the bridge logs its own lines (BridgeServer.log), never a header

    # -- plumbing -----------------------------------------------------------------------

    def _route(self) -> str:
        return self.path.split("?", 1)[0].rstrip("/") or "/"

    def _send_json(self, status: int, data: dict[str, Any], *, retry: bool | None = None) -> None:
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        if retry is not None:
            self.send_header("x-should-retry", "true" if retry else "false")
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
        should retry (by the status unless ``retry`` says), with no key or token in it."""
        said = slot_files.redacted(words, self.server.known_secrets())
        found = error_body(status, said)
        if kind is not None:
            found["error"]["type"] = kind
        if request_id:
            found["request_id"] = request_id
        body = json.dumps(found, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        again = status in RETRIED if retry is None else retry
        self.send_header("x-should-retry", "true" if again else "false")
        if retry_after and again:
            self.send_header("retry-after", retry_after)
        if request_id:
            self.send_header("request-id", request_id)
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        expected = self.server.local_token()
        if expected is None:
            return False
        offered = self.headers.get(API_KEY_HEADER) or ""
        bearer = self.headers.get("authorization") or ""
        if not offered and bearer.lower().startswith("bearer "):
            offered = bearer[7:].strip()
        return bool(offered) and hmac.compare_digest(offered.encode(), expected.encode())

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
            self.server.bridge_log(f"{self.command} {self._route()} 401 no or wrong local token")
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
        except ValueError:
            self._error(400, "the request body is not JSON")
            return None
        if not isinstance(found, dict):
            self._error(400, "the request body is not a JSON object")
            return None
        return found

    # -- routes -------------------------------------------------------------------------

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("content-length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        if self._refused():
            return
        route = self._route()
        if route == HEALTH:
            self._send_json(
                200,
                {
                    "ok": True,
                    "pid": os.getpid(),
                    "port": self.server.port,
                    "slot": str(self.server.config_dir),
                    "version": __version__,
                },
            )
            return
        self._error(404, f"the bridge has no {route}")

    def do_POST(self) -> None:
        if self._refused():
            return
        route = self._route()
        if route == STOP:
            self._send_json(200, {"ok": True})
            self.server.bridge_log("stop asked")
            self.server.end_bridge()
            return
        self.server.request_began()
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
            self.server.bridge_log(
                f"POST {route} {outcome} stream={int(bool(body.get('stream')))} "
                f"session={session} {time.monotonic() - started:.2f}s"
            )
        except (BrokenPipeError, ConnectionResetError):
            self.server.bridge_log(f"POST {route} client hung up {time.monotonic() - started:.2f}s")
            self.close_connection = True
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
            self.server.remember_error(401, words)
            self._error(401, words, retry=False)
            return "401 no key"
        try:
            endpoint = upstream.checked_endpoint(config.endpoint, config.region)
            translated = converse.request(body)
        except (converse.Refused, upstream.EndpointRefused) as exc:
            self._error(400, str(exc))
            return "400 refused"
        model = str(body.get("model") or config.profile)
        call = _Call(endpoint, converse.path(config.profile, stream=bool(body.get("stream"))), key)
        if not body.get("stream"):
            return self._whole(call, translated, model)
        return self._streamed(call, translated, model, body)

    def _failed(self, status: int, headers: dict[str, str], raw: bytes) -> converse.Mapped:
        mapped = converse.upstream_error(status, headers, raw)
        self.server.remember_error(mapped.status, mapped.words)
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
            self.server.remember_error(502, str(exc))
            self._error(502, str(exc))
            return "502 unreachable"
        raw = response.read()
        request_id = response.headers.get("x-amzn-requestid")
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
            self.server.remember_error(failed.status, failed.words)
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
        opened: list[upstream.Response] = []
        worker = threading.Thread(
            target=_pump_upstream,
            args=(call, translated.body, inbox, opened),
            daemon=True,
            name="bedrock-bridge-upstream",
        )
        worker.start()
        estimate = _Usage(input_tokens=estimate_tokens(body))
        began = False
        try:
            try:
                kind, item = inbox.get(timeout=HEADERS_GRACE_S)
            except queue.Empty:
                kind, item = "quiet", None
            if kind == "unreachable":
                self.server.remember_error(502, str(item))
                self._error(502, str(item))
                return "502 unreachable"
            if kind == "failed":
                status, headers, raw = item
                mapped = self._failed(status, headers, raw)
                self._send_failed(mapped, headers.get("x-amzn-requestid"))
                return f"{mapped.status} upstream={status}"
            request_id = item.get("x-amzn-requestid") if kind == "opened" else None
            translator = converse.StreamTranslator(model, translated.names, request_id)
            self._begin_stream(request_id)
            began = True
            last_out = time.monotonic()
            self._write(translator.message_start(estimate))
            while True:
                wrote, outcome = self._step(translator, kind, item)
                if wrote:
                    last_out = time.monotonic()
                if outcome is not None:
                    return outcome
                try:
                    wait = max(0.0, PING_EVERY_S - (time.monotonic() - last_out))
                    kind, item = inbox.get(timeout=wait)
                except queue.Empty:
                    kind, item = "quiet", None
        finally:
            for response in opened:
                response.close()
            if began:
                self._end_stream()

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
            self.server.remember_error(502, str(item))
            return self._write(
                translator.out.stream_error(502, str(item), "api_error")
            ), "502 in stream"
        if kind == "failed":
            status, headers, raw = item
            mapped = self._failed(status, headers, raw)
            events = translator.out.stream_error(mapped.status, mapped.words, mapped.error_type)
            return self._write(events), f"{mapped.status} upstream={status} (in stream)"
        if kind == "broken":
            words = "ModelStreamErrorException: Amazon Bedrock's stream broke off"
            self.server.remember_error(502, words)
            return self._write(
                translator.out.stream_error(502, words, "api_error")
            ), "502 broken stream"
        if kind == "event":
            try:
                wrote = self._write(translator.feed_event(item))
            except converse.Failed as failed:
                self.server.remember_error(failed.status, failed.words)
                if translator.text_tool_calls:
                    self.server.bridge_log("Ergo wrote a tool call as text: the turn was ended")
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
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("transfer-encoding", "chunked")
        if request_id:
            self.send_header("request-id", request_id)
        self.end_headers()

    def _write(self, events: Iterable[Event]) -> bool:
        data = sse(events)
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


def _pump_upstream(
    call: _Call,
    body: dict[str, Any],
    inbox: queue.Queue[tuple[str, Any]],
    opened: list[upstream.Response],
) -> None:
    """Open the ConverseStream and put what comes into ``inbox``: ``unreachable``, or
    ``failed`` (an error status), or ``opened`` (its headers), each ``event``, then ``end`` or
    ``broken``."""
    try:
        response = upstream.post(
            call.endpoint, call.path, body, call.key, accept="application/vnd.amazon.eventstream"
        )
    except upstream.UpstreamUnreachable as exc:
        inbox.put(("unreachable", str(exc)))
        return
    opened.append(response)
    if response.status >= 400:
        inbox.put(("failed", (response.status, response.headers, response.read())))
        return
    inbox.put(("opened", response.headers))
    try:
        for message in eventstream.messages(response.raw.read):
            inbox.put(("event", message))
    except (OSError, ValueError, AttributeError):
        # A frame that is broken, or the connection closed under the read: by the handler
        # when Claude Code hung up, or by Bedrock.
        inbox.put(("broken", None))
        return
    inbox.put(("end", None))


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
    every = max(0.01, min(WATCH_EVERY_S, idle_seconds / 4))
    while not server.ended.wait(every):
        if server.slot_config() is None:
            server.bridge_log("the slot's bridge config is gone: ending")
            server.end_bridge()
        elif server.idle_for() >= idle_seconds:
            server.bridge_log(f"idle for {idle_seconds:.0f}s: ending")
            server.end_bridge()


def serve_slot(config_dir: Path) -> int:
    """Run the slot's bridge until it ends; the process's exit status."""
    config = slot_files.read_config(config_dir)
    if config is None or slot_files.read_token(config_dir) is None:
        slot_files.log_line(config_dir, "start refused: no config or no token in the slot")
        return 2
    server = bind_slot(config_dir)
    slot_files.write_state(
        config_dir,
        slot_files.State(
            pid=os.getpid(), port=server.port, started_at=time.time(), version=__version__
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
