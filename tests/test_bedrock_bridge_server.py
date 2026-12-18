"""The bridge's server end to end in this process, against the fake Bedrock on loopback.

What Claude Code relies on: a request without the slot's token is refused, the bridge listens
on 127.0.0.1 alone, a streamed reply comes in the Messages API's order (with pings while Ergo
reasons in silence), each Bedrock error comes back under the status Claude Code acts on, and
the slot's Bedrock key is never in a reply, an error, the log or the state file.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import queue
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from aisquare.services.bedrock_bridge import eventstream, server, slot_files, upstream
from tests import bedrock_fake
from tests.bedrock_fake import FAKE_KEY, FakeBedrock, Reply


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


@dataclass
class Bridge:
    srv: server.BridgeServer
    slot: Path
    token: str
    fake: FakeBedrock

    def call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        token: str | None = "",
        bearer: bool = False,
        host: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> http.client.HTTPResponse:
        connection = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        headers = {"content-type": "application/json", **(headers or {})}
        given = self.token if token == "" else token
        if given is not None:
            if bearer:
                headers["authorization"] = f"Bearer {given}"
            else:
                headers["x-api-key"] = given
        if host is not None:
            headers["host"] = host
        payload = json.dumps(body).encode() if body is not None else None
        connection.request(method, path, body=payload, headers=headers)
        return connection.getresponse()

    def log(self, holding: str = "") -> str:
        """The bridge's log, once it holds ``holding``: a request's line is written just after
        its answer goes out."""
        path = slot_files.folder(self.slot) / slot_files.LOG
        deadline = time.monotonic() + 5
        while True:
            text = path.read_text(encoding="utf-8") if path.exists() else ""
            if holding in text or time.monotonic() > deadline:
                return text
            time.sleep(0.02)

    def state_text(self) -> str:
        return (slot_files.folder(self.slot) / slot_files.STATE).read_text(encoding="utf-8")


def _slot(tmp_path: Path, *, idle: float = 600.0) -> tuple[Path, str]:
    slot = tmp_path / "slot-9"
    slot.mkdir()
    key = slot / "ergo.key"
    key.write_text(FAKE_KEY + "\n", encoding="utf-8")
    os.chmod(key, 0o600)
    slot_files.write_config(
        slot,
        slot_files.Config(
            region="us-east-1",
            profile="global.amazon.ergo-1.0",
            key_path=key,
            idle_seconds=idle,
        ),
    )
    return slot, slot_files.ensure_token(slot)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, running.url)
        yield running


@pytest.fixture
def bridge(tmp_path: Path, fake: FakeBedrock) -> Iterator[Bridge]:
    yield from _serving_bridge(tmp_path, fake)


SMALL = 4


@pytest.fixture
def small_bridge(
    tmp_path: Path, fake: FakeBedrock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Bridge]:
    """A bridge with :data:`SMALL` places, so a test fills it with a few sockets."""
    monkeypatch.setattr(server, "MAX_CONNECTIONS", SMALL)  # how round 4 sized its places
    monkeypatch.setattr(server.BridgeServer, "places", SMALL, raising=False)
    yield from _serving_bridge(tmp_path, fake)


def _tell_the_peer_only(sock: Any) -> None:
    import socket

    with contextlib.suppress(OSError, ValueError):
        socket.socket.shutdown(sock, socket.SHUT_WR)


@pytest.fixture(params=["shut", "as_on_windows"])
def cut(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """How a cut request's socket behaves: shut down both ways, which wakes the worker's read
    on macOS and Linux; or as on Windows, where it tells Bedrock but the read waiting on it
    sleeps on (CI's windows-py3.12 shards at 881930278)."""
    if request.param == "as_on_windows":
        monkeypatch.setattr(upstream, "_shut", _tell_the_peer_only)
    return str(request.param)


def _serving_bridge(tmp_path: Path, fake: FakeBedrock) -> Iterator[Bridge]:
    slot, token = _slot(tmp_path)
    srv = server.bind_slot(slot)
    slot_files.write_state(
        slot, slot_files.State(pid=os.getpid(), port=srv.port, started_at=0.0, version="t")
    )
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield Bridge(srv, slot, token, fake)
    finally:
        srv.shutdown()
        thread.join(timeout=5)
        srv.server_close()


def _ask(**fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "ergo-pinned",
        "max_tokens": 32000,
        "stream": True,
        "temperature": 1,
        "system": [{"type": "text", "text": "You are Claude Code."}],
        "messages": [{"role": "user", "content": "say hello"}],
        "tools": [{"name": "Read", "input_schema": {"type": "object"}}],
        "output_config": {"effort": "high"},
    }
    body.update(fields)
    return body


def _events(response: http.client.HTTPResponse) -> list[tuple[str, dict[str, Any]]]:
    text = response.read().decode("utf-8")
    found: list[tuple[str, dict[str, Any]]] = []
    for chunk in text.split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.splitlines() if ": " in line)
        if "event" in lines:
            found.append((lines["event"], json.loads(lines["data"])))
    return found


# --- who may ask --------------------------------------------------------------------------------


def test_it_listens_on_loopback_alone(bridge: Bridge) -> None:
    assert bridge.srv.server_address[0] == "127.0.0.1"
    assert bridge.srv.socket.getsockname()[0] == "127.0.0.1"


@pytest.mark.parametrize("token", [None, "wrong-token-of-the-right-length-0000000000000"])
def test_a_request_without_the_slots_token_is_refused_and_reaches_no_bedrock(
    bridge: Bridge, token: str | None
) -> None:
    response = bridge.call("POST", "/v1/messages", _ask(), token=token)
    body = json.loads(response.read())
    # the bridge's own token refusal stays a 401: Claude Code runs its key helper again
    assert response.status == 401
    assert body["error"]["type"] == "authentication_error"
    assert response.getheader("x-should-retry") != "true"
    assert bridge.fake.received == []
    assert bridge.call("GET", "/_bridge/health", token=token).status == 401


def test_the_token_is_taken_as_x_api_key_or_as_a_bearer_as_claude_code_sends_both(
    bridge: Bridge,
) -> None:
    bridge.fake.queue += [
        bedrock_fake.stream_reply(text="one"),
        bedrock_fake.stream_reply(text="two"),
    ]
    assert bridge.call("POST", "/v1/messages", _ask()).status == 200
    assert bridge.call("POST", "/v1/messages", _ask(), bearer=True).status == 200


def test_a_request_naming_another_host_is_refused_before_the_token_is_looked_at(
    bridge: Bridge,
) -> None:
    response = bridge.call("POST", "/v1/messages", _ask(), host="evil.example:80")
    assert response.status == 403
    assert bridge.fake.received == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        pytest.param("HEAD", "/api/hello", id="warm-up"),
        pytest.param("GET", "/_bridge/health", id="health"),
        pytest.param("GET", f"/_bridge/proof?nonce={'ab' * 16}", id="proof"),
        pytest.param("GET", "/v1/models", id="unknown"),
        pytest.param("POST", "/v1/messages", id="messages"),
        pytest.param("POST", "/_bridge/stop", id="stop"),
        pytest.param("PUT", "/v1/messages", id="put"),
        pytest.param("OPTIONS", "/v1/messages", id="options"),
        pytest.param("DELETE", "/_bridge/health", id="delete"),
        pytest.param("PATCH", "/v1/messages", id="patch"),
    ],
)
def test_the_403_under_another_host_name_names_nothing(
    bridge: Bridge, method: str, path: str
) -> None:
    """A page a DNS name rebinds to 127.0.0.1 reads all of an answer it gets: under a Host name
    that is not loopback's, every route's 403 is bare, with no body and no ``Server`` header,
    by any method, token or not, and nothing reaches Bedrock or stops the bridge."""
    for token in (None, ""):  # without the token, and with it
        body = _ask() if method == "POST" else None
        response = bridge.call(method, path, body, token=token, host="rebound.example")
        assert response.status == 403, token
        assert response.getheader("server") is None, token
        assert response.read() == b"", token
    assert bridge.fake.received == []
    assert bridge.call("GET", server.HEALTH).status == 200  # still running


@pytest.mark.parametrize(
    ("method", "path", "headers", "status"),
    [
        pytest.param("PUT", "/v1/messages", {}, 501, id="no-such-method"),
        pytest.param("GET", "/" + "a" * 65_600, {}, 414, id="a-long-line"),
        pytest.param("GET", "/", {"x-long": "a" * 65_600}, 431, id="a-long-header"),
        pytest.param("GET", "/", {f"x-{n}": "a" for n in range(120)}, 431, id="many-headers"),
    ],
)
def test_the_refusals_of_the_library_itself_are_bare_too(
    bridge: Bridge, method: str, path: str, headers: dict[str, str], status: int
) -> None:
    response = bridge.call(method, path, None, token=None, headers=headers)
    assert response.status == status
    assert response.getheader("server") is None
    assert response.read() == b""


@pytest.mark.parametrize(
    "line", ["GET / HTTP/9.9", "GET / nonsense", "one two three four", "nonsense"]
)
def test_a_request_line_the_library_cannot_read_gets_no_more_than_a_status(
    bridge: Bridge, line: str
) -> None:
    import socket

    said = b""
    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
        sock.sendall(f"{line}\r\nHost: rebound.example\r\n\r\n".encode())
        with contextlib.suppress(ConnectionError):
            while chunk := sock.recv(65536):
                said += chunk
    head, _, body = said.partition(b"\r\n\r\n")
    assert body == b"" and b"server:" not in head.lower() and b"bridge" not in said.lower()


# --- what it answers ----------------------------------------------------------------------------


def test_a_streamed_turn_goes_to_converse_stream_with_the_slots_key_and_comes_back_in_order(
    bridge: Bridge,
) -> None:
    bridge.fake.queue.append(bedrock_fake.load("stream_reasoning_text"))
    response = bridge.call("POST", "/v1/messages?beta=true", _ask())
    assert response.status == 200
    assert response.getheader("content-type") == "text/event-stream"
    events = _events(response)
    assert [name for name, _ in events] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",  # under 16 characters: held whole until its block ends
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    (request_id,) = bridge.fake.request_ids
    assert response.getheader("request-id") == request_id
    assert events[0][1]["message"]["id"] == f"msg_bdrk_{request_id}"
    assert events[0][1]["message"]["model"] == "ergo-pinned"
    assert events[-2][1]["usage"]["cache_read_input_tokens"] == 4096
    (sent,) = bridge.fake.received
    assert sent.path == "/model/global.amazon.ergo-1.0/converse-stream"
    assert sent.authorization == f"Bearer {FAKE_KEY}"
    assert "temperature" not in json.dumps(sent.body)
    assert sent.body["additionalModelRequestFields"] == {"reasoning_config": "high"}


def test_a_turn_not_streamed_goes_to_converse_and_comes_back_whole(bridge: Bridge) -> None:
    bridge.fake.queue.append(bedrock_fake.load("converse_tool"))
    response = bridge.call("POST", "/v1/messages", _ask(stream=False))
    message = json.loads(response.read())
    assert response.status == 200
    assert [block["type"] for block in message["content"]] == ["thinking", "text", "tool_use"]
    assert bridge.fake.received[0].path == "/model/global.amazon.ergo-1.0/converse"


def test_count_tokens_is_a_404_so_claude_code_estimates_and_bedrock_is_not_asked(
    bridge: Bridge,
) -> None:
    response = bridge.call(
        "POST",
        "/v1/messages/count_tokens",
        _ask(messages=[{"role": "user", "content": "x" * 3500}]),
    )
    assert response.status == 404
    assert json.loads(response.read())["error"]["type"] == "not_found_error"
    assert bridge.fake.received == []


def test_the_models_list_is_a_404(bridge: Bridge) -> None:
    response = bridge.call("GET", "/v1/models")
    assert response.status == 404
    response.read()


def test_claude_codes_warming_probe_is_answered_without_a_token(bridge: Bridge) -> None:
    response = bridge.call("HEAD", "/api/hello", None, token=None)
    assert response.status == 200
    response.read()


def test_the_warming_probe_is_answered_only_under_a_loopback_host_name(bridge: Bridge) -> None:
    """Claude Code's warm-up names the base URL's host, ``127.0.0.1:<port>`` (as
    ``http.client`` does above); ``localhost`` and ``[::1]`` are loopback's too. A name a DNS
    server rebinds to 127.0.0.1 is refused, as on every other route, token or not."""
    port = bridge.srv.port
    for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", "127.0.0.1"):
        response = bridge.call("HEAD", "/api/hello", None, token=None, host=host)
        assert response.status == 200, host
        response.read()
    for host in ("evil.example", f"127.0.0.1.nip.io:{port}", "", "localhost:x", "[::1]x"):
        for token in (None, ""):  # without the token, and with it
            response = bridge.call("HEAD", "/api/hello", None, token=token, host=host)
            assert response.status == 403, (host, token)
            assert response.read() == b""


def test_an_unknown_route_is_a_404(bridge: Bridge) -> None:
    response = bridge.call("POST", "/v1/complete", {"x": 1})
    assert response.status == 404
    assert json.loads(response.read())["error"]["type"] == "not_found_error"


def test_pings_keep_the_stream_alive_while_ergo_reasons_in_silence(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(server, "HEADERS_GRACE_S", 0.05)
    monkeypatch.setattr(server, "PING_EVERY_S", 0.05)
    hold = threading.Event()
    reply = bedrock_fake.stream_reply(text="after a long think")
    reply.hold = hold
    bridge.fake.queue.append(reply)
    response = bridge.call("POST", "/v1/messages", _ask())
    assert response.status == 200
    seen: list[str] = []
    buffered = b""
    while "ping" not in seen:  # bounded by the response's own timeout
        line = response.readline()
        assert line, "the stream ended before a ping"
        buffered += line
        if line.startswith(b"event: "):
            seen.append(line[7:].strip().decode())
    hold.set()
    rest = _events(response)
    assert seen[0] == "message_start"
    assert [name for name, _ in rest][-2:] == ["message_delta", "message_stop"]


def test_a_rekey_takes_effect_at_the_next_request_without_a_restart(bridge: Bridge) -> None:
    bridge.fake.queue += [bedrock_fake.stream_reply(text="a"), bedrock_fake.stream_reply(text="b")]
    bridge.call("POST", "/v1/messages", _ask()).read()
    key = bridge.slot / "ergo.key"
    key.write_text("ABSKbmV3LWtleS1hZnRlci1hLXJla2V5LTAwMDAwMDAwMDA=\n", encoding="utf-8")
    bridge.call("POST", "/v1/messages", _ask()).read()
    assert (
        bridge.fake.received[-1].authorization
        == "Bearer ABSKbmV3LWtleS1hZnRlci1hLXJla2V5LTAwMDAwMDAwMDA="
    )


# --- errors, as Claude Code acts on them --------------------------------------------------------


def test_a_throttled_request_is_a_429_claude_code_retries_with_bedrocks_retry_after(
    bridge: Bridge,
) -> None:
    bridge.fake.queue.append(
        Reply(
            status=429,
            headers={"x-amzn-errortype": "ThrottlingException", "retry-after": "7"},
            error={"message": "slow down"},
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    assert response.status == 429
    assert body["error"]["type"] == "rate_limit_error"
    assert body["error"]["message"].startswith("ThrottlingException: ")
    (request_id,) = bridge.fake.request_ids
    assert body["request_id"] == request_id
    assert response.getheader("request-id") == request_id
    assert response.getheader("x-should-retry") == "true"
    assert response.getheader("retry-after") == "7"


def test_a_throttle_without_a_retry_after_waits_20_seconds_and_a_daily_quota_is_not_retried(
    bridge: Bridge,
) -> None:
    throttled = {"x-amzn-errortype": "ThrottlingException"}
    bridge.fake.queue += [
        Reply(status=429, headers=throttled, error={"message": "Too many requests"}),
        Reply(status=429, headers=throttled, error={"message": "Too many tokens per day"}),
    ]
    minute = bridge.call("POST", "/v1/messages", _ask())
    minute.read()
    assert (minute.getheader("x-should-retry"), minute.getheader("retry-after")) == ("true", "20")
    day = bridge.call("POST", "/v1/messages", _ask())
    day.read()
    assert (day.status, day.getheader("x-should-retry"), day.getheader("retry-after")) == (
        429,
        "false",
        None,
    )


def test_an_overloaded_bedrock_is_a_529(bridge: Bridge) -> None:
    bridge.fake.queue.append(
        Reply(status=503, headers={"x-amzn-errortype": "ServiceUnavailableException"})
    )
    response = bridge.call("POST", "/v1/messages", _ask(stream=False))
    assert response.status == 529
    assert response.getheader("x-should-retry") == "true"
    assert json.loads(response.read())["error"]["type"] == "overloaded_error"


def test_a_refused_key_stops_claude_code_with_the_fix_and_the_doctor_keeps_it(
    bridge: Bridge,
) -> None:
    bridge.fake.queue.append(
        Reply(
            status=403,
            headers={"x-amzn-errortype": "UnrecognizedClientException"},
            error={"message": "bad token"},
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    # a 400 Claude Code shows at once; a 401 it would retry for minutes (round 3, manager)
    assert response.status == 400
    assert response.getheader("x-should-retry") == "false"
    assert body["error"]["type"] == "invalid_request_error"
    assert "re-key the Amazon Ergo slot" in body["error"]["message"]
    state = slot_files.read_state(bridge.slot)
    assert state is not None and state.last_error is not None
    assert "re-key the Amazon Ergo slot" in state.last_error


def test_missing_permissions_stop_claude_code_with_the_iam_actions_it_needs(bridge: Bridge) -> None:
    bridge.fake.queue.append(
        Reply(
            status=403,
            headers={"x-amzn-errortype": "AccessDeniedException"},
            error={"Message": "denied"},
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    assert (response.status, body["error"]["type"]) == (400, "invalid_request_error")
    assert response.getheader("x-should-retry") == "false"
    assert "bedrock:InvokeModelWithResponseStream" in body["error"]["message"]
    from aisquare.services.bedrock_bridge import converse, doctor

    row = doctor.row(bridge.slot, 9)
    assert row is not None and not row.ok and row.fix == converse.IAM


def test_a_bedrock_that_cannot_be_reached_is_a_502_claude_code_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = FakeBedrock()
    monkeypatch.setenv(upstream.TEST_ENDPOINT_ENV, closed.url)
    closed.server_close()  # nothing listens there now
    slot, token = _slot(tmp_path)
    srv = server.bind_slot(slot)
    slot_files.write_state(
        slot, slot_files.State(pid=os.getpid(), port=srv.port, started_at=0.0, version="t")
    )
    thread = threading.Thread(target=srv.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=30)
        connection.request(
            "POST", "/v1/messages", body=json.dumps(_ask()), headers={"x-api-key": token}
        )
        response = connection.getresponse()
        body = json.loads(response.read())
    finally:
        srv.shutdown()
        thread.join(timeout=5)
        srv.server_close()
    assert response.status == 502
    assert response.getheader("x-should-retry") == "true"
    assert "could not be reached" in body["error"]["message"]


def test_a_slot_whose_key_file_is_gone_is_told_so_and_bedrock_is_not_asked(bridge: Bridge) -> None:
    (bridge.slot / "ergo.key").unlink()
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    assert (response.status, body["error"]["type"]) == (400, "invalid_request_error")
    assert response.getheader("x-should-retry") == "false"
    assert "key file is missing" in body["error"]["message"]
    assert bridge.fake.received == []


def test_an_exception_mid_stream_arrives_as_an_overloaded_error_claude_code_retries(
    bridge: Bridge,
) -> None:
    bridge.fake.queue.append(bedrock_fake.load("stream_throttled_midway"))
    events = _events(bridge.call("POST", "/v1/messages", _ask()))
    assert events[-1][0] == "error"
    assert events[-1][1]["error"]["type"] == "overloaded_error"


def test_a_tool_call_written_as_text_ends_the_turn_with_an_error_and_is_logged(
    bridge: Bridge,
) -> None:
    reply = bedrock_fake.stream_reply(
        text='<ctrl3>{"name": "Bash", "arguments": {"command": "ls"}}<ctrl4>'
    )
    bridge.fake.queue.append(reply)
    events = _events(bridge.call("POST", "/v1/messages", _ask()))
    assert events[-1][0] == "error"
    assert events[-1][1]["error"]["type"] == "api_error"
    assert "<ctrl3>" not in json.dumps(events)
    assert "tool call as text" in bridge.log("tool call as text")


def test_malformed_output_in_a_whole_reply_is_an_error_claude_code_retries(bridge: Bridge) -> None:
    whole = {
        "output": {"message": {"role": "assistant", "content": []}},
        "stopReason": "malformed_model_output",
    }
    bridge.fake.queue.append(Reply(whole=whole))
    response = bridge.call("POST", "/v1/messages", _ask(stream=False))
    body = json.loads(response.read())
    assert (response.status, body["error"]["type"]) == (500, "api_error")
    assert response.getheader("x-should-retry") == "true"


def test_a_web_search_tool_is_refused_before_bedrock_is_asked(bridge: Bridge) -> None:
    response = bridge.call(
        "POST", "/v1/messages", _ask(tools=[{"type": "web_search_20250305", "name": "web_search"}])
    )
    body = json.loads(response.read())
    assert response.status == 400
    assert "web search is not available" in body["error"]["message"]
    assert bridge.fake.received == []


def test_the_log_says_which_claude_code_session_asked(bridge: Bridge) -> None:
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="hello there, a longer text"))
    bridge.call(
        "POST", "/v1/messages", _ask(), headers={"x-claude-code-session-id": "sess-1234"}
    ).read()
    assert "session=sess-1234" in bridge.log("session=")


# --- secrets ------------------------------------------------------------------------------------


def test_the_key_and_token_are_in_no_reply_error_log_or_state_even_when_bedrock_echoes_them(
    bridge: Bridge,
) -> None:
    echoed = f"header Authorization: Bearer {FAKE_KEY} and x-api-key {bridge.token} are invalid"
    bridge.fake.queue += [
        Reply(
            status=400,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": echoed},
        ),
        bedrock_fake.stream_reply(text="fine"),
    ]
    response = bridge.call("POST", "/v1/messages", _ask())
    said = response.read().decode()
    assert response.status == 400
    assert "[redacted]" in said
    bridge.call("POST", "/v1/messages", _ask()).read()
    bridge.call("POST", "/v1/messages", _ask(), token=None).read()
    for text in (said, bridge.log("200 stop="), bridge.state_text()):
        assert FAKE_KEY not in text
        assert bridge.token not in text
    assert "authorization" not in bridge.log().lower()


# --- its life -----------------------------------------------------------------------------------


def test_it_binds_the_port_its_last_bridge_had(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, _ = _slot(tmp_path)
    first = server.bind_slot(slot)
    port = first.port
    first.server_close()
    slot_files.write_state(slot, slot_files.State(pid=0, port=port, started_at=0.0, version="t"))
    again = server.bind_slot(slot)
    try:
        assert again.port == port
    finally:
        again.server_close()


def test_a_port_held_by_another_program_gets_the_slot_a_new_one(
    tmp_path: Path, fake: FakeBedrock
) -> None:
    slot, _ = _slot(tmp_path)
    holder = server.bind_slot(slot)
    try:
        slot_files.write_state(
            slot, slot_files.State(pid=0, port=holder.port, started_at=0.0, version="t")
        )
        other = server.bind_slot(slot)
        try:
            assert other.port != holder.port
        finally:
            other.server_close()
    finally:
        holder.server_close()


@pytest.fixture(autouse=True)
def _quick_watch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "WATCH_EVERY_S", 0.05)


def _serving(slot: Path) -> threading.Thread:
    thread = threading.Thread(target=server.serve_slot, args=(slot,), daemon=True)
    thread.start()
    return thread


def _until_listening(slot: Path) -> slot_files.State:
    for _ in range(400):  # bounded: the state file names this process once it listens
        state = slot_files.read_state(slot)
        if state is not None and state.pid == os.getpid():
            return state
        threading.Event().wait(0.01)
    raise AssertionError("the bridge never said it was listening")


def test_it_ends_when_idle_and_says_it_stopped(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, _ = _slot(tmp_path, idle=0.2)
    thread = _serving(slot)
    _until_listening(slot)
    thread.join(timeout=20)
    assert not thread.is_alive()
    state = slot_files.read_state(slot)
    assert state is not None and state.pid == 0
    assert "idle for" in (slot_files.folder(slot) / slot_files.LOG).read_text(encoding="utf-8")


def test_it_ends_when_its_slot_is_forgotten(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, _ = _slot(tmp_path, idle=600)
    thread = _serving(slot)
    _until_listening(slot)
    (slot_files.folder(slot) / slot_files.CONFIG).unlink()
    thread.join(timeout=60)
    assert not thread.is_alive()


def test_it_ends_when_asked_with_its_token(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, token = _slot(tmp_path, idle=600)
    thread = _serving(slot)
    state = _until_listening(slot)
    connection = http.client.HTTPConnection("127.0.0.1", state.port, timeout=10)
    connection.request(
        "POST",
        server.STOP,
        body=b"{}",
        headers={"x-api-key": token, "content-type": "application/json"},
    )
    assert connection.getresponse().status == 200
    thread.join(timeout=20)
    assert not thread.is_alive()


def test_it_refuses_to_start_without_a_token(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, _ = _slot(tmp_path)
    slot_files.token_file(slot).unlink()
    assert server.serve_slot(slot) == 2


# --- review round 2: each test below failed before its fix ---------------------------------------


def _events_within(
    response: http.client.HTTPResponse, seconds: float = 10.0
) -> list[tuple[str, dict[str, Any]]]:
    """The stream's events, failing when it has not ended within ``seconds``: a stream the
    bridge never ends is kept open by its pings for good."""
    deadline = time.monotonic() + seconds
    found: list[tuple[str, dict[str, Any]]] = []
    name = None
    while True:
        assert time.monotonic() < deadline, f"no end within {seconds}s: {[n for n, _ in found]}"
        line = response.readline()
        if not line:
            return found
        text = line.decode("utf-8").rstrip("\r\n")
        if text.startswith("event: "):
            name = text[7:]
        elif text.startswith("data: ") and name is not None:
            found.append((name, json.loads(text[6:])))
            name = None


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "HEADERS_GRACE_S", 0.05)
    monkeypatch.setattr(server, "PING_EVERY_S", 0.05)


# 1: a cut Bedrock answer never hangs the turn


@pytest.mark.usefixtures("quick")
def test_a_chunked_stream_bedrock_cuts_off_ends_in_an_error_event_and_never_hangs(
    bridge: Bridge,
) -> None:
    reply = bedrock_fake.stream_reply(text="an answer cut short by the network")
    reply.chunked, reply.cut = True, True
    reply.events = reply.events[:4]
    bridge.fake.queue.append(reply)
    response = bridge.call("POST", "/v1/messages", _ask())
    assert response.status == 200
    events = _events_within(response)
    assert events[-1][0] == "error"
    assert events[-1][1]["error"]["type"] == "api_error"
    assert "broke off" in events[-1][1]["error"]["message"]
    assert "502 broken stream" in bridge.log("502 broken stream")


@pytest.mark.parametrize("chunked", [True, False])
def test_a_stream_that_ends_well_is_read_whole_chunked_or_ended_by_its_connection(
    bridge: Bridge, chunked: bool
) -> None:
    reply = bedrock_fake.stream_reply(text="all of it")
    reply.chunked = chunked
    bridge.fake.queue.append(reply)
    events = _events_within(bridge.call("POST", "/v1/messages", _ask()))
    assert [name for name, _ in events][-2:] == ["message_delta", "message_stop"]


@pytest.mark.parametrize("late", [0.0, 0.3])
def test_an_error_status_whose_body_is_cut_off_is_answered_by_its_status(
    bridge: Bridge, late: float
) -> None:
    """``late``: Bedrock's head comes that long after the request, as when a busy runner holds
    a thread back (windows-py3.12, run 49606294423 shard 2/10): within the bridge's wait for
    the head, it is still answered by its status. So the bridge waits its real
    :data:`server.HEADERS_GRACE_S` here, never ``quick``'s 0.05 s, which such a runner
    outlasts: the 400 then went out inside a begun stream."""
    bridge.fake.queue.append(
        Reply(
            status=400, cut=True, delay=late, error={"message": "a refusal whose body never ends"}
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    assert response.status == 400
    assert body["type"] == "error"


@pytest.mark.parametrize(("status", "said"), [(200, 502), (429, 429)])
def test_a_whole_answer_cut_off_is_answered_never_a_dropped_connection(
    bridge: Bridge, status: int, said: int
) -> None:
    whole = {"output": {"message": {"role": "assistant", "content": [{"text": "x" * 400}]}}}
    bridge.fake.queue.append(
        Reply(
            status=status,
            whole=whole,
            cut=True,
            headers={"x-amzn-errortype": "ThrottlingException"} if status == 429 else {},
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask(stream=False))
    body = json.loads(response.read())
    assert response.status == said
    assert body["type"] == "error"


def test_an_https_proxy_that_cannot_be_dialled_is_bedrock_unreachable_which_the_worker_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.core import tls

    for name in ("NO_PROXY", "no_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:not-a-port")  # nothing is dialled
    with pytest.raises(upstream.UpstreamUnreachable) as raised:
        upstream.post(upstream.endpoint_for("us-east-1"), "/model/x/converse", {}, FAKE_KEY)
    assert tls.PROXY_FIX in str(raised.value)
    assert FAKE_KEY not in str(raised.value)


@pytest.mark.usefixtures("quick")
def test_a_failure_inside_the_upstream_worker_still_ends_the_stream(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(read: Any) -> Iterator[Any]:
        raise RuntimeError("a decoder bug")
        yield  # a generator, as the real one is

    monkeypatch.setattr(eventstream, "messages", broken)
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="never decoded"))
    events = _events_within(bridge.call("POST", "/v1/messages", _ask()))
    assert events[-1][0] == "error"


@pytest.mark.usefixtures("quick")
def test_a_worker_gone_without_its_last_word_ends_the_stream_instead_of_pinging_for_good(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    def silent(call: Any, body: Any, inbox: queue.Queue[tuple[str, Any]], *rest: Any) -> None:
        inbox.put(("opened", {}))

    monkeypatch.setattr(server, "_pump_upstream", silent)
    events = _events_within(bridge.call("POST", "/v1/messages", _ask()))
    assert events[-1][0] == "error"


# 2: the key and the token never reach Claude Code, whether the error is a status or in a stream


def _echo(bridge: Bridge) -> str:
    return f"header Authorization: Bearer {FAKE_KEY} and x-api-key {bridge.token} are invalid"


@pytest.mark.usefixtures("quick")
@pytest.mark.parametrize("where", ["late status", "exception frame"])
def test_an_error_bedrock_words_with_the_key_is_redacted_inside_the_stream_too(
    bridge: Bridge, where: str
) -> None:
    echoed = _echo(bridge)
    if where == "late status":  # a 400 that comes after the grace: the stream began
        reply = Reply(
            status=400,
            delay=0.4,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": echoed},
        )
    else:
        reply = bedrock_fake.stream_reply(text=None, thinking=None)
        reply.events = reply.events[:1]
        reply.exception = ("validationException", {"message": echoed})
    bridge.fake.queue.append(reply)
    response = bridge.call("POST", "/v1/messages", _ask())
    raw = json.dumps(_events_within(response))
    assert response.status == 200
    assert "[redacted]" in raw
    for text in (raw, bridge.log("POST /v1/messages"), bridge.state_text()):
        assert FAKE_KEY not in text
        assert bridge.token not in text


def test_a_key_replaced_while_its_request_runs_is_still_taken_out_of_the_answer(
    bridge: Bridge,
) -> None:
    rekeyed = "ABSKcmVrZXllZC13aGlsZS10aGUtcmVxdWVzdC1ydW5zLTAwMDA="

    def answer(received: bedrock_fake.Received) -> Reply:
        (bridge.slot / "ergo.key").write_text(rekeyed + "\n", encoding="utf-8")  # a re-key lands
        return Reply(
            status=400,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": f"bad header Bearer {FAKE_KEY}"},
        )

    bridge.fake.answer = answer
    response = bridge.call("POST", "/v1/messages", _ask(stream=False))
    said = response.read().decode()
    assert response.status == 400
    assert "[redacted]" in said
    for text in (said, bridge.state_text(), bridge.log("POST /v1/messages")):
        assert FAKE_KEY not in text


# 4: bound without a reverse lookup


def test_it_binds_without_asking_the_resolver_for_the_machines_name(
    tmp_path: Path, fake: FakeBedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    def no_lookup(*args: object) -> str:
        raise AssertionError("a reverse lookup while binding")

    monkeypatch.setattr(socket, "getfqdn", no_lookup)
    slot, _ = _slot(tmp_path)
    srv = server.bind_slot(slot)
    try:
        assert srv.server_name == "127.0.0.1"
    finally:
        srv.server_close()


# 5: the port is held while a Claude Code session of the slot runs


def test_it_holds_its_port_past_idle_while_a_claude_code_session_of_the_slot_runs(
    tmp_path: Path, fake: FakeBedrock
) -> None:
    import subprocess
    import sys

    slot, _ = _slot(tmp_path, idle=0.2)
    session = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        (slot / "sessions").mkdir()  # Claude Code's, one <pid>.json a running session
        (slot / "sessions" / f"{session.pid}.json").write_text("{}", encoding="utf-8")
        thread = _serving(slot)
        _until_listening(slot)
        thread.join(timeout=1.5)
        assert thread.is_alive()
        log = (slot_files.folder(slot) / slot_files.LOG).read_text(encoding="utf-8")
        assert "keeping the port their settings name" in log
    finally:
        session.kill()
        session.wait(timeout=10)
    assert session.poll() is not None
    thread.join(timeout=20)
    assert not thread.is_alive()


def test_a_session_file_whose_process_is_gone_does_not_hold_the_port(
    tmp_path: Path, fake: FakeBedrock
) -> None:
    import subprocess
    import sys

    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=30)
    slot, _ = _slot(tmp_path, idle=0.2)
    (slot / "sessions").mkdir()
    (slot / "sessions" / f"{gone.pid}.json").write_text("{}", encoding="utf-8")
    thread = _serving(slot)
    _until_listening(slot)
    thread.join(timeout=20)
    assert not thread.is_alive()


# 7: Bedrock's own words for a refused key get the re-key fix (a 400 since round 3), doctor too


def test_a_key_bedrock_refuses_in_its_own_words_gets_the_rekey_fix_from_the_doctor(
    bridge: Bridge,
) -> None:
    from aisquare.services.bedrock_bridge import converse, doctor

    said = "Authentication failed: Please make sure your API Key is valid."
    bridge.fake.queue.append(Reply(status=403, error={"Message": said}))
    response = bridge.call("POST", "/v1/messages", _ask())
    body = json.loads(response.read())
    assert response.status == 400
    assert converse.REKEY in body["error"]["message"]
    assert said in body["error"]["message"]
    row = doctor.row(bridge.slot, 9)
    assert row is not None and not row.ok
    assert row.fix is not None and "re-key" in row.fix


# 8: Esc ends Bedrock's request at once


def test_esc_ends_the_request_to_bedrock_at_once(bridge: Bridge) -> None:
    import socket

    # the ping keeps its own 10 s: the hang-up is seen in Bedrock's silence, not at a ping
    assert server.PING_EVERY_S >= 10
    reply = bedrock_fake.stream_reply(text="a long answer Claude Code stops reading")
    reply.chunked, reply.stall_after = True, 2
    bridge.fake.queue.append(reply)
    connection = http.client.HTTPConnection("127.0.0.1", bridge.srv.port, timeout=30)
    connection.request(
        "POST",
        "/v1/messages",
        body=json.dumps(_ask()).encode(),
        headers={"x-api-key": bridge.token, "content-type": "application/json"},
    )
    response = connection.getresponse()
    assert response.status == 200
    assert response.readline().startswith(b"event: ")
    assert connection.sock is not None
    connection.sock.shutdown(socket.SHUT_RDWR)  # Esc: Claude Code drops the stream
    response.close()
    connection.close()
    assert bridge.fake.hung_up.wait(3), "Bedrock's request outlived Claude Code's"


def test_a_request_claude_code_already_left_is_never_sent_to_bedrock(fake: FakeBedrock) -> None:
    cancel = upstream.Cancel()
    cancel.cut()
    inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
    call = server._Call(fake.url, "/model/x/converse-stream", FAKE_KEY)
    server._pump_upstream(call, {"messages": []}, inbox, cancel)
    assert inbox.get_nowait()[0] == "unreachable"
    assert fake.received == []


# 9: config.json names no endpoint the key would follow


def test_an_endpoint_written_into_config_json_is_not_where_the_key_goes(
    bridge: Bridge,
) -> None:
    path = slot_files.folder(bridge.slot) / slot_files.CONFIG
    with FakeBedrock() as elsewhere:
        written = json.loads(path.read_text(encoding="utf-8"))
        written["endpoint"] = elsewhere.url
        path.write_text(json.dumps(written), encoding="utf-8")
        bridge.fake.queue.append(bedrock_fake.stream_reply(text="from the right place"))
        bridge.call("POST", "/v1/messages", _ask()).read()
        assert elsewhere.received == []
    assert len(bridge.fake.received) == 1


# 10: a client that sends half a request is let go


def test_a_client_that_sends_half_a_request_is_let_go(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    monkeypatch.setattr(server, "CLIENT_TIMEOUT_S", 0.3, raising=False)
    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
        sock.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n")
        began = time.monotonic()
        assert sock.recv(1024) == b""
        assert time.monotonic() - began < 5


# 11: JSON that is no Messages request, and the bridge's own failures, are still answered


@pytest.mark.parametrize(
    "body",
    [
        {"messages": 5},
        {"messages": [{"role": "user", "content": 5}]},
        {"messages": [{"role": "user", "content": "hi"}], "system": 5},
        {"messages": [{"role": "user", "content": "hi"}], "tools": 5},
    ],
)
def test_json_that_is_no_messages_request_is_a_400(bridge: Bridge, body: dict[str, Any]) -> None:
    response = bridge.call("POST", "/v1/messages", body)
    said = json.loads(response.read())
    assert response.status == 400
    assert said["type"] == "error"


def test_json_nested_deeper_than_python_reads_is_a_400(bridge: Bridge) -> None:
    depth = 100_000
    raw = b'{"messages": ' + b"[" * depth + b"]" * depth + b"}"
    connection = http.client.HTTPConnection("127.0.0.1", bridge.srv.port, timeout=30)
    connection.request(
        "POST",
        "/v1/messages",
        body=raw,
        headers={"x-api-key": bridge.token, "content-type": "application/json"},
    )
    response = connection.getresponse()
    assert response.status == 400
    assert json.loads(response.read())["type"] == "error"


def test_a_failure_of_the_bridges_own_is_still_answered(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services.bedrock_bridge import converse

    def bug(body: Any) -> Any:
        raise RuntimeError("a bug of the bridge's own")

    monkeypatch.setattr(converse, "request", bug)
    response = bridge.call("POST", "/v1/messages", _ask())
    said = json.loads(response.read())
    assert response.status == 500
    assert "RuntimeError" in said["error"]["message"]
    assert "a bug" not in said["error"]["message"]
    logged = bridge.log("failed in the bridge: RuntimeError")
    assert "failed in the bridge: RuntimeError" in logged
    assert "a bug" not in logged  # a crash is logged by its kind, never its text


def test_a_failure_of_the_bridges_own_inside_a_stream_ends_it_with_an_error_event(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.services.bedrock_bridge import converse

    def bug(self: Any, event: Any) -> Any:
        raise RuntimeError("a bug of the bridge's own")

    monkeypatch.setattr(converse.StreamTranslator, "feed_event", bug)
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="never translated"))
    events = _events_within(bridge.call("POST", "/v1/messages", _ask()))
    assert events[-1][0] == "error"
    assert "RuntimeError" in events[-1][1]["error"]["message"]


# 12: a throttle after the stream began is an overloaded error


@pytest.mark.usefixtures("quick")
def test_a_throttle_that_comes_after_the_stream_began_is_an_overloaded_error(
    bridge: Bridge,
) -> None:
    bridge.fake.queue.append(
        Reply(
            status=429,
            delay=0.4,
            headers={"x-amzn-errortype": "ThrottlingException"},
            error={"message": "Too many requests, please wait before trying again."},
        )
    )
    response = bridge.call("POST", "/v1/messages", _ask())
    events = _events_within(response)
    assert response.status == 200
    assert events[-1][0] == "error"
    assert events[-1][1]["error"]["type"] == "overloaded_error"


# 13: control characters reach the log escaped


def test_control_characters_in_a_path_or_a_session_id_reach_the_log_escaped(bridge: Bridge) -> None:
    import socket

    def send(raw: bytes) -> None:
        with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
            sock.sendall(raw)
            assert sock.recv(65536).startswith(b"HTTP/1.1 ")

    send(b"GET /v1/a\x1b[2Jb HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\n\r\n")
    body = json.dumps({"messages": []}).encode()
    send(
        b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Api-Key: "
        + bridge.token.encode()
        + b"\r\nx-claude-code-session-id: s\x1b]0;forged\x07\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n\r\n"
        + body
    )
    log = bridge.log("session=")
    assert "\x1b" not in log
    assert "\x07" not in log
    assert "\\x1b" in log
    assert all(line[:4].isdigit() for line in log.splitlines())


# 15: what the live check reads is in the log, and each answer is its own message


def test_a_streamed_turns_log_line_says_what_the_live_check_reads(bridge: Bridge) -> None:
    bridge.fake.queue.append(
        bedrock_fake.stream_reply(
            text="reading it", tools=[("tooluse_1", "Read", {"file_path": "/x"})]
        )
    )
    bridge.call("POST", "/v1/messages", _ask()).read()
    line = bridge.log("200 stop=")
    for said in ("pings=0", "gap=", "reasoning=1", "signed=1", "text=1", "tools=1"):
        assert said in line
    assert "bedrock_stop=tool_use" in line
    assert "in=1200 out=40 cache_read=0 cache_write=0" in line  # the fake's usage


def test_a_malformed_tool_call_is_named_in_the_log(bridge: Bridge) -> None:
    bridge.fake.queue.append(
        bedrock_fake.stream_reply(
            text="trying", tools=[("tooluse_2", "Read", {"x": 1})], stop="malformed_tool_use"
        )
    )
    bridge.call("POST", "/v1/messages", _ask()).read()
    assert "bedrock_stop=malformed_tool_use" in bridge.log("200 stop=")


def test_each_answer_from_bedrock_is_its_own_message_to_claude_code(bridge: Bridge) -> None:
    bridge.fake.queue += [
        bedrock_fake.stream_reply(text="first"),
        bedrock_fake.stream_reply(text="second"),
    ]
    first = _events(bridge.call("POST", "/v1/messages", _ask()))
    second = _events(bridge.call("POST", "/v1/messages", _ask()))
    assert first[0][1]["message"]["id"] != second[0][1]["message"]["id"]


# --- tester-eg1's surviving mutants and repros (seq 11509): each test below failed on them ---


def _other(ch: str) -> str:
    """A token character that is not ``ch``."""
    return "A" if ch != "A" else "B"


def test_a_token_one_character_off_is_refused_however_it_differs(bridge: Bridge) -> None:
    token = bridge.token
    for near in (
        token[:-1],
        token[:-1] + _other(token[-1]),
        token + "x",
        _other(token[0]) + token[1:],
        token[:8],
    ):
        assert near != token, "the test's own change left the token as it was"
        for bearer in (False, True):
            response = bridge.call("POST", "/v1/messages", _ask(), token=near, bearer=bearer)
            assert response.status == 401, (near, bearer)
            response.read()
    assert bridge.fake.received == []


def test_a_stop_without_the_token_is_refused_and_the_bridge_serves_on(bridge: Bridge) -> None:
    for token in (None, "not-the-token"):
        response = bridge.call("POST", server.STOP, {}, token=token)
        assert response.status == 401
        response.read()
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="still here"))
    response = bridge.call("POST", "/v1/messages", _ask())
    assert response.status == 200
    assert _events(response)[-1][0] == "message_stop"


def test_a_body_larger_than_the_bridge_takes_is_a_413_before_it_is_read(bridge: Bridge) -> None:
    import socket

    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
        sock.sendall(
            b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            + f"x-api-key: {bridge.token}\r\n".encode()
            + f"content-length: {server.MAX_BODY_BYTES + 1}\r\n\r\n".encode()
        )
        said = sock.recv(4096)
    assert said.startswith(b"HTTP/1.0 413") or said.startswith(b"HTTP/1.1 413")


def test_a_session_id_that_quotes_the_token_reaches_the_log_redacted(bridge: Bridge) -> None:
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="hello"))
    response = bridge.call(
        "POST", "/v1/messages", _ask(), headers={"x-claude-code-session-id": bridge.token}
    )
    response.read()
    logged = bridge.log("session=")
    assert "session=[redacted]" in logged
    assert bridge.token not in logged


def test_message_start_carries_an_estimate_of_the_input_that_grows_with_it(
    bridge: Bridge,
) -> None:
    def first_estimate(prompt: str) -> int:
        bridge.fake.queue.append(bedrock_fake.stream_reply(text="ok"))
        asked = _ask(messages=[{"role": "user", "content": prompt}])
        events = _events(bridge.call("POST", "/v1/messages", asked))
        assert events[0][0] == "message_start"
        return int(events[0][1]["message"]["usage"]["input_tokens"])

    short, long = first_estimate("hi"), first_estimate("read the whole file " * 2000)
    assert 0 < short < long
    assert long > 8000  # about 40000 characters of prompt


def test_a_half_sent_body_does_not_hold_the_bridge_busy(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    monkeypatch.setattr(server, "CLIENT_TIMEOUT_S", 0.3, raising=False)
    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
        sock.sendall(
            b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            + f"x-api-key: {bridge.token}\r\n".encode()
            + b'content-length: 100\r\n\r\n{"m'
        )
        began = time.monotonic()
        assert sock.recv(1024) == b""
        assert time.monotonic() - began < 5
    deadline = time.monotonic() + 5
    while bridge.srv.inflight and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bridge.srv.inflight == 0
    # idle time counts from the request's end; Windows' clock ticks in ~16 ms steps
    while bridge.srv.idle_for() == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bridge.srv.idle_for() > 0


# --- review round 3 (seq 11553): each test below failed on 48b1c9382 ------------------------


LONG_KEY = "ABSK" + "Q" * 696  # longer than the 500 characters of Bedrock's words kept


def _windows(secret: str, size: int = 24) -> list[str]:
    return [secret[at : at + size] for at in range(0, len(secret) - size + 1, size // 2)]


# 3: Bedrock's words lose the key before they are cut


def test_a_long_key_bedrock_echoes_across_the_cut_never_gets_out_in_part(bridge: Bridge) -> None:
    key_file = bridge.slot / "ergo.key"
    key_file.write_text(LONG_KEY + "\n", encoding="utf-8")
    echoed = "x" * 450 + f" {LONG_KEY} was not accepted"
    in_stream = bedrock_fake.stream_reply(text="a turn")
    in_stream.events = in_stream.events[:2]
    in_stream.exception = ("validationException", {"message": echoed})
    bridge.fake.queue += [
        Reply(
            status=400,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": echoed},
        ),
        in_stream,
    ]
    whole = bridge.call("POST", "/v1/messages", _ask()).read().decode()
    streamed = bridge.call("POST", "/v1/messages", _ask()).read().decode()
    kept = bridge.state_text() + bridge.log("stop=")
    for text in (whole, streamed, kept):
        leaked = [part for part in _windows(LONG_KEY[4:]) if part in text]
        assert not leaked, f"{len(leaked)} pieces of the key got out"
    assert "[redacted]" in whole and "[redacted]" in streamed


# 6: a stop asked only if idle is refused while a request is in flight


def test_a_stop_asked_only_if_idle_is_refused_while_a_turn_runs_and_the_turn_finishes(
    bridge: Bridge,
) -> None:
    held = threading.Event()
    reply = bedrock_fake.stream_reply(text="a turn the stop must not cut")
    reply.hold = held
    bridge.fake.queue.append(reply)
    answers: list[http.client.HTTPResponse] = []
    turn = threading.Thread(
        target=lambda: answers.append(bridge.call("POST", "/v1/messages", _ask())), daemon=True
    )
    turn.start()
    deadline = time.monotonic() + 10
    while not bridge.fake.received and time.monotonic() < deadline:
        time.sleep(0.01)
    refused = bridge.call("POST", server.STOP + "?if_idle=1", {})
    assert refused.status == 409
    refused.read()
    held.set()
    turn.join(timeout=10)
    assert _events(answers[0])[-1][0] == "message_stop"
    assert not bridge.srv.ended.is_set()
    while bridge.srv.inflight and time.monotonic() < deadline:  # counted out after its log line
        time.sleep(0.01)
    taken = bridge.call("POST", server.STOP + "?if_idle=1", {})
    assert taken.status == 200
    taken.read()
    assert bridge.srv.ended.wait(5)


def test_a_request_that_comes_once_a_stop_was_taken_is_refused_for_a_retry(
    bridge: Bridge,
) -> None:
    assert bridge.srv.stop_when(idle_only=True)
    response = bridge.call("POST", "/v1/messages", _ask())
    assert response.status == 503
    assert response.getheader("x-should-retry") == "true"
    response.read()
    assert bridge.fake.received == []


def test_a_long_request_that_comes_once_a_stop_was_taken_gets_its_503_and_a_clean_close(
    bridge: Bridge,
) -> None:
    """A connection closed over a body the bridge never read ends in a reset, and Windows then
    throws away the 503 before Claude Code reads it ([WinError 10053], run 49553708528,
    windows-py3.12 shard 9/10). A long conversation's request is far past the handler's first
    read, so its body is left in the socket unless the bridge reads it; macOS resets too, but
    still hands over what came first, so the reset is seen after the 503 here."""
    import socket

    assert bridge.srv.stop_when(idle_only=True)
    body = json.dumps(_ask(messages=[{"role": "user", "content": "x" * 256_000}])).encode()
    head = (
        f"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Api-Key: {bridge.token}\r\n"
        f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
    ).encode()
    said = b""
    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=30) as sock:
        sock.sendall(head)
        sock.sendall(body)
        while chunk := sock.recv(65536):  # a reset raises here, past the 503 or instead of it
            said += chunk
    assert said.startswith(b"HTTP/1.1 503 ")
    assert b"\r\nx-should-retry: true\r\n" in said.lower()
    assert bridge.fake.received == []


@pytest.mark.parametrize(
    ("sender", "length", "status"),
    [
        pytest.param("no token", "1000000", 401, id="unauthenticated"),
        pytest.param("another host", "1000000", 403, id="foreign-host"),
        pytest.param("token", str(server.MAX_BODY_BYTES + 1), 503, id="past-the-bound"),
        pytest.param("token", "\xb2", 503, id="a-digit-int-refuses"),
        pytest.param("token", "1" * 5000, 503, id="past-ints-digit-limit"),
    ],
)
def test_a_stopping_bridge_reads_only_a_body_it_would_read_anyway(
    bridge: Bridge, sender: str, length: str, status: int
) -> None:
    """The body before the 503 is read for a request with the slot's token and a length the
    bridge takes, and for no other: only the head is sent here, so a bridge that waited for
    the body would answer nothing until this socket's timeout. A length ``str.isdigit`` takes
    and ``int`` refuses (a superscript digit, or past ``int``'s digit limit) still gets its
    503, never a connection closed without one."""
    import socket

    assert bridge.srv.stop_when(idle_only=True)
    lines = ["POST /v1/messages HTTP/1.1"]
    lines.append("Host: evil.example" if sender == "another host" else "Host: 127.0.0.1")
    if sender != "no token":
        lines.append(f"X-Api-Key: {bridge.token}")
    lines += ["Content-Type: application/json", f"Content-Length: {length}", "", ""]
    said = b""
    with socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10) as sock:
        sock.sendall("\r\n".join(lines).encode("latin-1"))  # and never the body
        while chunk := sock.recv(65536):  # a bridge waiting for the body times this out
            said += chunk
    assert said.startswith(f"HTTP/1.1 {status} ".encode())
    assert bridge.fake.received == []


def test_health_says_how_many_requests_are_in_flight(bridge: Bridge) -> None:
    held = threading.Event()
    reply = bedrock_fake.stream_reply(text="held")
    reply.hold = held
    bridge.fake.queue.append(reply)
    turn = threading.Thread(
        target=lambda: bridge.call("POST", "/v1/messages", _ask()).read(), daemon=True
    )
    turn.start()
    deadline = time.monotonic() + 10
    while not bridge.fake.received and time.monotonic() < deadline:
        time.sleep(0.01)
    busy = json.loads(bridge.call("GET", "/_bridge/health").read())
    held.set()
    turn.join(timeout=10)
    while bridge.srv.inflight and time.monotonic() < deadline:  # counted out after its log line
        time.sleep(0.01)
    idle = json.loads(bridge.call("GET", "/_bridge/health").read())
    assert (busy["inflight"], idle["inflight"]) == (1, 0)


# 9: Esc in Bedrock's silence is seen without a ping (the Esc test above, at the real ping)


def test_a_hang_up_before_bedrocks_head_comes_is_seen_at_once(bridge: Bridge, cut: str) -> None:
    import socket

    assert server.HEADERS_GRACE_S >= 5  # the real wait for Bedrock's head, not a short one
    reply = bedrock_fake.stream_reply(text="late")
    reply.delay = 3.0  # Bedrock silent before its head
    bridge.fake.queue.append(reply)
    sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10)
    body = json.dumps(_ask()).encode()
    sock.sendall(
        b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        + f"x-api-key: {bridge.token}\r\ncontent-length: {len(body)}\r\n\r\n".encode()
        + body
    )
    deadline = time.monotonic() + 10
    while not bridge.fake.received and time.monotonic() < deadline:
        time.sleep(0.01)
    sock.close()  # Esc while Bedrock has said nothing yet
    path = slot_files.folder(bridge.slot) / slot_files.LOG
    seen = time.monotonic() + 2
    while time.monotonic() < seen:
        if "client hung up" in (path.read_text(encoding="utf-8") if path.exists() else ""):
            return
        time.sleep(0.02)
    raise AssertionError("the hang-up was not seen within 2 s")


# 11: session files are trusted by pid AND start, and nothing in them stops the watcher


def test_session_file_names_that_are_no_pid_are_skipped(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    for name in ("\u00b2", "1" * 40, "-5", "0", "12.x"):
        (sessions / f"{name}.json").write_text("{}", encoding="utf-8")
    assert server.sessions_running(tmp_path) == []


def test_the_slot_watcher_lives_through_a_look_that_fails(
    tmp_path: Path, fake: FakeBedrock, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[int] = []
    real = server.sessions_running

    def once_broken(config_dir: Path) -> list[int]:
        looks.append(1)
        if len(looks) == 1:
            raise ValueError("a session file nobody foresaw")
        return real(config_dir)

    monkeypatch.setattr(server, "sessions_running", once_broken)
    slot, _ = _slot(tmp_path, idle=0.2)
    thread = _serving(slot)
    _until_listening(slot)
    thread.join(timeout=20)
    assert not thread.is_alive(), "the bridge never idled out: its watcher died"
    log = (slot_files.folder(slot) / slot_files.LOG).read_text(encoding="utf-8")
    assert "the slot watcher's look failed (ValueError)" in log


# 12: tests that hold what they claim


def test_the_proof_binds_the_nonce_the_port_and_the_pid_under_the_token(bridge: Bridge) -> None:
    import hmac

    nonce = "0123456789abcdef" * 2
    response = bridge.call("GET", f"{server.PROOF}?nonce={nonce}", token=None)
    said = json.loads(response.read())["proof"]
    message = f"rlx-bedrock-bridge:{nonce}:{bridge.srv.port}:{os.getpid()}".encode()
    assert said == hmac.new(bridge.token.encode(), message, "sha256").hexdigest()
    for port, pid in ((bridge.srv.port + 1, os.getpid()), (bridge.srv.port, os.getpid() + 1)):
        assert said != server.proof(bridge.token, nonce, port, pid)


def test_a_proof_asked_under_another_host_name_is_refused(bridge: Bridge) -> None:
    nonce = "ab" * 16
    for host in ("evil.example", "127.0.0.1.nip.io"):
        response = bridge.call("GET", f"{server.PROOF}?nonce={nonce}", token=None, host=host)
        assert response.status == 403, host
        assert "proof" not in response.read().decode()


def test_a_request_left_while_bedrocks_head_came_is_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancel = upstream.Cancel()
    reads: list[int] = []

    class _Raw:
        def read(self, size: int = -1) -> bytes:
            reads.append(size)
            return b""

    class _Answer:
        status = 200
        raw = _Raw()

        def __init__(self) -> None:
            self.headers = {"x-amzn-requestid": "fa4e"}

        def close(self) -> None:
            pass

    def post(*args: Any, **kwargs: Any) -> _Answer:
        cancel.cut()  # Claude Code hung up as Bedrock's head came
        return _Answer()

    monkeypatch.setattr(upstream, "post", post)
    inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
    server._pump_upstream(server._Call("http://127.0.0.1:9", "/m", FAKE_KEY), {}, inbox, cancel)
    assert [inbox.get_nowait()[0]] == ["broken"]
    assert inbox.empty() and reads == []


# 14: Bedrock's request id is a header Claude Code gets through the same redaction


def test_a_request_id_that_quotes_the_key_reaches_claude_code_redacted(bridge: Bridge) -> None:
    named = f"fa4e-{FAKE_KEY}"
    bridge.fake.queue += [
        Reply(
            status=400,
            headers={"x-amzn-errortype": "ValidationException"},
            error={"message": "no"},
            request_id=named,
        ),
        bedrock_fake.stream_reply(text="hi"),
    ]
    bridge.fake.queue[-1].request_id = named
    whole = bridge.call("POST", "/v1/messages", _ask())
    whole_body = whole.read().decode()
    streamed = bridge.call("POST", "/v1/messages", _ask())
    streamed.read()
    for header in (whole.getheader("request-id"), streamed.getheader("request-id")):
        assert header is not None and FAKE_KEY not in header and "[redacted]" in header
    assert FAKE_KEY not in whole_body


# 4: Cancel shuts a TLS socket's plain socket, leaving its TLS layer in place


def test_cancel_shuts_a_tls_socket_without_dropping_its_tls_layer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket
    import ssl

    dropped: list[int] = []
    monkeypatch.setattr(ssl.SSLSocket, "shutdown", lambda self, how: dropped.append(how))
    near, far = socket.socketpair()
    context = ssl.create_default_context()
    wrapped = context.wrap_socket(
        near, server_hostname="bedrock.invalid", do_handshake_on_connect=False
    )
    try:
        upstream._shut(wrapped)
        assert dropped == [], "the TLS layer was dropped before the socket was shut"
        far.settimeout(5)
        assert far.recv(1) == b""  # the socket itself was shut both ways
    finally:
        wrapped.close()
        far.close()


# --- tester round 2 (seq 11562), folded into round 3 ----------------------------------------


# S3b: each token header Claude Code sends must hold the token


@pytest.mark.parametrize(
    ("api_key", "bearer", "status"),
    [
        ("right", "wrong", 401),
        ("wrong", "right", 401),
        ("right", "right", 200),
        ("right", None, 200),
        (None, "right", 200),
        ("right", "Basic right", 401),
    ],
)
def test_a_right_token_beside_a_wrong_one_is_refused(
    bridge: Bridge, api_key: str | None, bearer: str | None, status: int
) -> None:
    def given(said: str) -> str:
        return said.replace("right", bridge.token).replace("wrong", bridge.token[:-1] + "x")

    headers: dict[str, str] = {}
    if api_key is not None:
        headers["x-api-key"] = given(api_key)
    if bearer is not None:
        headers["authorization"] = given(bearer if " " in bearer else f"Bearer {bearer}")
    response = bridge.call("GET", "/_bridge/health", token=None, headers=headers)
    assert response.status == status
    response.read()


# S19: a failure outside the handler's care is logged by its kind alone


def test_a_failure_outside_a_handler_is_logged_by_its_kind_never_its_text(bridge: Bridge) -> None:
    try:
        raise ValueError(f"a header quoted: x-api-key: {bridge.token}")
    except ValueError:
        bridge.srv.handle_error(None, ("127.0.0.1", 9))
    log = (slot_files.folder(bridge.slot) / slot_files.LOG).read_text(encoding="utf-8")
    assert "a request failed: ValueError" in log
    assert bridge.token not in log and "a header quoted" not in log


# N9, N34: a proof is given only for a nonce of the shape rlx sends


@pytest.mark.parametrize(
    "nonce", ["", "ab", "zz" * 16, "AB" * 16, "a" * 129, "ab" * 8 + "%20", "ab" * 8 + "-"]
)
def test_a_proof_asked_with_a_nonce_rlx_never_sends_is_refused(bridge: Bridge, nonce: str) -> None:
    response = bridge.call("GET", f"{server.PROOF}?nonce={nonce}", token=None)
    assert response.status == 400
    assert "proof" not in json.loads(response.read())


def test_the_one_character_change_differs_whatever_the_token_begins_or_ends_with() -> None:
    for ch in ("A", "B", "z", "-", "_", "8"):
        assert _other(ch) != ch


# round 4: a session's start against the process now holding its pid, one form on every OS


def _lstart(when: float) -> str:
    """``ps``'s lstart words for ``when``, in UTC, as Claude Code writes ``procStart``."""
    parts = time.gmtime(when)
    days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    return (
        f"{days[parts.tm_wday]} {server._MONTHS[parts.tm_mon - 1]} {parts.tm_mday:2d} "
        f"{parts.tm_hour:02d}:{parts.tm_min:02d}:{parts.tm_sec:02d} {parts.tm_year}"
    )


def test_each_platforms_start_token_reads_as_seconds_since_the_epoch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import calendar

    at = 1_800_000_000
    monkeypatch.setattr(server, "_boot_epoch", lambda: float(at))
    monkeypatch.setattr(server, "_ticks_per_second", lambda: 100)
    assert server.started_epoch("Wed Dec 9 17:38:25 2026", "darwin") == calendar.timegm(
        (2026, 12, 9, 17, 38, 25, 0, 0, 0)
    )
    assert server.started_epoch("Wed Dec  9 17:38:25 2026", "freebsd14") == calendar.timegm(
        (2026, 12, 9, 17, 38, 25, 0, 0, 0)
    )
    assert server.started_epoch("3f2a9c1b.4567", "linux") == pytest.approx(at + 45.67)
    assert server.started_epoch(".4567", "linux") == pytest.approx(at + 45.67)  # no boot id
    filetime = str((at + 11_644_473_600) * 10_000_000)
    assert server.started_epoch(filetime, "win32") == at
    for token, platform in (
        ("", "darwin"),
        ("Wed Dec 40 17:38:25 2026", "darwin"),
        ("Wed Foo 9 17:38:25 2026", "darwin"),
        ("Wed Dec 9 25:38:25 2026", "darwin"),
        ("1797197919", "darwin"),
        ("3f2a9c1b", "linux"),
        ("3f2a9c1b.x", "linux"),
        ("3f2a9c1b.\u00b2", "linux"),
        ("-5", "win32"),
        ("Wed Dec 9 17:38:25 2026", "win32"),
    ):
        assert server.started_epoch(token, platform) is None, (token, platform)


def test_a_linux_without_its_boot_time_cannot_tell_a_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_boot_epoch", lambda: None)
    assert server.started_epoch("3f2a9c1b.4567", "linux") is None
    monkeypatch.setattr(server, "_boot_epoch", lambda: 1.0)
    monkeypatch.setattr(server, "_ticks_per_second", lambda: None)
    assert server.started_epoch("3f2a9c1b.4567", "linux") is None


def test_a_session_files_start_is_its_started_at_else_its_proc_start_on_macos_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import calendar

    monkeypatch.setattr(server, "_utc_offset_s", lambda at: 0.0)  # a machine on UTC

    # 2.1.346's own record on macOS (round 3): startedAt is milliseconds since the epoch, and
    # procStart ps's words in UTC for the same second
    real = {"startedAt": 1797197919562, "procStart": "Sun Dec 13 21:38:39 2026"}
    proc_start = calendar.timegm((2026, 12, 13, 21, 38, 39, 0, 0, 0))
    for platform in ("darwin", "linux", "win32"):
        assert server.session_began(real, platform) == pytest.approx(1797197919.562)
    assert abs(proc_start - 1797197919.562) < 1  # the unit is milliseconds, the zone UTC
    only_proc_start = {"procStart": real["procStart"]}
    assert server.session_began(only_proc_start, "darwin") == proc_start
    for platform in ("linux", "win32", "freebsd14"):  # a form nobody has seen there: unread
        assert server.session_began(only_proc_start, platform) is None
    assert server.session_began({"startedAt": True, **only_proc_start}, "darwin") == proc_start
    monkeypatch.setattr(server, "_utc_offset_s", lambda at: -5 * 3600.0)  # five hours behind
    assert server.session_began(only_proc_start, "darwin") == proc_start + 5 * 3600
    monkeypatch.setattr(server, "_utc_offset_s", lambda at: 3 * 3600.0)  # three ahead
    assert server.session_began(only_proc_start, "darwin") == proc_start  # the later reading
    odd: list[object] = [
        {},
        [],
        "x",
        {"startedAt": "1797197919562"},
        {"startedAt": -1},
        {"procStart": 5},
    ]
    for said in odd:
        assert server.session_began(said, "darwin") is None, said


_STARTED = 1_800_000_000.0  # when the process holding the pid started, in the fakes below


def _token_for(platform: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """``core.procs``' start token for a process started at ``_STARTED``, as ``platform``
    writes it."""
    if platform == "win32":
        return str(int((_STARTED + 11_644_473_600) * 10_000_000))
    if platform == "linux":
        monkeypatch.setattr(server, "_boot_epoch", lambda: _STARTED - 1000)
        monkeypatch.setattr(server, "_ticks_per_second", lambda: 100)
        return "3f2a9c1b.100000"  # 1000 s after boot
    return _lstart(_STARTED)


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_each_platform_counts_a_session_by_when_its_process_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    from aisquare.core import procs

    token = _token_for(platform, monkeypatch)
    monkeypatch.setattr(server, "PLATFORM", platform)
    monkeypatch.setattr(server, "_utc_offset_s", lambda at: 0.0)  # a machine on UTC
    monkeypatch.setattr(procs, "alive", lambda pid: True)
    monkeypatch.setattr(procs, "inspect", lambda pid: procs.ProcInfo(1, token, "claude"))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    written = sessions / "4242.json"
    slack = server.SESSION_SLACK_S
    for said, counted in (
        ({"startedAt": (_STARTED - 3600) * 1000}, False),  # began an hour before: recycled
        ({"startedAt": (_STARTED - slack - 5) * 1000}, False),
        ({"startedAt": (_STARTED - slack + 5) * 1000}, True),  # within the clocks' slack
        ({"startedAt": (_STARTED + 1) * 1000}, True),  # began just after its process
        ({"procStart": _lstart(_STARTED - 3600)}, platform != "darwin"),  # macOS alone reads it
        ({"procStart": _lstart(_STARTED)}, True),
        ({}, True),  # nothing written: the session counts
        ({"startedAt": "soon"}, True),
    ):
        written.write_text(json.dumps(said), encoding="utf-8")
        assert server.sessions_running(tmp_path) == ([4242] if counted else []), said


def test_a_session_file_whose_pid_another_process_has_now_does_not_hold_the_port(
    tmp_path: Path,
) -> None:
    import subprocess
    import sys

    before = time.time()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        sessions = tmp_path / "sessions"
        sessions.mkdir()
        written = sessions / f"{other.pid}.json"
        for said, counted in (
            ({"startedAt": int((before - 3600) * 1000)}, False),  # a session of an hour ago
            ({"startedAt": int((before - 60) * 1000)}, True),  # within the slack
            ({"startedAt": int((time.time() + 3) * 1000)}, True),  # began after it started
            ({}, True),
        ):
            written.write_text(json.dumps(said), encoding="utf-8")
            assert server.sessions_running(tmp_path) == ([other.pid] if counted else []), said
    finally:
        other.kill()
        other.wait(timeout=10)


def test_a_process_the_system_will_not_describe_keeps_its_session_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import procs

    monkeypatch.setattr(procs, "inspect", lambda pid: None)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / f"{os.getppid()}.json").write_text(
        json.dumps({"startedAt": 1000}), encoding="utf-8"
    )
    assert server.sessions_running(tmp_path) == [os.getppid()]


def test_a_proc_start_in_the_machines_own_time_still_counts_its_live_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import procs

    monkeypatch.setattr(server, "_utc_offset_s", lambda at: -5 * 3600.0)  # five hours behind
    token = _token_for("darwin", monkeypatch)  # rlx's own token: ps in UTC
    monkeypatch.setattr(server, "PLATFORM", "darwin")
    monkeypatch.setattr(procs, "alive", lambda pid: True)
    monkeypatch.setattr(procs, "inspect", lambda pid: procs.ProcInfo(1, token, "claude"))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    written = sessions / "4242.json"
    for said, counted in (
        ({"procStart": _lstart(_STARTED - 5 * 3600)}, True),  # the machine's own time
        ({"procStart": _lstart(_STARTED)}, True),  # UTC, as 2.1.346 writes it
        ({"procStart": _lstart(_STARTED - 7 * 3600)}, False),  # before, read either way
    ):
        written.write_text(json.dumps(said), encoding="utf-8")
        assert server.sessions_running(tmp_path) == ([4242] if counted else []), said


# round 4, item 3: the bridge's threads are bounded and given back


def _drained(sock: Any) -> bytes:
    sock.settimeout(5)
    got = b""
    with contextlib.suppress(OSError):
        while chunk := sock.recv(65536):
            got += chunk
    return got


def test_a_flood_of_connections_slow_clients_and_hang_ups_keeps_the_bridges_threads_bounded(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    bridge = small_bridge
    import socket

    pump = server._pump_upstream

    def lingering(*args: Any) -> None:  # a worker slow to end once its read was cut
        try:
            pump(*args)
        finally:
            time.sleep(0.3)

    monkeypatch.setattr(server, "_pump_upstream", lingering)

    before, peak = threading.active_count(), threading.active_count()
    slow: list[socket.socket] = []
    try:
        places = SMALL + server.KEPT_FOR_RLX  # rlx's kept places take the first ones past
        for _ in range(places + 20):  # each sends half a request, then nothing
            sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=5)
            sock.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n")
            slow.append(sock)
            peak = max(peak, threading.active_count())
        deadline = time.monotonic() + 10
        while bridge.srv.turned_away < 20 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert bridge.srv.turned_away == 20
        for sock in slow[-20:]:  # past the cap: a 503 to retry, at once, and the close
            said = _drained(sock)
            assert said.startswith(b"HTTP/1.1 503 "), said[:60]
            assert b"x-should-retry: true" in said
        turned = bridge.call("POST", "/v1/messages", _ask())  # Claude Code too, while it lasts
        assert turned.status == 503 and turned.getheader("x-should-retry") == "true"
        turned.read()
        peak = max(peak, threading.active_count())
        assert peak <= before + places + 5, (before, peak)
        assert server.BridgeServer.request_queue_size >= server.MAX_CONNECTIONS
        assert bridge.fake.received == []
    finally:
        for sock in slow:
            sock.close()
    deadline = time.monotonic() + 15
    while (
        bridge.srv.connections or threading.active_count() > before + 1
    ) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bridge.srv.connections == 0  # every place given back
    assert threading.active_count() <= before + 1  # every handler's thread; the closer stays

    held = threading.Event()  # hang-ups while Bedrock holds its answer: workers joined
    try:
        for _ in range(SMALL):
            reply = bedrock_fake.stream_reply(text="held")
            reply.hold = held
            bridge.fake.queue.append(reply)
        hung: list[socket.socket] = []
        body = json.dumps(_ask()).encode()
        for _ in range(SMALL):
            sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=5)
            sock.sendall(
                b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                + f"x-api-key: {bridge.token}\r\ncontent-length: {len(body)}\r\n\r\n".encode()
                + body
            )
            hung.append(sock)
        deadline = time.monotonic() + 10
        while len(bridge.fake.received) < SMALL and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(bridge.fake.received) == SMALL
        for sock in hung:
            sock.close()  # Esc, on every place

        def workers() -> list[threading.Thread]:
            return [
                each for each in threading.enumerate() if each.name == "bedrock-bridge-upstream"
            ]

        deadline = time.monotonic() + 15
        while bridge.srv.inflight and time.monotonic() < deadline:
            time.sleep(0.005)
        assert bridge.srv.inflight == 0
        assert workers() == []  # each request ended only once its worker had
    finally:
        held.set()
    bridge.fake.queue.append(bedrock_fake.stream_reply(text="still answering"))
    assert _events(bridge.call("POST", "/v1/messages", _ask()))[-1][0] == "message_stop"


# round 5: a full bridge keeps answering rlx; a cut ends its read on every system


def _held_open(port: int, count: int, *, half: bool = True) -> list[Any]:
    """``count`` connections to ``port``, each sending half a request (or nothing), held."""
    import socket

    held = []
    for _ in range(count):
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        if half:
            sock.sendall(b"POST /v1/messages HTTP/1.1\r\nHost: 127.0.0.1\r\n")
        held.append(sock)
    return held


def _until_turned_away(srv: server.BridgeServer, count: int) -> None:
    deadline = time.monotonic() + 10
    while srv.turned_away < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert srv.turned_away >= count, srv.turned_away


def test_a_full_bridge_still_answers_rlxs_own_calls_on_the_places_it_keeps(
    small_bridge: Bridge,
) -> None:
    bridge = small_bridge
    before = threading.active_count()
    held = _held_open(bridge.srv.port, SMALL)  # every place a turn can have, taken
    try:
        deadline = time.monotonic() + 10
        while threading.active_count() < before + SMALL and time.monotonic() < deadline:
            time.sleep(0.01)
        turn = bridge.call("POST", "/v1/messages", _ask())  # a turn now waits for a place
        assert turn.status == 503 and turn.getheader("x-should-retry") == "true"
        turn.read()
        nonce = "ab" * 16
        proof = bridge.call("GET", f"{server.PROOF}?nonce={nonce}", token=None)
        assert proof.status == 200
        said = json.loads(proof.read())["proof"]
        assert said == server.proof(bridge.token, nonce, bridge.srv.port, os.getpid())
        health = bridge.call("GET", server.HEALTH)
        assert health.status == 200 and json.loads(health.read())["connections"] >= SMALL
        assert bridge.fake.received == []
    finally:
        for sock in held:
            sock.close()


def test_turning_connections_away_never_holds_the_places_kept_for_rlx(
    small_bridge: Bridge,
) -> None:
    bridge = small_bridge
    held = _held_open(bridge.srv.port, SMALL)
    kept = _held_open(bridge.srv.port, server.KEPT_FOR_RLX)  # rlx's places, silent
    past = _held_open(bridge.srv.port, 20, half=False)  # turned away: they never send
    try:
        _until_turned_away(bridge.srv, 20)
        for sock in kept:
            sock.close()  # the kept places come free
        began = time.monotonic()
        while True:  # the next look of rlx's is answered at once, not behind the 20
            health = bridge.call("GET", server.HEALTH)
            if health.status == 200:
                break
            health.read()
            assert time.monotonic() - began < 2, "rlx's call waited behind the turned away"
            time.sleep(0.02)
        assert time.monotonic() - began < 2
    finally:
        for sock in held + past:
            sock.close()


def test_a_full_bridge_says_so_once_in_its_log_and_state_for_the_doctor(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = small_bridge
    written = slot_files.write_state

    def slow_write(*args: Any, **kwargs: Any) -> None:
        time.sleep(0.3)  # the state lands well after the log line, as on a busy runner
        written(*args, **kwargs)

    monkeypatch.setattr(slot_files, "write_state", slow_write)
    held = _held_open(bridge.srv.port, SMALL + server.KEPT_FOR_RLX)
    past = _held_open(bridge.srv.port, 10, half=False)
    try:
        _until_turned_away(bridge.srv, 10)
        log = _until_noted(bridge)
        assert log.count("full:") == 1  # once a minute at most, not once a connection
        assert f"full: {SMALL} connections answered at once" in log
        state = slot_files.read_state(bridge.slot)
        assert state is not None and state.full_at is not None
        assert time.time() - state.full_at < 30
    finally:
        for sock in held + past:
            sock.close()


def _until_noted(bridge: Bridge) -> str:
    """The bridge's log once both halves of its note are there, the log line and the state's
    ``full_at``, in one bounded wait; the log's text."""
    path = slot_files.folder(bridge.slot) / slot_files.LOG

    def log() -> str:
        try:
            return path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""  # nothing logged yet

    def noted() -> bool:
        state = slot_files.read_state(bridge.slot)
        return "full:" in log() and bool(state and state.full_at)

    deadline = time.monotonic() + 10
    while not noted() and time.monotonic() < deadline:
        time.sleep(0.02)
    return log()


def _until_connections(srv: server.BridgeServer, count: int) -> None:
    deadline = time.monotonic() + 10
    while srv.connections < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert srv.connections >= count, srv.connections


def _answered_503(sock: Any, wait: float = 0.0) -> bool:
    """Whether the bridge wrote ``sock`` its 503 and shut its side, by now or within ``wait``
    seconds (the client cannot tell from that whether the bridge still holds the socket:
    :func:`_open_files` can)."""
    if wait:
        sock.settimeout(wait)
    else:
        sock.setblocking(False)
    said = b""
    try:
        while chunk := sock.recv(65536):
            said += chunk
    except (BlockingIOError, TimeoutError):
        return False
    except OSError:
        pass
    return said.startswith(b"HTTP/1.1 503 ")


def _until_the_closer_holds_none(srv: server.BridgeServer) -> None:
    deadline = time.monotonic() + 10
    while getattr(srv._closer, "held", 0) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert getattr(srv._closer, "held", None) == 0, "the closer still holds what it took"


def _open_files() -> int | None:
    """How many files this process holds open (the bridge runs in it); ``None`` where the
    system does not list them (Windows)."""
    for where in ("/dev/fd", "/proc/self/fd"):
        try:
            return len(os.listdir(where))
        except OSError:
            continue
    return None


def _held_however_slow(monkeypatch: pytest.MonkeyPatch) -> None:
    """The places a test fills with half requests stay filled however slowly the machine runs
    the rest of it: no read limit ends one meanwhile."""
    monkeypatch.setattr(server, "KEPT_READ_S", 600.0)
    monkeypatch.setattr(server, "CLIENT_TIMEOUT_S", 600.0)


def test_turned_away_connections_are_closed_however_fast_more_come(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import collections
    import socket

    bridge = small_bridge
    _held_however_slow(monkeypatch)
    held = _held_open(bridge.srv.port, SMALL + server.KEPT_FOR_RLX)
    waiting: collections.deque[tuple[float, Any]] = collections.deque()
    answered: list[bool] = []
    most_held = most_kept_open = 0

    def answered_then_closed(sock: Any) -> bool:
        said = _answered_503(sock, wait=10.0)
        sock.close()
        return said

    try:
        _until_connections(bridge.srv, SMALL + server.KEPT_FOR_RLX)
        base = _open_files()
        for _ in range(120):  # a number of clients, at whatever pace this machine makes them
            sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10)
            waiting.append((time.monotonic(), sock))
            while waiting and time.monotonic() - waiting[0][0] > server.TURN_AWAY_S + 0.75:
                answered.append(answered_then_closed(waiting.popleft()[1]))
            files = _open_files()
            if files is not None and base is not None:  # the bridge's side: all but the clients
                most_kept_open = max(most_kept_open, files - base - len(waiting))
            most_held = max(most_held, getattr(bridge.srv._closer, "held", 0))
            time.sleep(1 / 60)  # up to 60 a second: each sooner than a closer's pass
        while waiting:
            answered.append(answered_then_closed(waiting.popleft()[1]))
        assert len(answered) == 120 and all(answered)
        # each lingers TURN_AWAY_S and a pass: some 20 at 60 a second (fewer when slower), not
        # one more with each that comes, up to the closer's cap
        assert most_kept_open <= 35, f"the bridge kept {most_kept_open} turned-away sockets open"
        assert most_held <= server.TURN_AWAY_QUEUE
        _until_the_closer_holds_none(bridge.srv)  # each place given back
    finally:
        for sock in held + [sock for _, sock in waiting]:
            sock.close()


def test_the_closer_holds_no_more_than_its_cap_however_long_each_lingers(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = small_bridge
    monkeypatch.setattr(server, "TURN_AWAY_QUEUE", 5)
    monkeypatch.setattr(server, "TURN_AWAY_S", 3.0)
    held = _held_open(bridge.srv.port, SMALL + server.KEPT_FOR_RLX)
    past: list[Any] = []
    try:
        _until_connections(bridge.srv, SMALL + server.KEPT_FOR_RLX)
        base = _open_files()
        past = _held_open(bridge.srv.port, 20, half=False)
        _until_turned_away(bridge.srv, 20)
        time.sleep(0.5)  # well within the 3 s each may linger
        assert all(_answered_503(sock) for sock in past)
        files = _open_files()
        if files is not None and base is not None:  # the bridge's side: all but the 20 clients
            assert files - base - 20 <= 5 + 3, "the bridge lingers on more than its cap"
        assert getattr(bridge.srv._closer, "held", None) == 5
    finally:
        for sock in held + past:
            sock.close()


def test_a_kept_place_that_falls_silent_waits_only_what_is_left_of_its_time(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import select
    import socket

    bridge = small_bridge
    monkeypatch.setattr(server, "KEPT_READ_S", 1.0)
    held = _held_open(bridge.srv.port, SMALL)
    sock = None
    try:
        _until_connections(bridge.srv, SMALL)
        sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=5)
        began = time.monotonic()
        sock.sendall(f"GET {server.HEALTH} HTTP/1.1\r\n".encode())
        time.sleep(0.8)
        sock.sendall(b"Host: 127.0.0.1\r\n")  # then nothing: 0.2 s of its time are left
        closed = select.select([sock], [], [], 5.0)[0] and not sock.recv(1024)
        assert closed
        assert time.monotonic() - began < 1.0 + 0.5  # not a whole KEPT_READ_S from the last read
    finally:
        if sock is not None:
            sock.close()
        for each in held:
            each.close()


def test_a_turn_turned_away_on_a_kept_place_is_counted_and_noted(small_bridge: Bridge) -> None:
    bridge = small_bridge
    held = _held_open(bridge.srv.port, SMALL)  # every place a turn can have; the kept ones free
    try:
        _until_connections(bridge.srv, SMALL)
        for _ in range(3):  # the first refusals a fleet meets: exactly full, one after another
            turn = bridge.call("POST", "/v1/messages", _ask())
            assert turn.status == 503
            turn.read()
        assert bridge.srv.turned_away == 3
        log = _until_noted(bridge)
        assert log.count("full:") == 1
        state = slot_files.read_state(bridge.slot)
        assert state is not None and state.full_at is not None
        assert bridge.fake.received == []
    finally:
        for sock in held:
            sock.close()


def test_a_kept_place_gives_the_whole_request_its_time_not_each_read(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import select
    import socket

    bridge = small_bridge
    monkeypatch.setattr(server, "KEPT_READ_S", 1.0)
    held = _held_open(bridge.srv.port, SMALL)
    sock = None
    try:
        _until_connections(bridge.srv, SMALL)
        sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=5)
        head = f"GET {server.HEALTH} HTTP/1.1\r\nHost: 127.0.0.1\r\nx-api-key: ".encode()
        began = time.monotonic()
        closed_after = None
        for byte in head:  # one byte every 0.3 s: each read comes well within KEPT_READ_S
            if time.monotonic() - began > 4.0:
                break
            try:
                sock.sendall(bytes([byte]))
                if select.select([sock], [], [], 0.3)[0] and not sock.recv(1024):
                    closed_after = time.monotonic() - began
                    break
            except OSError:
                closed_after = time.monotonic() - began
                break
        assert closed_after is not None, "a kept place was held past its time, a byte at a time"
        assert closed_after < 1.0 + 1.0
    finally:
        if sock is not None:
            sock.close()
        for each in held:
            each.close()


def test_a_cut_ends_a_read_on_bedrock_that_the_system_does_not_wake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import socket

    monkeypatch.setattr(upstream, "_shut", lambda sock: None)  # the shutdown wakes nothing
    ours, theirs = socket.socketpair()
    try:
        ours.settimeout(upstream.READ_SLICE_S)
        cancel = upstream.Cancel()
        assert cancel.keep_socket(ours)
        reads = upstream._SlicedReads(io.BytesIO(), ours, cancel, 3.0)  # a cut, well before
        timer = threading.Timer(0.3, cancel.cut)
        began = time.monotonic()
        timer.start()
        with pytest.raises(ConnectionAbortedError):
            reads.readinto(bytearray(16))
        assert time.monotonic() - began < 0.3 + 3 * upstream.READ_SLICE_S
        timer.join(5)
        waited = upstream._SlicedReads(
            io.BytesIO(), ours, None, 0.6
        )  # nothing comes: the whole wait, then
        began = time.monotonic()
        with pytest.raises(TimeoutError):
            waited.readinto(bytearray(16))
        assert 0.5 <= time.monotonic() - began < 0.6 + 3 * upstream.READ_SLICE_S
        theirs.sendall(b"frame")
        assert (
            upstream._SlicedReads(io.BytesIO(), ours, upstream.Cancel(), 5.0).readinto(
                bytearray(16)
            )
            == 5
        )
        reads.close()
        waited.close()
    finally:
        ours.close()
        theirs.close()


def test_a_proc_start_naming_the_very_process_counts_its_session_through_a_clock_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import procs

    monkeypatch.setattr(procs, "alive", lambda pid: True)
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    written = sessions / "4242.json"
    token = ""
    monkeypatch.setattr(procs, "inspect", lambda pid: procs.ProcInfo(1, token, "claude"))
    began = {"startedAt": _STARTED * 1000}
    # Linux, the clock stepped an hour on: btime moved with it, startedAt did not
    monkeypatch.setattr(server, "PLATFORM", "linux")
    monkeypatch.setattr(server, "_boot_epoch", lambda: _STARTED - 383.55 + 3600)
    monkeypatch.setattr(server, "_ticks_per_second", lambda: 100)
    token = "bb9d1dac.38355"
    for proc_start, counted in (("38355", True), ("38356", False), ("", False)):
        written.write_text(json.dumps({**began, "procStart": proc_start}), encoding="utf-8")
        assert server.sessions_running(tmp_path) == ([4242] if counted else []), proc_start
    # macOS: ps's start time, the same words (its own spacing), an hour after startedAt
    monkeypatch.setattr(server, "PLATFORM", "darwin")
    monkeypatch.setattr(server, "_utc_offset_s", lambda at: 0.0)
    token = _lstart(_STARTED + 3600)
    for proc_start, counted in (
        (token, True),
        (token.replace(" ", "  ", 1), True),
        (_lstart(_STARTED + 3601), False),
    ):
        written.write_text(json.dumps({**began, "procStart": proc_start}), encoding="utf-8")
        assert server.sessions_running(tmp_path) == ([4242] if counted else []), proc_start
    # Windows: its form has not been seen, so procStart is never taken for the process
    monkeypatch.setattr(server, "PLATFORM", "win32")
    token = str(int((_STARTED + 3600 + 11_644_473_600) * 10_000_000))
    written.write_text(json.dumps({**began, "procStart": token}), encoding="utf-8")
    assert server.sessions_running(tmp_path) == []
    assert not server.same_start({"procStart": token}, token, "win32")
    assert not server.same_start({"procStart": "x" * 65}, "a." + "x" * 65, "linux")


def test_nothing_in_a_session_file_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    pid = os.getppid()  # alive, and not this process
    written = sessions / f"{pid}.json"
    written.write_text("[" * 200_000, encoding="utf-8")  # nested past Python's depth
    assert server.sessions_running(tmp_path) == [pid]
    monkeypatch.setattr(server, "PLATFORM", "darwin")
    long_year = {"procStart": "Thu Jan  1 00:00:00 " + "9" * 5000}
    assert server.session_began(long_year, "darwin") is None
    written.write_text(json.dumps(long_year), encoding="utf-8")
    assert server.sessions_running(tmp_path) == [pid]
    assert server.started_epoch("1" * 5000, "win32") is None
    assert server.started_epoch("ab." + "1" * 5000, "linux") is None


def test_a_stop_whose_asker_hung_up_before_the_answer_still_ends_the_bridge(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = server.Handler._send_json

    def hung_up(self: server.Handler, status: int, data: dict[str, Any], **kwargs: Any) -> None:
        if data == {"ok": True}:
            raise ConnectionResetError("the asker reset the connection")
        sent(self, status, data, **kwargs)

    monkeypatch.setattr(server.Handler, "_send_json", hung_up)
    with contextlib.suppress(OSError, http.client.HTTPException):
        bridge.call("POST", server.STOP, {}).read()
    deadline = time.monotonic() + 5
    while not bridge.srv.ended.is_set() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bridge.srv.ended.is_set()  # never left refusing every turn while it says ok


def test_each_constant_and_field_has_its_own_docstring() -> None:
    import ast
    import inspect

    from aisquare.services.bedrock_bridge import converse

    def said_after(body: list[ast.stmt], name: str) -> str:
        for at, node in enumerate(body):
            target = node.target if isinstance(node, ast.AnnAssign) else None
            if isinstance(target, ast.Name) and target.id == name:
                after = body[at + 1] if at + 1 < len(body) else None
                if isinstance(after, ast.Expr) and isinstance(after.value, ast.Constant):
                    return str(after.value.value)
                return ""
        raise AssertionError(f"no {name}")

    module = ast.parse(inspect.getsource(server)).body
    assert "<pid>.json" in said_after(module, "SESSIONS")
    assert "start tokens" in said_after(module, "PLATFORM")
    assert "<pid>.json" not in said_after(module, "PLATFORM")
    translator = next(
        node
        for node in ast.parse(inspect.getsource(converse)).body
        if isinstance(node, ast.ClassDef) and node.name == "StreamTranslator"
    )
    assert "blocks by kind" in said_after(translator.body, "shape")
    assert "key" in said_after(translator.body, "secrets")


def test_a_silent_connection_holds_a_kept_place_only_a_moment(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = small_bridge
    monkeypatch.setattr(server, "KEPT_READ_S", 0.5)
    held = _held_open(bridge.srv.port, SMALL)
    silent = _held_open(bridge.srv.port, server.KEPT_FOR_RLX, half=False)
    try:
        time.sleep(0.5 + 1.0)  # each kept place let go of its silent connection
        health = bridge.call("GET", server.HEALTH)
        assert health.status == 200
        health.read()
    finally:
        for sock in held + silent:
            sock.close()


def test_a_kept_place_answers_one_request_then_closes(small_bridge: Bridge) -> None:
    import socket

    bridge = small_bridge
    held = _held_open(bridge.srv.port, SMALL)
    try:
        deadline = time.monotonic() + 10
        while bridge.srv.connections < SMALL and time.monotonic() < deadline:
            time.sleep(0.01)
        asked = f"GET {server.PROOF}?nonce={'cd' * 16} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
        sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=5)
        try:
            sock.sendall(asked.encode() * 2)  # two on one connection
            said = _drained(sock)
        finally:
            sock.close()
        assert said.count(b"HTTP/1.1 200 ") == 1, said[:200]
    finally:
        for each in held:
            each.close()


def test_the_bridge_fits_its_places_to_the_files_it_may_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    if sys.platform == "win32":
        pytest.skip("Windows has no open-file limit on sockets")
    import resource

    raised: list[tuple[int, int]] = []
    limits = {"now": (256, 256)}
    monkeypatch.setattr(resource, "getrlimit", lambda which: limits["now"])

    def setrlimit(which: int, wanted: tuple[int, int]) -> None:
        if wanted[0] > limits["now"][1] != resource.RLIM_INFINITY:
            raise ValueError("over the hard limit")
        raised.append(wanted)
        limits["now"] = wanted

    monkeypatch.setattr(resource, "setrlimit", setrlimit)
    spare = 256 - server.KEPT_FOR_RLX - server.TURN_AWAY_QUEUE - server.FILES_OF_ITS_OWN
    assert server.fitted_places() == min(server.MAX_CONNECTIONS, spare // 2)  # stuck at 256
    assert raised == []
    limits["now"] = (256, resource.RLIM_INFINITY)  # macOS from a shell: raised, then all
    assert server.fitted_places() == server.MAX_CONNECTIONS
    assert raised == [(server.FILES_WANTED, resource.RLIM_INFINITY)]
    limits["now"] = (1024, 2048)
    assert server.fitted_places() == min(server.MAX_CONNECTIONS, (2048 - 132) // 2)
    assert server.fitted_places(8) == 8


def test_an_idle_kept_alive_connection_lets_its_place_go(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    bridge = small_bridge
    monkeypatch.setattr(server, "KEEP_ALIVE_S", 1.0, raising=False)
    sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10)
    try:
        sock.sendall(
            f"GET {server.HEALTH} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            f"x-api-key: {bridge.token}\r\n\r\n".encode()
        )
        began = time.monotonic()
        said = _drained(sock)  # the answer, then the bridge's close once the connection idles
        assert said.startswith(b"HTTP/1.1 200 ")
        assert b"keep-alive: timeout=1\r\n" in said.lower()
        assert time.monotonic() - began < 1.0 + 2.0  # closed, not held for the client timeout
    finally:
        sock.close()
    deadline = time.monotonic() + 5
    while bridge.srv.connections and time.monotonic() < deadline:
        time.sleep(0.02)
    assert bridge.srv.connections == 0


# follow-ups after round 6 (reviewer seq 11787): lines no test held, and select's limit


def _one_answer(sock: Any) -> tuple[int, bytes]:
    """The next whole answer on ``sock``, leaving the connection open: (status, body)."""
    response = http.client.HTTPResponse(sock)
    response.begin()
    body = response.read()
    response.close()
    return response.status, body


def test_a_second_request_on_a_kept_alive_connection_gets_the_full_wait_once_begun(
    bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    import socket

    monkeypatch.setattr(server, "KEEP_ALIVE_S", 0.5, raising=False)
    line = f"GET {server.HEALTH} HTTP/1.1\r\n".encode()
    rest = f"Host: 127.0.0.1\r\nx-api-key: {bridge.token}\r\n\r\n".encode()
    sock = socket.create_connection(("127.0.0.1", bridge.srv.port), timeout=10)
    try:
        sock.sendall(line + rest)
        assert _one_answer(sock)[0] == 200
        sock.sendall(line)  # the next request begins within KEEP_ALIVE_S...
        time.sleep(2 * server.KEEP_ALIVE_S)  # ...and the rest comes slower, as a busy client's
        sock.sendall(rest)
        try:
            status, body = _one_answer(sock)
        except (http.client.HTTPException, OSError):
            pytest.fail("a begun request was held to the wait between two requests")
        assert status == 200
        assert json.loads(body)["ok"] is True
    finally:
        sock.close()


def _failing_note(srv: server.BridgeServer, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The bridge's note made to fail (a state file that cannot be written, say); when each
    was tried."""
    tried: list[float] = []

    def note_full() -> None:
        tried.append(time.monotonic())
        raise OSError("the state file cannot be written")

    monkeypatch.setattr(srv, "note_full", note_full)
    return tried


def test_a_note_that_fails_never_stops_the_closer(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = small_bridge
    tried = _failing_note(bridge.srv, monkeypatch)
    _held_however_slow(monkeypatch)
    held = _held_open(bridge.srv.port, SMALL + server.KEPT_FOR_RLX)
    past: list[Any] = []
    try:
        _until_connections(bridge.srv, SMALL + server.KEPT_FOR_RLX)
        for count in (5, 10):  # the first ones with the note that failed, then more
            more = _held_open(bridge.srv.port, 5, half=False)
            past += more
            _until_turned_away(bridge.srv, count)
            assert all(_answered_503(sock, wait=10.0) for sock in more)
            _until_the_closer_holds_none(bridge.srv)  # each closed after its linger
        assert len(tried) == 1
    finally:
        for sock in held + past:
            sock.close()


def test_a_note_that_fails_never_stops_a_kept_places_503(
    small_bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = small_bridge
    tried = _failing_note(bridge.srv, monkeypatch)
    held = _held_open(bridge.srv.port, SMALL)  # every place a turn can have; the kept ones free
    try:
        _until_connections(bridge.srv, SMALL)
        try:
            turn = bridge.call("POST", "/v1/messages", _ask())
        except (http.client.HTTPException, OSError):
            pytest.fail("a note that failed dropped the 503 a kept place owes")
        assert turn.status == 503 and turn.getheader("x-should-retry") == "true"
        turn.read()
        assert bridge.srv.turned_away == 1 and len(tried) == 1
        assert bridge.fake.received == []
    finally:
        for sock in held:
            sock.close()


def test_a_connection_numbered_1024_or_more_is_not_taken_for_a_hang_up() -> None:
    if sys.platform == "win32":
        pytest.skip("file numbers are POSIX's; select on Windows takes any socket")
    import fcntl
    import resource
    import socket

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < 1100:
        if hard != resource.RLIM_INFINITY and hard < 1100:
            pytest.skip(f"this process may open {hard} files, and the test needs 1100")
        resource.setrlimit(resource.RLIMIT_NOFILE, (1100, hard))
    ours, theirs = socket.socketpair()
    high: socket.socket | None = None
    try:
        high = socket.socket(fileno=fcntl.fcntl(ours.fileno(), fcntl.F_DUPFD, 1024))
        assert high.fileno() >= 1024
        handler = cast(server.Handler, type("Held", (), {"connection": high})())
        assert server.Handler._client_left(handler) is False  # there, and quiet
        theirs.sendall(b"GET")
        assert server.Handler._client_left(handler) is False  # a next request: no hang-up
        assert ours.recv(3) == b"GET"
        theirs.close()
        assert server.Handler._client_left(handler) is True  # gone now
    finally:
        for each in (high, ours, theirs):
            if each is not None:
                each.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
