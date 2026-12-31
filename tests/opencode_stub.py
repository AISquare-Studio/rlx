"""The stand-in model server for opencode's tests, and the settings that run opencode on it.

opencode speaks several model APIs; its ``anthropic-compatible`` provider posts the Messages
API, which the native suites' stub already answers (:class:`tests.test_claude_native.Stub`), so
this adds only what opencode needs of it: its own tools' names, its summary's headings, a title,
and a refusal in any provider's words. It listens on loopback, takes a fake key, and spends
nothing.

A prompt says what the model does (:data:`tests.test_claude_native.DIRECTIVE`):

- ``[[bash <command>]]``, ``[[write <path> <text>]]``, ``[[ask <question>]]`` (two options) and
  ``[[agent <verb> <rest>]]`` (a subagent told ``[[<verb> <rest>]]``) as opencode names those
  tools: ``shell``, ``write``, ``question`` and ``subagent``;
- ``[[inside <command>]]``: the command run by a script in opencode's ``execute`` tool;
- ``[[refuse <status> <retry-after seconds, or -> <the provider's words>]]``: opencode 2.7.0
  reads a limit out of the words, so a test gives them;
- ``[[call …]]``, ``[[hold]]``, ``[[stall]]`` and plain text, as the stub has them.

Every request opencode makes besides the model's is off in :func:`environment`, and both the
prompt's free models and its shared server are out of reach: a run whose provider is not ready
yet must fail, never go to a model nobody chose (#216).
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from tests.test_claude_native import (
    DIRECTIVE,
    Stub,
    _Messages,
    _turn,
    text_reply,
    tool_reply,
)

#: Not a key: the stub takes any, and nothing but the loopback stub is ever sent it.
FAKE_KEY = "native-fixture-not-a-key"
PROVIDER, MODEL = "stand", "native-fixture"
#: The session's title, which opencode asks the model for beside its first turn.
TITLE = "Native fixture"
#: One heading of opencode 2.7.0's summary template, by which its request is told.
SUMMARY_HEADING = "## Objective"
#: The summary, under the headings opencode takes one by (``core/src/session/compaction.ts``).
SUMMARY = "\n\n".join(
    f"{heading}\n- (none)"
    for heading in ("## Objective", "## Requirements", "## Decisions", "## Next Move")
)
#: USD per million tokens, so a reply of the stub's costs a known sum: 1200 in and 30 out.
COST = {"input": 1, "output": 10, "cache": {"read": 0.1, "write": 1.25}}


class OpencodeMessages(_Messages):
    """The stub's answers as opencode asks for them; whatever it adds nothing to is the stub's."""

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("content-length") or 0))
        body: dict[str, Any] = json.loads(raw or b"{}")
        if self.path.split("?", 1)[0].endswith("/v1/messages") and self._opencode(body):
            return
        socket, self.rfile = self.rfile, io.BytesIO(raw)
        try:
            super().do_POST()
        finally:
            self.rfile = socket

    def _opencode(self, body: dict[str, Any]) -> bool:
        """Whether the request was one only opencode makes, and is answered."""
        model, turn = str(body.get("model") or MODEL), _turn(body)
        if SUMMARY_HEADING in turn.said:
            self._aside(body)
            self._reply(body, model, text_reply(model, SUMMARY), SUMMARY)
            return True
        if not body.get("tools"):
            self._aside(body)
            self._reply(body, model, text_reply(model, TITLE), TITLE)
            return True
        found = DIRECTIVE.findall(turn.said)
        if not found or turn.tool_results:
            return False
        verb, rest = found[-1]
        if verb == "refuse":
            self._main(turn)
            status, wait, words = rest.split(" ", 2)
            self._refuse(int(status), None if wait == "-" else wait, words)
            return True
        call = tool_call(verb, rest)
        if call is None:
            return False
        self._main(turn)
        self._reply(body, model, tool_reply(model, *call), "")
        return True

    def _aside(self, body: dict[str, Any]) -> None:
        with self.server.lock:
            self.server.side.append(body)

    def _main(self, turn: Any) -> None:
        with self.server.lock:
            self.server.turns.append(turn)

    def _refuse(self, status: int, wait: str | None, words: str) -> None:
        error = {"type": "error", "error": {"type": "native_fixture_error", "message": words}}
        answer = json.dumps(error).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(answer)))
        if wait is not None:
            self.send_header("retry-after", wait)
        self.end_headers()
        self.wfile.write(answer)


def tool_call(verb: str, rest: str) -> tuple[str, dict[str, Any]] | None:
    """The call of opencode's that a directive names, or ``None`` for one that names none."""
    if verb == "bash":
        return "shell", {"command": rest, "description": "native fixture"}
    if verb == "write":
        path, _, text = rest.partition(" ")
        return "write", {"path": path, "content": text + "\n"}
    if verb == "agent":
        inner, _, words = rest.partition(" ")
        prompt = f"[[{inner} {words}]]" if words else f"[[{inner}]]"
        return "subagent", {"description": "native fixture", "prompt": prompt, "agent": "explore"}
    if verb == "ask":
        options = [{"label": "Yes", "description": "go on"}, {"label": "No", "description": "stop"}]
        return "question", {
            "questions": [{"question": rest, "header": "Fixture", "options": options}]
        }
    if verb == "inside":
        command = json.dumps(rest)
        return "execute", {"code": f"return await tools.shell({{ command: {command} }})"}
    return None


class OpencodeStub(Stub):
    """:class:`tests.test_claude_native.Stub` as opencode's model (:class:`OpencodeMessages`)."""

    def __init__(self) -> None:
        super().__init__()
        self.RequestHandlerClass = OpencodeMessages


def settings(
    stub: Stub, *, plugins: Sequence[Mapping[str, Any]] = (), **more: Any
) -> dict[str, Any]:
    """opencode's settings on the stub (``OPENCODE_CONFIG_CONTENT``): one provider with one
    model, updates and sharing off, the ``plugins`` given and whatever else ``more`` names."""
    return {
        "update": "disable",
        "share": "disabled",
        "model": f"{PROVIDER}/{MODEL}",
        "providers": {
            PROVIDER: {
                "name": "Stand-in",
                "package": "@opencode/ai/providers/anthropic-compatible",
                "settings": {"baseURL": f"{stub.url}/v1", "apiKey": FAKE_KEY},
                "models": {
                    MODEL: {
                        "name": "Native fixture",
                        "limit": {"context": 200000, "output": 8000},
                        "cost": COST,
                    }
                },
            }
        },
        "plugins": [dict(plugin) for plugin in plugins],
        **more,
    }


def environment(home: Path, config: Mapping[str, Any]) -> dict[str, str]:
    """The variables that keep an opencode run inside ``home`` and on ``config``: every folder
    it writes to, and off for all it would ask the network for. The caller adds ``PATH``,
    ``TERM`` and the like; nothing of the developer's own goes in."""
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "TMPDIR": str(home / "tmp"),
        "OPENCODE_PTY_SOCKET_DIR": str(home / "pty"),
        "OPENCODE_CONFIG_CONTENT": json.dumps(config),
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_FREE_MODELS": "1",
        "DO_NOT_TRACK": "1",
    }


__all__ = [
    "COST",
    "FAKE_KEY",
    "MODEL",
    "PROVIDER",
    "SUMMARY",
    "TITLE",
    "OpencodeMessages",
    "OpencodeStub",
    "environment",
    "settings",
    "tool_call",
]
