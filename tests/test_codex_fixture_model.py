"""The Codex native suite's loopback providers (``tests/test_codex_native.py``) act on the line
a turn was told, wherever Codex puts the context it sends as a ``user`` message.

From 0.164.0 Codex's ``<environment_context>`` names the day (``<current_date>``), and the first
turn after midnight carries the new day's. 0.167.0 on ubuntu (job 142279742027) was told a
``RUN`` at 00:00 UTC, a turn after one at 23:59, and the provider, reading the request's last
``user`` text as the line, answered ``local fixture complete`` with nothing run.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import pytest

from tests import test_codex_native as native


def _user(text: str) -> dict[str, Any]:
    return {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}


def _environment(day: str) -> dict[str, Any]:
    """Codex's environment context, as 0.164.0 and later send it: the day included."""
    return _user(
        "<environment_context>\n  <cwd>/work/alpha</cwd>\n  <shell>bash</shell>\n"
        f"  <current_date>{day}</current_date>\n  <timezone>Etc/UTC</timezone>\n"
        "</environment_context>"
    )


def _request(told: str, where: str) -> dict[str, Any]:
    """A turn told ``told`` after one that ran a command, with the new day's context ``where``
    (before or after the line). The developer message is where aisquare's hook context goes."""
    earlier = [
        _environment("2026-11-30"),
        _user("RUN echo earlier"),
        {"type": "function_call", "call_id": "call_1", "name": "exec_command", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": "earlier"},
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": "local fixture complete"}],
        },
    ]
    hook = {
        "type": "message",
        "role": "developer",
        "content": [{"type": "input_text", "text": "<aisquare-team-delta>…"}],
    }
    today = _environment("2026-12-01")
    turn = [today, hook, _user(told)] if where == "before" else [hook, _user(told), today]
    return {"model": "local-fixture", "input": [*earlier, *turn]}


@contextmanager
def _provider(handler: type[BaseHTTPRequestHandler]) -> Iterator[ThreadingHTTPServer]:
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.requests = []  # type: ignore[attr-defined]
        server.heard = []  # type: ignore[attr-defined]
        server.resets_at = 1_800_000_000  # type: ignore[attr-defined]
        server.percent = 40  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(timeout=5)


def _ask(server: ThreadingHTTPServer, request: dict[str, Any]) -> httpx.Response:
    """``request`` posted to the provider as Codex posts it, past any proxy the shell names."""
    with httpx.Client(trust_env=False, timeout=10) as client:
        return client.post(
            f"http://127.0.0.1:{server.server_port}/v1/responses", content=json.dumps(request)
        )


def _item(answer: httpx.Response) -> dict[str, Any]:
    """The one output item a streamed answer carries."""
    assert answer.status_code == 200, answer.text
    events = [
        json.loads(line.removeprefix("data: "))
        for line in answer.text.splitlines()
        if line.startswith("data: ")
    ]
    [done] = [event for event in events if event["type"] == "response.output_item.done"]
    item: dict[str, Any] = done["item"]
    return item


def _command(item: dict[str, Any]) -> dict[str, Any]:
    assert item["type"] == "function_call" and item["name"] == "exec_command", item
    arguments: dict[str, Any] = json.loads(item["arguments"])
    return arguments


WHERE = pytest.mark.parametrize("where", ["after", "before"])


@WHERE
def test_a_run_told_beside_the_new_days_context_is_run(where: str) -> None:
    with _provider(native._Scripted) as server:
        called = _command(_item(_ask(server, _request("RUN echo told", where))))
    assert called["cmd"] == "echo told"
    assert "sandbox_permissions" not in called


@WHERE
def test_an_escalation_told_beside_the_new_days_context_asks_to_run_outside(where: str) -> None:
    with _provider(native._Scripted) as server:
        called = _command(_item(_ask(server, _request("ESC echo told", where))))
    assert called["cmd"] == "echo told"
    assert called["sandbox_permissions"] == "require_escalated"
    with _provider(native._Asking) as server:
        asked = _command(_item(_ask(server, _request("ESC echo told", where))))
    assert asked["cmd"] == "echo told"
    assert asked["sandbox_permissions"] == "require_escalated"


@WHERE
def test_a_limit_told_beside_the_new_days_context_is_answered_at_the_limit(where: str) -> None:
    with _provider(native._AtItsLimit) as server:
        answer = _ask(server, _request("LIMIT now", where))
    assert answer.status_code == 429, answer.text
    assert answer.json()["error"]["type"] == "usage_limit_reached"
    with _provider(native._Remembered) as server:
        assert _ask(server, _request("LIMIT now", where)).status_code == 429
        assert server.heard == ["LIMIT now"]  # type: ignore[attr-defined]


@WHERE
def test_a_background_command_told_beside_the_new_days_context_starts(where: str) -> None:
    with _provider(native._Background) as server:
        called = _command(_item(_ask(server, _request("BG 5", where))))
    assert called["cmd"] == "sleep 5; echo bg-done"


@WHERE
def test_the_line_heard_beside_the_new_days_context_is_the_told_one(where: str) -> None:
    with _provider(native._HeardOk) as server:
        assert _item(_ask(server, _request("hello there", where)))["type"] == "message"
        assert server.heard == ["hello there"]  # type: ignore[attr-defined]


def test_the_command_a_turn_ran_is_not_run_again() -> None:
    """Once the told command's output is back, the turn ends: the context never makes the
    provider run it twice."""
    request = _request("RUN echo told", "after")
    request["input"] += [
        {"type": "function_call", "call_id": "call_2", "name": "exec_command", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_2", "output": "told"},
    ]
    with _provider(native._Scripted) as server:
        item = _item(_ask(server, request))
    assert item["type"] == "message", item
    assert item["content"][0]["text"] == "local fixture complete"


def test_what_the_person_said_leaves_out_only_codexs_own_context() -> None:
    """``_said`` keeps every line of the person's, one that opens with a tag of its own too,
    and drops Codex's environment context, its AGENTS.md and an interrupted turn's notice."""
    request = {
        "input": [
            _user("# AGENTS.md instructions for /work/alpha\n\n<INSTRUCTIONS>…</INSTRUCTIONS>"),
            _environment("2026-11-30"),
            _user("first line"),
            _user("<turn_aborted>\nThe user interrupted the previous turn.\n</turn_aborted>"),
            _user("<task>second</task> line"),
            _environment("2026-12-01"),
        ]
    }
    assert native._said(request) == ["first line", "<task>second</task> line"]
    assert len(native._user_texts(request)) == 6
