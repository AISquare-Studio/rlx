"""A fake Amazon Bedrock on loopback: Converse and ConverseStream, replaying recorded replies.

The bridge's tests point a slot's endpoint at it (``lifecycle.endpoint_for``, the one seam);
no test reaches AWS. It answers ``POST /model/<profile>/converse`` with JSON and
``/converse-stream`` in AWS's binary event-stream framing (``eventstream.encode``), the same
frames Bedrock sends, so the bridge's decoder is what is tested.

A reply is a :class:`Reply`: a status, and either a whole Converse answer or a list of
stream events (``(event type, payload)``), optionally ended by an exception inside the
stream, or held until the test releases it (to see the bridge's pings). The replies come
from :data:`FIXTURES` (``tests/fixtures/bedrock_converse/*.json``, in Bedrock's documented
wire shapes) or from a function of the request (:attr:`FakeBedrock.answer`), as the native
test scripts a tool-using turn.

Every request is kept (:attr:`FakeBedrock.received`) with its path, its ``Authorization``
header and its JSON body, so a test asserts what the bridge sent.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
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
    request_id: str = "fa4e0000-0000-4000-8000-000000000001"
    """Bedrock's ``x-amzn-requestid``, sent with every answer as Bedrock does."""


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
    daemon_threads = True

    def __init__(self, answer: Callable[[Received], Reply] | list[Reply] | None = None) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.received: list[Received] = []
        self.lock = threading.Lock()
        self.queue: list[Reply] = answer if isinstance(answer, list) else []
        self.answer: Callable[[Received], Reply] | None = answer if callable(answer) else None
        self.thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)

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
        if reply.status >= 400:
            body = json.dumps(reply.error or {"message": "fake Bedrock error"}).encode()
            self.send_response(reply.status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.send_header("x-amzn-requestid", reply.request_id)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
            return
        if not received.stream:
            body = json.dumps(reply.whole or {}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.send_header("x-amzn-requestid", reply.request_id)
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("content-type", "application/vnd.amazon.eventstream")
        self.send_header("x-amzn-requestid", reply.request_id)
        self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True
        self.wfile.flush()
        if reply.hold is not None:
            reply.hold.wait(timeout=60)
        try:
            for event_type, payload in reply.events:
                self.wfile.write(frame(event_type, payload))
                self.wfile.flush()
            if reply.exception is not None:
                self.wfile.write(exception_frame(*reply.exception))
        except OSError:
            pass  # the bridge hung up
