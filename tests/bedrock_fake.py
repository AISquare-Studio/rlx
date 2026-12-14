"""A fake Amazon Bedrock on loopback: Converse and ConverseStream, replaying recorded replies.

The bridge's tests point the bridge at it with ``upstream.TEST_ENDPOINT_ENV``, honoured only
inside a pytest run; no test reaches AWS. It answers ``POST /model/<profile>/converse`` with
JSON and ``/converse-stream`` in AWS's binary event-stream framing (``eventstream.encode``),
the same frames Bedrock sends, so the bridge's decoder is what is tested.

A reply is a :class:`Reply`: a status, and either a whole Converse answer or a list of
stream events (``(event type, payload)``), optionally ended by an exception inside the
stream, or held until the test releases it (to see the bridge's pings). A stream goes in
chunked transfer as Bedrock's does, unless ``chunked=False`` (then it ends with the
connection); a whole answer goes chunked with ``chunked=True``. A body can be cut off mid-way
(``cut``: the connection closes inside a chunk), come late (``delay``), or stall after some
events until the bridge hangs up (``stall_after``; :attr:`FakeBedrock.hung_up` says when).
Every answer has its own ``x-amzn-requestid``, as Bedrock's do, unless a test names one. The
replies come from :data:`FIXTURES` (``tests/fixtures/bedrock_converse/*.json``, in Bedrock's
documented wire shapes) or from a function of the request (:attr:`FakeBedrock.answer`), as
the native test scripts a tool-using turn.

Every request is kept (:attr:`FakeBedrock.received`) with its path, its ``Authorization``
header and its JSON body, so a test asserts what the bridge sent.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from aisquare.services.bedrock_bridge import eventstream

FIXTURES = Path(__file__).parent / "fixtures" / "bedrock_converse"
FAKE_KEY = "ABSKQmVkcm9ja0FQSUtleS1uYXRpdmUtZml4dHVyZS1ub3QtYS1rZXk="
"""Not a key: what a test's slot key file holds, shaped as a Bedrock API key is (``ABSK…``),
sent only to this fake."""


@dataclass
class Reply:
    status: int = 200
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    whole: dict[str, Any] | None = None
    exception: tuple[str, dict[str, Any]] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    hold: threading.Event | None = None
    request_id: str | None = None
    """Bedrock's ``x-amzn-requestid``, sent with every answer as Bedrock does; a new one for
    each answer when ``None``, so Claude Code never takes two turns for one message."""
    chunked: bool | None = None
    """Chunked transfer: a stream's default, as Bedrock sends one; a whole answer's only when
    ``True``."""
    cut: bool = False
    delay: float = 0.0
    stall_after: int | None = None


@dataclass
class Received:
    path: str
    authorization: str
    body: dict[str, Any]

    @property
    def stream(self) -> bool:
        return self.path.endswith("/converse-stream")

    @property
    def profile(self) -> str:
        return unquote(self.path.split("/")[2])


def load(name: str) -> Reply:
    """A recorded reply from :data:`FIXTURES`: ``{"stream": [{"event", "payload"}…]}`` or
    ``{"converse": {…}}``, with an optional ``"exception"``."""
    found = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    events = [(str(item["event"]), dict(item["payload"])) for item in found.get("stream", [])]
    exception = found.get("exception")
    return Reply(
        events=events,
        whole=found.get("converse"),
        exception=(str(exception["type"]), dict(exception["payload"])) if exception else None,
    )


def stream_reply(
    *,
    thinking: str | None = "Thinking it over.",
    signature: str = "c2lnLW5hdGl2ZS1maXh0dXJl",
    text: str | None = None,
    tools: list[tuple[str, str, dict[str, Any]]] | None = None,
    stop: str | None = None,
    usage: dict[str, int] | None = None,
    pieces: int = 3,
) -> Reply:
    """A ConverseStream reply as Bedrock sends one: reasoning (text, then its signature), text,
    then each tool call ``(id, name, input)`` with its input split into ``pieces`` deltas, the
    stop and the usage."""
    events: list[tuple[str, dict[str, Any]]] = [("messageStart", {"role": "assistant"})]
    index = 0
    if thinking is not None:
        events.append(
            ("contentBlockDelta", _delta(index, {"reasoningContent": {"text": thinking}}))
        )
        events.append(
            ("contentBlockDelta", _delta(index, {"reasoningContent": {"signature": signature}}))
        )
        events.append(("contentBlockStop", {"contentBlockIndex": index}))
        index += 1
    if text is not None:
        half = max(1, len(text) // 2)
        for part in (text[:half], text[half:]):
            if part:
                events.append(("contentBlockDelta", _delta(index, {"text": part})))
        events.append(("contentBlockStop", {"contentBlockIndex": index}))
        index += 1
    for tool_id, name, arguments in tools or []:
        events.append(
            (
                "contentBlockStart",
                {
                    "contentBlockIndex": index,
                    "start": {"toolUse": {"toolUseId": tool_id, "name": name}},
                },
            )
        )
        raw = json.dumps(arguments)
        size = max(1, -(-len(raw) // pieces))
        for at in range(0, len(raw), size):
            events.append(
                ("contentBlockDelta", _delta(index, {"toolUse": {"input": raw[at : at + size]}}))
            )
        events.append(("contentBlockStop", {"contentBlockIndex": index}))
        index += 1
    events.append(("messageStop", {"stopReason": stop or ("tool_use" if tools else "end_turn")}))
    events.append(
        (
            "metadata",
            {
                "usage": usage
                or {
                    "inputTokens": 1200,
                    "outputTokens": 40,
                    "totalTokens": 1240,
                    "cacheReadInputTokens": 0,
                    "cacheWriteInputTokens": 0,
                },
                "metrics": {"latencyMs": 321},
            },
        )
    )
    return Reply(events=events)


def _delta(index: int, delta: dict[str, Any]) -> dict[str, Any]:
    return {"contentBlockIndex": index, "delta": delta, "p": "abcdefghij"}


def frame(event_type: str, payload: dict[str, Any]) -> bytes:
    return eventstream.encode(
        {":event-type": event_type, ":content-type": "application/json", ":message-type": "event"},
        json.dumps(payload).encode("utf-8"),
    )


def exception_frame(kind: str, payload: dict[str, Any]) -> bytes:
    return eventstream.encode(
        {
            ":exception-type": kind,
            ":content-type": "application/json",
            ":message-type": "exception",
        },
        json.dumps(payload).encode("utf-8"),
    )


class FakeBedrock(ThreadingHTTPServer):
    """Bedrock on loopback. It answers at most :data:`MAX_HANDLERS` requests at once and closes
    the next unanswered (``turned_away``); it never opens a connection of its own."""

    daemon_threads = True
    MAX_HANDLERS = 32

    def __init__(self, answer: Callable[[Received], Reply] | list[Reply] | None = None) -> None:
        self.turned_away = 0
        self._handlers = threading.BoundedSemaphore(self.MAX_HANDLERS)
        super().__init__(("127.0.0.1", 0), _Handler)
        self.received: list[Received] = []
        self.lock = threading.Lock()
        self.queue: list[Reply] = answer if isinstance(answer, list) else []
        self.answer: Callable[[Received], Reply] | None = answer if callable(answer) else None
        self.thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
        self.answered = 0
        self.request_ids: list[str] = []
        """Each answer's ``x-amzn-requestid``, in order."""
        self.hung_up = threading.Event()
        """Set when the bridge closed a stalled request's connection (``Reply.stall_after``)."""

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._handlers.acquire(blocking=False):
            self.turned_away += 1
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._handlers.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._handlers.release()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def __enter__(self) -> FakeBedrock:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
        self.thread.join(timeout=5)
        self.server_close()

    def request_id(self, reply: Reply) -> str:
        with self.lock:
            self.answered += 1
            found = reply.request_id or f"fa4e0000-0000-4000-8000-{self.answered:012d}"
            self.request_ids.append(found)
            return found

    def next_reply(self, received: Received) -> Reply:
        with self.lock:
            self.received.append(received)
            if self.answer is not None:
                return self.answer(received)
            if self.queue:
                return self.queue.pop(0)
        return stream_reply(text="fake Bedrock has nothing scripted")


class _Handler(BaseHTTPRequestHandler):
    server: FakeBedrock
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        received = Received(
            self.path, self.headers.get("authorization") or "", json.loads(raw or b"{}")
        )
        reply = self.server.next_reply(received)
        request_id = self.server.request_id(reply)
        if reply.delay:
            time.sleep(reply.delay)
        if reply.status >= 400:
            body = json.dumps(reply.error or {"message": "fake Bedrock error"}).encode()
            self._whole(reply, reply.status, body, request_id)
            return
        if not received.stream:
            self._whole(reply, 200, json.dumps(reply.whole or {}).encode(), request_id)
            return
        self.send_response(200)
        self.send_header("content-type", "application/vnd.amazon.eventstream")
        self.send_header("x-amzn-requestid", request_id)
        chunked = reply.chunked is not False
        if chunked:
            self.send_header("transfer-encoding", "chunked")
        else:
            self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.flush()
        if reply.hold is not None:
            reply.hold.wait(timeout=60)
        frames = [frame(event_type, payload) for event_type, payload in reply.events]
        if reply.exception is not None:
            frames.append(exception_frame(*reply.exception))
        try:
            for at, data in enumerate(frames):
                if reply.stall_after is not None and at == reply.stall_after:
                    self._stall()
                    return
                self._send(data, chunked=chunked)
            if reply.cut:
                self._cut(frames[-1] if frames else b"partial frame")
                return
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            pass  # the bridge hung up

    def _whole(self, reply: Reply, status: int, body: bytes, request_id: str) -> None:
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("x-amzn-requestid", request_id)
        for name, value in reply.headers.items():
            self.send_header(name, value)
        if not (reply.chunked is True or reply.cut):
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        if reply.cut:
            self._cut(body)
            return
        self._send(body, chunked=True)
        self.wfile.write(b"0\r\n\r\n")

    def _send(self, data: bytes, *, chunked: bool) -> None:
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
        self.wfile.flush()

    def _cut(self, data: bytes) -> None:
        """A chunk that says its size, half of it, and the connection closed: a body cut off."""
        self.close_connection = True
        self.wfile.write(b"%x\r\n%s" % (len(data), data[: len(data) // 2]))
        self.wfile.flush()
        self.connection.shutdown(socket.SHUT_RDWR)

    def _stall(self) -> None:
        """Send nothing more, and wait for the bridge to close the connection."""
        self.close_connection = True
        self.connection.settimeout(0.1)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                if not self.connection.recv(1):
                    break
            except TimeoutError:
                continue
            except OSError:
                break
        self.server.hung_up.set()


THREADS_LEFT_AT_MOST = 25
"""How many more threads than it found a bridge test may leave once its teardown settled:
the bridge's and the fakes' handler threads end as their clients' sockets close. A listener
that relays to itself, or a thread a retry starts and never joins, leaves thousands."""
THREAD_LIMIT = 200
"""No bridge test runs more threads than this at once: one more is refused where it starts."""


def threads_given_back(wait_s: float = 15.0) -> Iterator[None]:
    """For each bridge test module's autouse fixture. While the test runs, a thread that
    would make more than :data:`THREAD_LIMIT` is refused where it starts (RuntimeError), so a
    runaway stops at once instead of taking the machine with it, and the test fails. At
    teardown the test must have given back what it started."""
    before = threading.active_count()
    start, refused = threading.Thread.start, []

    def guarded(thread: threading.Thread) -> None:
        running = threading.active_count()
        if running >= THREAD_LIMIT:
            refused.append(running)
            raise RuntimeError(f"bridge test thread guard: {running} threads already run")
        start(thread)

    threading.Thread.start = guarded  # type: ignore[method-assign, assignment]
    try:
        yield
    finally:
        threading.Thread.start = start  # type: ignore[method-assign]
    assert not refused, f"the test went past {THREAD_LIMIT} threads ({len(refused)} refused)"
    deadline = time.monotonic() + wait_s
    while threading.active_count() > before + THREADS_LEFT_AT_MOST:
        if time.monotonic() > deadline:
            raise AssertionError(
                f"the test left {threading.active_count() - before} threads running"
            )
        time.sleep(0.05)
