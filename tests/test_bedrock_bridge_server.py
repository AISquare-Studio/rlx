"""The bridge's server end to end in this process, against the fake Bedrock on loopback.

What Claude Code relies on: a request without the slot's token is refused, the bridge listens
on 127.0.0.1 alone, a streamed reply comes in the Messages API's order (with pings while Ergo
reasons in silence), each Bedrock error comes back under the status Claude Code acts on, and
the slot's Bedrock key is never in a reply, an error, the log or the state file.
"""

from __future__ import annotations

import http.client
import json
import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from aisquare.services.bedrock_bridge import server, slot_files
from tests import bedrock_fake
from tests.bedrock_fake import FAKE_KEY, FakeBedrock, Reply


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


def _slot(tmp_path: Path, endpoint: str, *, idle: float = 600.0) -> tuple[Path, str]:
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
            endpoint=endpoint,
            idle_seconds=idle,
        ),
    )
    return slot, slot_files.ensure_token(slot)


@pytest.fixture
def fake() -> Iterator[FakeBedrock]:
    with FakeBedrock() as running:
        yield running


@pytest.fixture
def bridge(tmp_path: Path, fake: FakeBedrock) -> Iterator[Bridge]:
    slot, token = _slot(tmp_path, fake.url)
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
    assert response.status == 401
    assert body["error"]["type"] == "authentication_error"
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
    assert response.getheader("request-id") == bedrock_fake.Reply().request_id
    assert events[0][1]["message"]["id"] == f"msg_bdrk_{bedrock_fake.Reply().request_id}"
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
    assert body["request_id"] == bedrock_fake.Reply().request_id
    assert response.getheader("request-id") == bedrock_fake.Reply().request_id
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
    assert response.status == 401
    assert response.getheader("x-should-retry") == "false"
    assert body["error"]["type"] == "authentication_error"
    assert "re-key the Amazon Ergo slot" in body["error"]["message"]
    state = slot_files.read_state(bridge.slot)
    assert state is not None and state.last_error is not None
    assert state.last_error.startswith("401: ")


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
    assert (response.status, body["error"]["type"]) == (403, "permission_error")
    assert response.getheader("x-should-retry") == "false"
    assert "bedrock:InvokeModelWithResponseStream" in body["error"]["message"]


def test_a_bedrock_that_cannot_be_reached_is_a_502_claude_code_retries(tmp_path: Path) -> None:
    closed = FakeBedrock()
    url = closed.url
    closed.server_close()  # nothing listens there now
    slot, token = _slot(tmp_path, url)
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
    assert response.status == 401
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
    slot, _ = _slot(tmp_path, fake.url)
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
    slot, _ = _slot(tmp_path, fake.url)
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
    slot, _ = _slot(tmp_path, fake.url, idle=0.2)
    thread = _serving(slot)
    _until_listening(slot)
    thread.join(timeout=20)
    assert not thread.is_alive()
    state = slot_files.read_state(slot)
    assert state is not None and state.pid == 0
    assert "idle for" in (slot_files.folder(slot) / slot_files.LOG).read_text(encoding="utf-8")


def test_it_ends_when_its_slot_is_forgotten(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, _ = _slot(tmp_path, fake.url, idle=600)
    thread = _serving(slot)
    _until_listening(slot)
    (slot_files.folder(slot) / slot_files.CONFIG).unlink()
    thread.join(timeout=60)
    assert not thread.is_alive()


def test_it_ends_when_asked_with_its_token(tmp_path: Path, fake: FakeBedrock) -> None:
    slot, token = _slot(tmp_path, fake.url, idle=600)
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
    slot, _ = _slot(tmp_path, fake.url)
    slot_files.token_file(slot).unlink()
    assert server.serve_slot(slot) == 2
