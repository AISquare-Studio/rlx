"""A stand-in model on loopback for the native opencode suite: OpenAI's chat completions, streamed.

What it answers is in the last thing the person said: ``SLOW <n>`` streams for ``n`` half seconds,
``RUN <command>`` and ``WRITE <path>`` call opencode's ``shell`` and ``write`` tools once,
``AFTER <n>`` before one of them has it called ``n`` half seconds into the answer,
``LIMIT <seconds>`` is refused, with a limit that ends in that time (``LIMIT <seconds> once``
the first time only), ``SEND <agent> <prompt>`` starts a subagent on the rest, ``SCRIPT <code>``
is a script for opencode's ``execute`` tool, ``CODE <command>`` one that runs a command, anything
else gets a short reply. A request for a conversation's summary gets one, and one for a JSON answer
gets :attr:`Model.answer`."""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, cast

SUMMARY = "\n\n".join(
    f"{heading}\n- the stand-in's"
    for heading in ("## Objective", "## Requirements", "## Decisions", "## Next Move")
)
"""Under the headings opencode takes a summary by (2.7.0's ``session/compaction.ts``)."""


def text_of(content: object) -> str:
    if isinstance(content, str):
        return content
    parts = content if isinstance(content, list) else []
    return "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))


def tool_for(said: str) -> tuple[str, dict[str, str]] | None:
    """The tool a message asks for, and what it is given."""
    asked = re.search(r"^(?:AFTER \d+ )?(RUN|WRITE|SEND|CODE|SCRIPT) (.+)", said, re.MULTILINE)
    if asked is None:
        return None
    word, rest = asked.groups()
    if word == "RUN":
        return "shell", {"command": rest}
    if word == "CODE":
        return "execute", {"code": f"return await tools.shell({{command: {json.dumps(rest)}}})"}
    if word == "SCRIPT":
        return "execute", {"code": rest}
    if word == "WRITE":
        return "write", {"path": rest, "content": "x"}
    agent, _, prompt = rest.partition(" ")
    return "subagent", {"agent": agent, "description": "try it", "prompt": prompt}


def somebodys(message: dict[str, Any]) -> bool:
    """Whether the person or rlx said it: opencode puts updates of its own among their words, at
    any call, such as its list of tools once a server is up."""
    ours = message["role"] == "user"
    return ours and not text_of(message.get("content")).startswith("<system-update>")


@dataclass(frozen=True)
class Call:
    """One call of the main model, as opencode made it."""

    body: dict[str, Any]

    @property
    def said(self) -> list[str]:
        """What the person (and rlx) said, oldest first."""
        messages = self.body["messages"]
        return [text_of(m.get("content")) for m in messages if somebodys(m)]

    @property
    def tools(self) -> set[str]:
        return {tool["function"]["name"] for tool in self.body["tools"]}

    @property
    def subagents(self) -> bool:
        """Whether a subagent made it."""
        return any(said.startswith("You are a subagent") for said in self.said)

    @property
    def results(self) -> list[str]:
        """What the tools answered since the last thing said."""
        messages = self.body["messages"]
        last = max(n for n, m in enumerate(messages) if somebodys(m))
        return [text_of(m.get("content")) for m in messages[last:] if m["role"] == "tool"]


@dataclass
class Model:
    """The stand-in, running while its ``with`` block does."""

    calls: list[Call] = field(default_factory=list)
    summaries: list[Call] = field(default_factory=list)
    """The requests for a conversation's summary."""
    asides: list[Call] = field(default_factory=list)
    """Those that offer the model no tool: a title, or an answer without a window."""
    answer: str = "{}"
    refused: int = 0
    server: ThreadingHTTPServer = field(init=False)

    def __enter__(self) -> Model:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        cast("Any", self.server).model = self
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    @property
    def settings(self) -> dict[str, Any]:
        """An account's settings with this model in them, as ``stand/m1``, effort ``high``."""
        high = {"id": "high", "settings": {"reasoningEffort": "high"}}
        url = f"http://127.0.0.1:{self.server.server_port}/v1"
        provider = {
            "name": "Stand",
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": url, "apiKey": "none"},
            "models": {"m1": {"name": "M1", "variants": [high]}},
        }
        return {"providers": {"stand": provider}}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        pass

    def handle(self) -> None:
        with suppress(ConnectionError):  # a turn ended in the middle of its answer
            super().handle()

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        call, model = Call(body), cast("Model", cast("Any", self.server).model)
        limit = re.search(r"^LIMIT (\d+)( once)?", call.said[-1], re.M)
        if body.get("tools") and limit and not (limit[2] and model.refused):
            model.refused += 1
            refusal = b'{"error": {"message": "too many requests", "code": "rate_limit_exceeded"}}'
            self.send_response(429)
            self.send_header("retry-after", limit[1])
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(refusal)))
            self.end_headers()
            self.wfile.write(refusal)
            return
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("connection", "close")
        self.end_headers()
        self.close_connection = True
        if "## Objective" in call.said[-1]:
            model.summaries.append(call)
            self._delta(content=SUMMARY)
            self._end("stop")
            return
        if not body.get("tools"):
            model.asides.append(call)
            wants = any("JSON Schema" in text_of(each["content"]) for each in body["messages"])
            self._delta(content=model.answer if wants else "Stand-in title")
            self._end("stop")
            return
        model.calls.append(call)
        said = call.said[-1]
        if (wanted := tool_for(said)) and not call.results:
            self._parts(re.search(r"^AFTER (\d+)", said, re.MULTILINE))
            asked = {"name": wanted[0], "arguments": json.dumps(wanted[1])}
            tool = {"index": 0, "id": f"call_{time.time_ns()}", "type": "function"}
            self._delta(tool_calls=[{**tool, "function": asked}])
            self._end("tool_calls")
            return
        self._parts(re.search(r"SLOW (\d+)", said))
        # On one line, so that a subagent's answer orders nothing of the agent that reads it.
        self._delta(content="Answer to: " + " ".join(said.split())[-60:])
        self._end("stop")

    def _parts(self, wanted: re.Match[str] | None) -> None:
        for part in range(int(wanted[1]) if wanted else 0):
            self._delta(content=f"part {part} ")
            time.sleep(0.5)

    def _delta(self, finish: str | None = None, **delta: object) -> None:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        self._event({"choices": [choice]})

    def _end(self, finish: str) -> None:
        self._delta(finish)
        usage = {"prompt_tokens": 1200, "completion_tokens": 34, "total_tokens": 1234}
        self._event({"choices": [], "usage": usage})
        self.wfile.write(b"data: [DONE]\n\n")

    def _event(self, more: dict[str, Any]) -> None:
        chunk = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "m1", **more}
        self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.flush()
