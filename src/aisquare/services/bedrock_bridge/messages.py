"""The Anthropic Messages side of the bridge: what Claude Code reads back.

- :class:`MessageStream` builds a streamed reply in the order the Messages API sends it, and
  so the order Claude Code's reader expects: ``message_start``; for each content block
  ``content_block_start``, its deltas, ``content_block_stop``, one block open at a time,
  indices from 0; then ``message_delta`` (the stop reason and the usage) and
  ``message_stop``.
- :func:`error_body` and :data:`ERROR_TYPES`: an error as the Messages API words one, under
  the status Claude Code acts on. It retries 408, 409, 429 and every 5xx (529 is
  ``overloaded_error``) and stops on 400, 401 and 403.
- :func:`estimate_tokens`: the prompt's size, estimated, for ``message_start`` (Claude Code
  reads the prompt size there; the true counts follow in ``message_delta``).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

Event = tuple[str, dict[str, Any]]
"""One server-sent event: its name and its data."""

ERROR_TYPES: Final[dict[int, str]] = {
    400: "invalid_request_error",
    401: "authentication_error",
    402: "billing_error",
    403: "permission_error",
    404: "not_found_error",
    408: "timeout_error",
    413: "request_too_large",
    429: "rate_limit_error",
    500: "api_error",
    502: "api_error",
    503: "overloaded_error",
    504: "timeout_error",
    529: "overloaded_error",
}
"""The Messages API's error type for each status the bridge answers with."""

RETRIED: Final = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
"""The statuses Claude Code retries; the bridge says so in ``x-should-retry`` too."""


def error_type(status: int) -> str:
    return ERROR_TYPES.get(status, "api_error" if status >= 500 else "invalid_request_error")


def error_body(status: int, message: str) -> dict[str, Any]:
    """The Messages API's error object for ``status``, saying ``message``."""
    return {"type": "error", "error": {"type": error_type(status), "message": message}}


def sse(events: Iterable[Event]) -> bytes:
    """``events`` as server-sent events, as the Messages API writes them."""
    return b"".join(
        f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()
        for name, data in events
    )


def message_id() -> str:
    import secrets  # here, not at import: the ratchet keeps it off rlx's start

    return "msg_bdrk_" + secrets.token_hex(12)


def tool_use_id() -> str:
    import secrets

    return "toolu_bdrk_" + secrets.token_hex(12)


@dataclass
class Usage:
    """A reply's token counts, as the Messages API reports them."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def as_json(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
        }


@dataclass
class MessageStream:
    """A streamed assistant message, written in the Messages API's order.

    The primitives a translator drives: :meth:`message_start`, then for each block
    :meth:`block_start`, its :meth:`block_delta` events and :meth:`block_stop` (opening one
    closes any that is open, so at most one block is ever open and indices rise from 0), then
    :meth:`message_stop` or :meth:`stream_error`. Every method returns the events it adds."""

    model: str
    id: str = field(default_factory=message_id)
    started: bool = False
    stopped: bool = False
    index: int = -1
    open_kind: str | None = None

    def message_start(self, usage: Usage | None = None) -> list[Event]:
        if self.started:
            return []
        self.started = True
        return [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "id": self.id,
                        "type": "message",
                        "role": "assistant",
                        "model": self.model,
                        "content": [],
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": (usage or Usage()).as_json(),
                    },
                },
            )
        ]

    def block_stop(self) -> list[Event]:
        if self.open_kind is None:
            return []
        self.open_kind = None
        return [("content_block_stop", {"type": "content_block_stop", "index": self.index})]

    def block_start(self, block: dict[str, Any]) -> list[Event]:
        events = self.message_start() + self.block_stop()
        self.index += 1
        self.open_kind = str(block["type"])
        events.append(
            (
                "content_block_start",
                {"type": "content_block_start", "index": self.index, "content_block": block},
            )
        )
        return events

    def block_delta(self, delta: dict[str, Any]) -> list[Event]:
        if self.open_kind is None:
            return []
        return [
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": self.index, "delta": delta},
            )
        ]

    def message_stop(self, stop_reason: str, usage: Usage) -> list[Event]:
        """The end: the open block closed, the stop reason and the whole usage, the stop."""
        if self.stopped:
            return []
        self.stopped = True
        events = self.message_start() + self.block_stop()
        events.append(
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": stop_reason, "stop_sequence": None},
                    "usage": usage.as_json(),
                },
            )
        )
        events.append(("message_stop", {"type": "message_stop"}))
        return events

    def stream_error(self, status: int, message: str, error_kind: str | None = None) -> list[Event]:
        """An error after the stream began: the Messages API's ``error`` event, and the end."""
        if self.stopped:
            return []
        self.stopped = True
        body = error_body(status, message)
        if error_kind is not None:
            body["error"]["type"] = error_kind
        return [("error", body)]


PING: Final[Event] = ("ping", {"type": "ping"})

CHARS_PER_TOKEN: Final = 4.0
"""The estimate's rate: about four characters a token, as Claude Code's own fallback counts."""


def estimate_tokens(body: dict[str, Any]) -> int:
    """An estimate of the input tokens ``body`` (a Messages request) holds: its system prompt,
    messages and tools, as JSON text, at :data:`CHARS_PER_TOKEN`."""
    parts = [body.get("system"), body.get("messages"), body.get("tools")]
    text = json.dumps([part for part in parts if part], separators=(",", ":"), ensure_ascii=False)
    return max(1, int(len(text) / CHARS_PER_TOKEN))
