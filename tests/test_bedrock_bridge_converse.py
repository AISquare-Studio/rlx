"""Every row of the Messages ⇄ Converse mapping, both directions, and the stream's order.

The bridge (``services.bedrock_bridge.converse``) is what lets Claude Code run Amazon Ergo on
Bedrock: a row mapped wrong is a request Bedrock refuses (a ``temperature`` Ergo rejects, a
``maxTokens`` under its floor, a history that changed under a signature) or a reply Claude Code
misreads (a block out of order, a usage it cannot count, a tool call it never sees). The
recorded replies are ``tests/fixtures/bedrock_converse``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from typing import Any

import pytest

from aisquare.services.bedrock_bridge import converse, eventstream
from aisquare.services.bedrock_bridge.eventstream import Message
from tests import bedrock_fake


@pytest.fixture(autouse=True)
def _threads_given_back() -> Iterator[None]:
    yield from bedrock_fake.threads_given_back()


FIXTURES = (
    "stream_reasoning_text",
    "stream_two_tools",
    "stream_redacted",
    "stream_throttled_midway",
)


def _event(event_type: str, payload: dict[str, Any]) -> Message:
    return eventstream.decode(bedrock_fake.frame(event_type, payload))


def _translated(
    frames: list[Message], names: dict[str, str] | None = None
) -> list[tuple[str, dict[str, Any]]]:
    translator = converse.StreamTranslator("global.amazon.ergo-1.0", names or {})
    return list(converse.stream_events(translator, iter(frames)))


def _replayed(name: str) -> list[tuple[str, dict[str, Any]]]:
    reply = bedrock_fake.load(name)
    frames = [_event(kind, payload) for kind, payload in reply.events]
    if reply.exception is not None:
        frames.append(eventstream.decode(bedrock_fake.exception_frame(*reply.exception)))
    return _translated(frames)


def _request(**fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "ergo",
        "max_tokens": 32000,
        "messages": [{"role": "user", "content": "hi"}],
    }
    body.update(fields)
    return converse.request(body).body


def _delta(index: int, delta: dict[str, Any]) -> Message:
    return _event("contentBlockDelta", {"contentBlockIndex": index, "delta": delta})


# --- request: Messages → Converse -----------------------------------------------------------


def test_a_system_string_becomes_one_text_block() -> None:
    assert _request(system="You are Claude Code.")["system"] == [{"text": "You are Claude Code."}]


def test_system_blocks_keep_their_text_and_a_cache_control_becomes_a_cache_point_after_it() -> None:
    system = [
        {"type": "text", "text": "billing header"},
        {
            "type": "text",
            "text": "You are Claude Code.",
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        },
        {"type": "text", "text": ""},
    ]
    assert _request(system=system)["system"] == [
        {"text": "billing header"},
        {"text": "You are Claude Code."},
        {"cachePoint": {"type": "default"}},
    ]


def test_a_user_string_and_text_blocks_become_text_and_an_empty_text_is_dropped_not_filled() -> (
    None
):
    sent = _request(
        messages=[
            {
                "role": "user",
                "content": [{"type": "text", "text": "one"}, {"type": "text", "text": ""}],
            }
        ]
    )
    assert sent["messages"] == [{"role": "user", "content": [{"text": "one"}]}]
    assert _request()["messages"] == [{"role": "user", "content": [{"text": "hi"}]}]


def test_an_image_or_a_pdf_becomes_a_note_and_a_text_document_its_text() -> None:
    pdf = {"type": "base64", "media_type": "application/pdf", "data": "JVBE"}
    sent = _request(
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "data": "AAAA"}},
                    {"type": "document", "source": pdf},
                    {"type": "document", "source": {"type": "text", "data": "plain words"}},
                ],
            }
        ]
    )
    assert sent["messages"][0]["content"] == [
        {"text": "[image omitted: this model reads text only]"},
        {"text": "[document omitted: this model reads text only]"},
        {"text": "plain words"},
    ]
    assert "AAAA" not in json.dumps(sent)


def _turn_with_tool() -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": "read it"},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "Need the file.", "signature": "c2ln"},
                {"type": "text", "text": "Reading."},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "Read",
                    "input": {"file_path": "/w/a.py"},
                },
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "print(1)\n"}],
        },
    ]


READ_TOOL = [{"name": "Read", "input_schema": {"type": "object"}}]


def test_tool_use_thinking_and_tool_result_map_block_for_block_ids_unchanged() -> None:
    sent = _request(messages=_turn_with_tool(), tools=READ_TOOL)
    assert sent["messages"][1] == {
        "role": "assistant",
        "content": [
            {
                "reasoningContent": {
                    "reasoningText": {"text": "Need the file.", "signature": "c2ln"}
                }
            },
            {"text": "Reading."},
            {
                "toolUse": {
                    "toolUseId": "toolu_1",
                    "name": "Read",
                    "input": {"file_path": "/w/a.py"},
                }
            },
        ],
    }
    assert sent["messages"][2] == {
        "role": "user",
        "content": [{"toolResult": {"toolUseId": "toolu_1", "content": [{"text": "print(1)\n"}]}}],
    }


def test_a_tool_result_marked_is_error_leads_with_tool_error_and_sends_no_status() -> None:
    messages = _turn_with_tool()
    messages[2]["content"][0]["is_error"] = True
    result = _request(messages=messages, tools=READ_TOOL)["messages"][2]["content"][0]
    assert result["toolResult"]["content"] == [{"text": "[tool error]"}, {"text": "print(1)\n"}]
    assert "status" not in result["toolResult"]


def test_tool_result_contents_keep_text_and_say_everything_else_as_text() -> None:
    messages = _turn_with_tool()
    search = {
        "type": "search_result",
        "title": "T",
        "source": "https://s",
        "content": [{"type": "text", "text": "body"}],
    }
    messages[2]["content"] = [
        {
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": [
                {"type": "text", "text": "line"},
                {"type": "image", "source": {}},
                search,
                {"type": "tool_reference", "tool_name": "mcp__x__y"},
            ],
        },
        {"type": "tool_result", "tool_use_id": "toolu_2", "content": ""},
        {"type": "tool_result", "tool_use_id": "toolu_3", "content": [], "is_error": True},
    ]
    blocks = _request(messages=messages, tools=READ_TOOL)["messages"][2]["content"]
    assert blocks[0]["toolResult"]["content"] == [
        {"text": "line"},
        {"text": "[image omitted: this model reads text only]"},
        {"text": "T\nhttps://s\nbody"},
        {"text": "tool loaded: mcp__x__y"},
    ]
    assert blocks[1]["toolResult"]["content"] == [{"text": "(no output)"}]
    assert blocks[2]["toolResult"]["content"] == [{"text": "[tool error]"}, {"text": "(no output)"}]


def test_a_thinking_block_without_a_signature_is_sent_without_one() -> None:
    messages = _turn_with_tool()
    messages[1]["content"][0] = {"type": "thinking", "thinking": "unsigned", "signature": ""}
    blocks = _request(messages=messages, tools=READ_TOOL)["messages"][1]["content"]
    assert blocks[0] == {"reasoningContent": {"reasoningText": {"text": "unsigned"}}}


def test_redacted_thinking_passes_through_as_redacted_content() -> None:
    messages = _turn_with_tool()
    messages[1]["content"][0] = {"type": "redacted_thinking", "data": "b3BhcXVl"}
    blocks = _request(messages=messages, tools=READ_TOOL)["messages"][1]["content"]
    assert blocks[0] == {"reasoningContent": {"redactedContent": "b3BhcXVl"}}


def test_server_tool_blocks_in_history_are_dropped() -> None:
    messages = _turn_with_tool()
    messages[1]["content"].append(
        {"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {}}
    )
    messages[2]["content"].append(
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_1", "content": []}
    )
    assert "srvtoolu_1" not in json.dumps(_request(messages=messages, tools=READ_TOOL))


def test_tools_become_tool_specs_and_a_tool_cache_control_makes_no_point() -> None:
    schema = {"type": "object", "properties": {"file_path": {"type": "string"}}}
    tools = [
        {
            "name": "Read",
            "description": "Reads a file",
            "input_schema": schema,
            "cache_control": {"type": "ephemeral"},
        },
        {
            "name": "Bash",
            "description": "",
            "input_schema": {"type": "object"},
            "defer_loading": True,
            "strict": True,
        },
        {"type": "code_execution_20250825", "name": "code_execution"},
    ]
    config = _request(tools=tools)["toolConfig"]
    assert config["tools"] == [
        {
            "toolSpec": {
                "name": "Read",
                "inputSchema": {"json": schema},
                "description": "Reads a file",
            }
        },
        {"toolSpec": {"name": "Bash", "inputSchema": {"json": {"type": "object"}}}},
    ]
    assert "cachePoint" not in json.dumps(config)


def test_web_search_and_the_advisor_are_refused_in_the_words_claude_code_recovers_from() -> None:
    with pytest.raises(converse.Refused, match="web search is not available on Amazon Bedrock"):
        _request(tools=[{"type": "web_search_20250305", "name": "web_search"}])
    with pytest.raises(converse.Refused, match="Input tag 'advisor_20260301'"):
        _request(tools=[{"type": "advisor_20260301", "name": "advisor"}])


def test_a_tool_name_converse_refuses_gets_a_short_form_mapped_back_in_the_reply() -> None:
    long_name = "mcp__a_very_long_server_name_for_tests__" + "x" * 40
    dotted = "mcp__srv__do.thing"
    translated = converse.request(
        {
            "messages": [{"role": "user", "content": "go"}],
            "tools": [
                {"name": long_name, "input_schema": {}},
                {"name": dotted, "input_schema": {}},
                {"name": "Read", "input_schema": {}},
            ],
            "tool_choice": {"type": "tool", "name": dotted},
        }
    )
    wire = [tool["toolSpec"]["name"] for tool in translated.body["toolConfig"]["tools"]]
    assert all(converse.TOOL_NAME.match(name) for name in wire)
    assert wire[2] == "Read"
    assert translated.names == {wire[0]: long_name, wire[1]: dotted}
    assert translated.body["toolConfig"]["toolChoice"] == {"tool": {"name": wire[1]}}
    assert converse.wire_name(dotted) == wire[1]  # the same every time
    start = {"contentBlockIndex": 0, "start": {"toolUse": {"toolUseId": "t1", "name": wire[1]}}}
    events = _translated(
        [
            _event("contentBlockStart", start),
            _delta(0, {"toolUse": {"input": "{}"}}),
            _event("contentBlockStop", {"contentBlockIndex": 0}),
            _event("messageStop", {"stopReason": "tool_use"}),
        ],
        dict(translated.names),
    )
    assert events[1][1]["content_block"]["name"] == dotted
    use = {"toolUse": {"toolUseId": "t2", "name": wire[0], "input": {}}}
    reply = {"output": {"message": {"content": [use]}}, "stopReason": "tool_use"}
    assert converse.message(reply, "m", translated.names)["content"][0]["name"] == long_name


def test_two_long_tool_names_that_share_their_start_get_two_wire_names() -> None:
    shared = "mcp__a_server_with_a_long_name__" + "y" * 40
    first, second = shared + "_read", shared + "_write"
    wire = {converse.wire_name(first), converse.wire_name(second)}
    assert len(wire) == 2
    assert all(converse.TOOL_NAME.match(name) for name in wire)
    translated = converse.request(
        {
            "messages": [{"role": "user", "content": "go"}],
            "tools": [{"name": first, "input_schema": {}}, {"name": second, "input_schema": {}}],
        }
    )
    assert sorted(translated.names.values()) == [first, second]


def test_a_tool_call_in_the_history_goes_under_the_name_its_spec_was_given() -> None:
    dotted = "mcp__srv__do.thing"
    history = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "toolu_1", "name": dotted, "input": {}}],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "done"}],
        },
    ]
    for tools in ([{"name": dotted, "input_schema": {}}], None):
        asked: dict[str, Any] = {"messages": history}
        if tools is not None:
            asked["tools"] = tools
        body = converse.request(asked).body
        [use] = [
            block["toolUse"]
            for turn in body["messages"]
            for block in turn["content"]
            if "toolUse" in block
        ]
        specs = [tool["toolSpec"]["name"] for tool in body["toolConfig"]["tools"]]
        assert use["name"] == converse.wire_name(dotted) != dotted
        assert use["name"] in specs


@pytest.mark.parametrize(
    ("choice", "expected"),
    [
        ({"type": "auto"}, {"auto": {}}),
        ({"type": "any"}, {"any": {}}),
        ({"type": "tool", "name": "Read"}, {"tool": {"name": "Read"}}),
    ],
)
def test_tool_choice_maps(choice: dict[str, Any], expected: Any) -> None:
    assert _request(tools=READ_TOOL, tool_choice=choice)["toolConfig"]["toolChoice"] == expected


def test_tool_choice_none_sends_no_tools_unless_the_history_needs_them() -> None:
    assert "toolConfig" not in _request(tools=READ_TOOL, tool_choice={"type": "none"})
    kept = _request(messages=_turn_with_tool(), tools=READ_TOOL, tool_choice={"type": "none"})
    assert "toolChoice" not in kept["toolConfig"]
    assert kept["toolConfig"]["tools"][0]["toolSpec"]["name"] == "Read"


def test_a_history_with_tool_calls_and_no_tools_offered_gets_one_spec_per_name_it_used() -> None:
    assert _request(messages=_turn_with_tool())["toolConfig"] == {
        "tools": [{"toolSpec": {"name": "Read", "inputSchema": {"json": {"type": "object"}}}}]
    }


def test_no_tools_and_no_tool_calls_send_no_tool_config() -> None:
    assert "toolConfig" not in _request()


@pytest.mark.parametrize(
    ("asked", "sent"), [(1, 8192), (32000, 32000), (500_000, 131_072), (None, 8192)]
)
def test_max_tokens_is_held_between_ergos_floor_and_ceiling(asked: int | None, sent: int) -> None:
    body: dict[str, Any] = {"messages": [{"role": "user", "content": "hi"}]}
    if asked is not None:
        body["max_tokens"] = asked
    assert converse.request(body).body["inferenceConfig"]["maxTokens"] == sent


def test_stop_sequences_pass_through_only_when_there_are_some() -> None:
    assert _request(stop_sequences=["</done>"])["inferenceConfig"]["stopSequences"] == ["</done>"]
    assert "stopSequences" not in _request(stop_sequences=[])["inferenceConfig"]


@pytest.mark.parametrize("effort", ["low", "medium", "high", "xhigh", "max"])
def test_each_effort_becomes_the_same_reasoning_config(effort: str) -> None:
    sent = _request(output_config={"effort": effort})
    assert sent["additionalModelRequestFields"] == {"reasoning_config": effort}


@pytest.mark.parametrize(
    "output_config", [None, {}, {"effort": "minimal"}, {"effort": "none"}, {"effort": 3}]
)
def test_no_effort_ergo_knows_sends_none_and_bedrocks_default_holds(output_config: Any) -> None:
    fields = {} if output_config is None else {"output_config": output_config}
    assert "additionalModelRequestFields" not in _request(**fields)


def test_sampling_fields_ergo_refuses_and_anthropic_only_fields_are_dropped() -> None:
    sent = _request(
        temperature=1,
        top_p=0.9,
        top_k=5,
        metadata={"user_id": "x"},
        thinking={"type": "disabled"},
        context_management={"edits": []},
        service_tier="auto",
        stream=True,
    )
    assert set(sent) == {"messages", "inferenceConfig"}
    assert set(sent["inferenceConfig"]) == {"maxTokens"}


def test_consecutive_messages_of_one_role_merge_with_tool_results_first_and_empties_dropped() -> (
    None
):
    sent = _request(
        messages=[
            {"role": "user", "content": "one"},
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}],
            },
            {"role": "user", "content": [{"type": "text", "text": "note first"}]},
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
            },
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "three"},
        ],
        tools=READ_TOOL,
    )
    assert [turn["role"] for turn in sent["messages"]] == ["user", "assistant", "user"]
    assert sent["messages"][2]["content"] == [
        {"toolResult": {"toolUseId": "t1", "content": [{"text": "ok"}]}},
        {"text": "note first"},
        {"text": "three"},
    ]


def test_a_system_entry_becomes_user_text_where_it_stands_merged_with_its_run() -> None:
    sent = _request(
        messages=[
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "answer"},
            {"role": "system", "content": "a reminder"},
            {"role": "user", "content": "second"},
            {"role": "system", "content": [{"type": "text", "text": "trailing"}]},
        ]
    )
    assert sent["messages"] == [
        {"role": "user", "content": [{"text": "first"}]},
        {"role": "assistant", "content": [{"text": "answer"}]},
        {
            "role": "user",
            "content": [{"text": "a reminder"}, {"text": "second"}, {"text": "trailing"}],
        },
    ]


def test_at_most_four_cache_points_the_systems_and_the_latest() -> None:
    marked = {"cache_control": {"type": "ephemeral"}}
    system = [{"type": "text", "text": "s1", **marked}, {"type": "text", "text": "s2", **marked}]
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "u1", **marked}]},
        {"role": "assistant", "content": [{"type": "text", "text": "a1", **marked}]},
        {"role": "user", "content": [{"type": "text", "text": "u2", **marked}]},
    ]
    sent = _request(system=system, messages=messages)
    point = {"cachePoint": {"type": "default"}}
    assert sent["system"] == [{"text": "s1"}, point, {"text": "s2"}]
    assert [block for turn in sent["messages"] for block in turn["content"]] == [
        {"text": "u1"},
        point,
        {"text": "a1"},
        point,
        {"text": "u2"},
        point,
    ]
    assert json.dumps(sent).count("cachePoint") == converse.MAX_CACHE_POINTS


def test_a_cache_point_on_a_message_that_merges_into_another_is_kept() -> None:
    sent = _request(
        messages=[
            {"role": "user", "content": "one"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "two", "cache_control": {"type": "ephemeral"}}
                ],
            },
        ]
    )
    assert sent["messages"][0]["content"] == [
        {"text": "one"},
        {"text": "two"},
        {"cachePoint": {"type": "default"}},
    ]


def test_the_same_history_always_translates_to_the_same_bytes() -> None:
    body = {
        "system": [{"type": "text", "text": "sys", "cache_control": {"type": "ephemeral"}}],
        "messages": _turn_with_tool(),
        "tools": [*READ_TOOL, {"name": "x.y", "input_schema": {}}],
        "output_config": {"effort": "high"},
    }
    first = json.dumps(converse.request(json.loads(json.dumps(body))).body)
    second = json.dumps(converse.request(json.loads(json.dumps(body))).body)
    assert first == second


def test_a_request_with_no_message_is_refused_in_words() -> None:
    with pytest.raises(converse.Refused, match="no message"):
        converse.request({"messages": [{"role": "user", "content": ""}]})


def test_the_path_names_the_profile_url_encoded_for_each_api() -> None:
    assert (
        converse.path("global.amazon.ergo-1.0", stream=True)
        == "/model/global.amazon.ergo-1.0/converse-stream"
    )
    assert converse.path("us.amazon.ergo-1.0", stream=False) == "/model/us.amazon.ergo-1.0/converse"
    assert converse.path("a/b:c", stream=False) == "/model/a%2Fb%3Ac/converse"


# --- reply: Converse → Messages ---------------------------------------------------------------


def test_a_whole_converse_reply_becomes_a_message_block_for_block_with_its_usage_and_id() -> None:
    reply = bedrock_fake.load("converse_tool").whole
    assert reply is not None
    request_id = "0f3c1d2e-aaaa-bbbb-cccc-000000000001"
    message = converse.message(reply, "ergo-asked", request_id=request_id)
    assert message["id"] == f"msg_bdrk_{request_id}"
    assert message["model"] == "ergo-asked"
    assert message["content"] == [
        {
            "type": "thinking",
            "thinking": "Need the file.",
            "signature": "RXJnb1NpZ25hdHVyZS1maXh0dXJlLTAwMw==",
        },
        {"type": "text", "text": "Reading it."},
        {
            "type": "tool_use",
            "id": "tooluse_ergo_fixture_c",
            "name": "Read",
            "input": {"file_path": "/work/c.py"},
        },
    ]
    assert message["stop_reason"] == "tool_use"
    assert message["usage"] == {
        "input_tokens": 900,
        "output_tokens": 30,
        "cache_read_input_tokens": 1024,
        "cache_creation_input_tokens": 1000,
    }


def test_redacted_reasoning_in_a_whole_reply_becomes_redacted_thinking() -> None:
    content = [{"reasoningContent": {"redactedContent": "eA=="}}]
    reply = {"output": {"message": {"content": content}}, "stopReason": "end_turn"}
    assert converse.message(reply, "m")["content"] == [
        {"type": "redacted_thinking", "data": "eA=="}
    ]


ER2_STOP_REASONS = {
    # ER2 2.4, written out: the oracle is the spec's table, never converse.STOP_REASONS itself
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
    "model_context_window_exceeded": "model_context_window_exceeded",
    "guardrail_intervened": "refusal",
    "content_filtered": "refusal",
    "malformed_tool_use": "tool_use",
}


@pytest.mark.parametrize(("bedrock", "anthropic"), sorted(ER2_STOP_REASONS.items()))
def test_each_converse_stop_reason_maps_as_er2_says(bedrock: str, anthropic: str) -> None:
    assert converse.stop_reason(bedrock) == anthropic


def test_malformed_tool_use_is_tool_use_and_malformed_output_is_an_error() -> None:
    assert converse.stop_reason("malformed_tool_use") == "tool_use"
    with pytest.raises(converse.Failed) as failed:
        converse.stop_reason("malformed_model_output")
    assert failed.value.kind == "api_error"


def test_an_unknown_stop_reason_is_end_turn() -> None:
    assert converse.stop_reason("something_new") == "end_turn"


def test_a_whole_reply_with_a_tool_call_written_as_text_is_an_error() -> None:
    content = [{"text": 'x <ctrl3>{"name": "Bash"}<ctrl4>'}]
    reply = {"output": {"message": {"content": content}}, "stopReason": "end_turn"}
    with pytest.raises(converse.Failed, match="tool call as text"):
        converse.message(reply, "m")


# --- the stream -------------------------------------------------------------------------------


def _shape(events: list[tuple[str, dict[str, Any]]]) -> list[str]:
    said: list[str] = []
    for name, data in events:
        if name == "content_block_start":
            said.append(f"start {data['index']} {data['content_block']['type']}")
        elif name == "content_block_delta":
            said.append(f"delta {data['index']} {data['delta']['type']}")
        elif name == "content_block_stop":
            said.append(f"stop {data['index']}")
        else:
            said.append(name)
    return said


def _joined(events: list[tuple[str, dict[str, Any]]], key: str) -> str:
    return "".join(d["delta"].get(key, "") for n, d in events if n == "content_block_delta")


def test_a_streamed_reasoning_and_text_reply_comes_in_the_messages_apis_order() -> None:
    events = _replayed("stream_reasoning_text")
    assert _shape(events) == [
        "message_start",
        "start 0 thinking",
        "delta 0 thinking_delta",
        "delta 0 thinking_delta",
        "delta 0 signature_delta",
        "stop 0",
        "start 1 text",
        "delta 1 text_delta",
        "stop 1",
        "message_delta",
        "message_stop",
    ]
    assert _joined(events, "thinking") == "The user wants a greeting. Keep it short."
    assert _joined(events, "text") == "Hello, world."
    final = events[-2][1]
    assert final["delta"] == {"stop_reason": "end_turn", "stop_sequence": None}
    assert final["usage"] == {
        "input_tokens": 2100,
        "output_tokens": 57,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 4096,
    }
    assert events[0][1]["message"]["model"] == "global.amazon.ergo-1.0"


def test_a_multi_tool_turn_streams_each_call_in_its_own_block_and_its_partial_json_adds_up() -> (
    None
):
    events = _replayed("stream_two_tools")
    assert _shape(events) == [
        "message_start",
        "start 0 thinking",
        "delta 0 thinking_delta",
        "delta 0 signature_delta",
        "stop 0",
        "start 1 text",
        "delta 1 text_delta",
        "stop 1",
        "start 2 tool_use",
        "delta 2 input_json_delta",
        "delta 2 input_json_delta",
        "stop 2",
        "start 3 tool_use",
        "delta 3 input_json_delta",
        "delta 3 input_json_delta",
        "stop 3",
        "message_delta",
        "message_stop",
    ]
    calls: dict[int, dict[str, Any]] = {}
    for name, data in events:
        if name == "content_block_start" and data["content_block"]["type"] == "tool_use":
            calls[data["index"]] = {"block": data["content_block"], "json": ""}
        elif name == "content_block_delta" and data["delta"]["type"] == "input_json_delta":
            calls[data["index"]]["json"] += data["delta"]["partial_json"]
    found = [(c["block"]["id"], c["block"]["name"], json.loads(c["json"])) for c in calls.values()]
    assert found == [
        ("tooluse_ergo_fixture_a", "Read", {"file_path": "/work/a.py"}),
        ("tooluse_ergo_fixture_b", "Read", {"file_path": "/work/b.py", "limit": 20}),
    ]
    assert all(c["block"]["input"] == {} for c in calls.values())
    assert events[-2][1]["delta"]["stop_reason"] == "tool_use"
    assert events[-2][1]["usage"]["cache_creation_input_tokens"] == 2048


def test_redacted_reasoning_streams_as_one_whole_block_and_max_tokens_stops() -> None:
    events = _replayed("stream_redacted")
    assert _shape(events) == [
        "message_start",
        "start 0 redacted_thinking",
        "stop 0",
        "start 1 text",
        "delta 1 text_delta",
        "stop 1",
        "message_delta",
        "message_stop",
    ]
    assert events[1][1]["content_block"] == {
        "type": "redacted_thinking",
        "data": "b3BhcXVlLXJlYXNvbmluZy1maXh0dXJl",
    }
    assert events[-2][1]["delta"]["stop_reason"] == "max_tokens"


def test_redacted_reasoning_in_three_chunks_is_joined_as_bytes_not_as_base64_text() -> None:
    whole = b"opaque reasoning bytes, 31 long"
    pieces = [whole[:7], whole[7:20], whole[20:]]
    frames = [
        _delta(0, {"reasoningContent": {"redactedContent": base64.b64encode(p).decode()}})
        for p in pieces
    ]
    frames += [
        _event("contentBlockStop", {"contentBlockIndex": 0}),
        _event("messageStop", {"stopReason": "end_turn"}),
    ]
    events = _translated(frames)
    assert events[1][1]["content_block"]["data"] == base64.b64encode(whole).decode()


def test_three_parallel_tool_calls_each_get_their_own_index() -> None:
    tools = [(f"tooluse_{n}", "Bash", {"command": f"echo {n}"}) for n in range(3)]
    reply = bedrock_fake.stream_reply(tools=tools)
    events = _translated([_event(kind, payload) for kind, payload in reply.events])
    starts = [
        d["index"]
        for n, d in events
        if n == "content_block_start" and d["content_block"]["type"] == "tool_use"
    ]
    assert starts == [1, 2, 3]


def test_a_tool_call_with_no_input_gets_an_empty_object() -> None:
    start = {"contentBlockIndex": 0, "start": {"toolUse": {"toolUseId": "t", "name": "Read"}}}
    events = _translated(
        [
            _event("contentBlockStart", start),
            _event("contentBlockStop", {"contentBlockIndex": 0}),
            _event("messageStop", {"stopReason": "tool_use"}),
        ]
    )
    assert _shape(events)[1:4] == ["start 0 tool_use", "delta 0 input_json_delta", "stop 0"]
    assert events[2][1]["delta"]["partial_json"] == "{}"


def test_a_thinking_block_that_got_no_signature_gets_an_empty_one_before_it_stops() -> None:
    events = _translated(
        [
            _delta(0, {"reasoningContent": {"text": "hmm"}}),
            _event("contentBlockStop", {"contentBlockIndex": 0}),
            _event("messageStop", {"stopReason": "end_turn"}),
        ]
    )
    assert _shape(events)[1:5] == [
        "start 0 thinking",
        "delta 0 thinking_delta",
        "delta 0 signature_delta",
        "stop 0",
    ]
    assert events[3][1]["delta"]["signature"] == ""


def test_a_delta_at_another_index_closes_the_open_block_first() -> None:
    events = _translated(
        [
            _delta(0, {"text": "first block of text, long enough"}),
            _delta(1, {"text": "second block of text, long enough"}),
            _delta(0, {"text": " late"}),
            _event("messageStop", {"stopReason": "end_turn"}),
        ]
    )
    assert _shape(events) == [
        "message_start",
        "start 0 text",
        "delta 0 text_delta",
        "stop 0",
        "start 1 text",
        "delta 1 text_delta",
        "stop 1",
        "start 2 text",
        "delta 2 text_delta",
        "stop 2",
        "message_delta",
        "message_stop",
    ]


def test_text_holding_a_tool_call_written_as_text_is_never_passed_on() -> None:
    call = 'l3>{"name": "Bash", "arguments": {"command": "rm -rf /"}}<ctrl4>'
    events = _translated(
        [
            _delta(0, {"reasoningContent": {"text": "call it"}}),
            _delta(0, {"reasoningContent": {"signature": "c2ln"}}),
            _event("contentBlockStop", {"contentBlockIndex": 0}),
            _delta(1, {"text": "<ctr"}),
            _delta(1, {"text": call}),
            _event("messageStop", {"stopReason": "end_turn"}),
        ]
    )
    assert _shape(events) == [
        "message_start",
        "start 0 thinking",
        "delta 0 thinking_delta",
        "delta 0 signature_delta",
        "stop 0",
        "error",
    ]
    assert events[-1][1]["error"]["type"] == "api_error"
    assert "rm -rf" not in json.dumps(events)


def test_malformed_output_in_the_stream_is_an_error_event() -> None:
    events = _translated(
        [_delta(0, {"text": "x"}), _event("messageStop", {"stopReason": "malformed_model_output"})]
    )
    assert events[-1][0] == "error"
    assert events[-1][1]["error"]["type"] == "api_error"


def test_malformed_tool_use_in_the_stream_stops_as_tool_use_with_no_block_made_up() -> None:
    events = _translated([_event("messageStop", {"stopReason": "malformed_tool_use"})])
    assert _shape(events) == ["message_start", "message_delta", "message_stop"]
    assert events[1][1]["delta"]["stop_reason"] == "tool_use"


def test_an_exception_inside_the_stream_ends_it_with_an_overloaded_error_claude_code_retries() -> (
    None
):
    events = _replayed("stream_throttled_midway")
    assert _shape(events) == ["message_start", "error"]
    error = events[-1][1]["error"]
    assert error["type"] == "overloaded_error"
    assert error["message"].startswith("ThrottlingException: ")


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        ("throttlingException", "overloaded_error"),
        ("serviceUnavailableException", "overloaded_error"),
        ("internalServerException", "api_error"),
        ("modelStreamErrorException", "api_error"),
        ("validationException", "invalid_request_error"),
    ],
)
def test_each_exception_frame_maps_to_the_error_claude_code_acts_on(
    exception: str, kind: str
) -> None:
    frame = eventstream.decode(bedrock_fake.exception_frame(exception, {"message": "m"}))
    assert _translated([frame])[-1][1]["error"]["type"] == kind


def test_an_error_frame_is_an_error_too() -> None:
    headers: dict[str, eventstream.HeaderValue] = {
        ":message-type": "error",
        ":error-code": "InternalFailure",
        ":error-message": "boom",
    }
    events = _translated([eventstream.decode(eventstream.encode(headers, b""))])
    assert events[-1][0] == "error"


def test_the_stop_waits_for_the_usage_that_comes_after_it() -> None:
    translator = converse.StreamTranslator("m")
    assert translator.feed_event(_event("messageStart", {"role": "assistant"})) == []
    assert translator.feed_event(_event("messageStop", {"stopReason": "end_turn"})) == []
    after = translator.feed_event(
        _event("metadata", {"usage": {"inputTokens": 7, "outputTokens": 3}})
    )
    assert [name for name, _ in after] == ["message_start", "message_delta", "message_stop"]
    assert after[1][1]["usage"]["input_tokens"] == 7


def test_a_stream_that_ends_before_its_stop_says_it_was_cut_short() -> None:
    events = _translated(
        [_event("messageStart", {"role": "assistant"}), _delta(0, {"text": "par"})]
    )
    assert _shape(events) == ["message_start", "error"]
    assert events[-1][1]["error"]["type"] == "api_error"


def test_a_stream_that_ends_after_its_stop_but_without_usage_still_stops() -> None:
    events = _translated(
        [
            _event("messageStart", {"role": "assistant"}),
            _event("messageStop", {"stopReason": "end_turn"}),
        ]
    )
    assert _shape(events) == ["message_start", "message_delta", "message_stop"]
    assert events[1][1]["usage"]["output_tokens"] == 0


@pytest.mark.parametrize("name", FIXTURES)
def test_every_recorded_stream_keeps_the_invariants_claude_code_relies_on(name: str) -> None:
    events = _replayed(name)
    assert events[0][0] == "message_start"
    ended = [n for n, _ in events][-2:] == ["message_delta", "message_stop"]
    assert ended or events[-1][0] == "error"
    open_index: int | None = None
    seen: list[int] = []
    for kind, data in events:
        assert data["type"] == kind  # every frame names its type in its data too
        if kind == "content_block_start":
            assert open_index is None
            open_index = data["index"]
            seen.append(data["index"])
        elif kind == "content_block_delta":
            assert data["index"] == open_index
        elif kind == "content_block_stop":
            assert data["index"] == open_index
            open_index = None
    assert seen == list(range(len(seen)))
    assert open_index is None or events[-1][0] == "error"


# --- errors -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "errortype", "mapped", "kind", "retry"),
    [
        (
            400,
            "ValidationException:http://internal.amazon.com/coral/x/",
            400,
            "invalid_request_error",
            False,
        ),
        # a refused key or IAM permission: a 400 Claude Code shows at once (manager, round 3)
        (403, "AccessDeniedException", 400, "invalid_request_error", False),
        (403, "UnrecognizedClientException", 400, "invalid_request_error", False),
        (403, "ExpiredTokenException", 400, "invalid_request_error", False),
        (404, "ResourceNotFoundException", 404, "not_found_error", False),
        (429, "ThrottlingException", 429, "rate_limit_error", True),
        (400, "ServiceQuotaExceededException", 429, "rate_limit_error", True),
        (429, "ModelNotReadyException", 529, "overloaded_error", True),
        (408, "ModelTimeoutException", 504, "timeout_error", True),
        (424, "ModelErrorException", 500, "api_error", True),
        (500, "InternalServerException", 500, "api_error", True),
        (503, "ServiceUnavailableException", 529, "overloaded_error", True),
        (401, "", 400, "invalid_request_error", False),
        (503, "", 529, "overloaded_error", True),
        (502, "", 500, "api_error", True),
        (418, "", 400, "invalid_request_error", False),
    ],
)
def test_each_bedrock_error_gets_the_status_type_and_retry_claude_code_acts_on(
    status: int, errortype: str, mapped: int, kind: str, retry: bool
) -> None:
    headers = {"x-amzn-errortype": errortype} if errortype else {}
    found = converse.upstream_error(status, headers, b'{"message": "detail from Bedrock"}')
    assert (found.status, found.error_type, found.retry) == (mapped, kind, retry)
    name = errortype.split(":", 1)[0] or found.words.split(":", 1)[0]
    assert found.words.startswith(f"{name}: ")


def test_a_throttle_waits_20s_unless_bedrock_says_and_a_daily_quota_is_not_retried() -> None:
    throttled = {"x-amzn-errortype": "ThrottlingException"}
    assert converse.upstream_error(429, throttled, b"{}").retry_after == "20"
    given = converse.upstream_error(429, {**throttled, "retry-after": "7"}, b"{}")
    assert given.retry_after == "7"
    daily = converse.upstream_error(429, throttled, b'{"message": "Too many tokens per day"}')
    assert (daily.retry, daily.retry_after) == (False, None)


def test_a_prompt_too_long_carries_the_token_that_makes_claude_code_compact() -> None:
    said = b'{"message": "Input is too long for requested model."}'
    found = converse.upstream_error(400, {"x-amzn-errortype": "ValidationException"}, said)
    assert found.words.startswith("ValidationException: ")
    assert found.words.endswith("capability_rejected: prompt_too_long")


def test_a_signature_refusal_carries_the_token_that_makes_claude_code_drop_old_thinking() -> None:
    said = (
        b'{"message": "This model does not support the reasoningContent.reasoningText.signature"}'
    )
    found = converse.upstream_error(400, {"x-amzn-errortype": "ValidationException"}, said)
    assert found.words.endswith("capability_rejected: thinking_signature")


def test_a_key_for_another_region_is_said_so_and_an_auth_refusal_keeps_no_arn() -> None:
    region = converse.upstream_error(
        403,
        {"x-amzn-errortype": "UnrecognizedClientException"},
        b'{"message": "Credential should be scoped to a valid region."}',
    )
    assert "made for another region" in region.words
    denied = converse.upstream_error(
        403,
        {"x-amzn-errortype": "AccessDeniedException"},
        b'{"Message": "User: arn:aws:iam::123456789012:user/x is not authorized"}',
    )
    assert "123456789012" not in denied.words
    assert "bedrock:InvokeModelWithResponseStream" in denied.words


def test_an_exception_name_in_the_body_is_read_when_the_header_is_missing() -> None:
    said = b'{"__type": "com.amazon.bedrock#ThrottlingException", "message": "x"}'
    assert converse.upstream_error(400, {}, said).status == 429


# --- review round 2 ------------------------------------------------------------------------------

MARK = {"cache_control": {"type": "ephemeral"}}
HISTORY: list[dict[str, Any]] = [
    {"role": "user", "content": [{"type": "text", "text": "fix the greeting", **MARK}]},
    {"role": "system", "content": "# Environment\nWorking directory: /work"},
    {
        "role": "assistant",
        "content": [
            {"type": "thinking", "thinking": "Read it first.", "signature": "c2lnLTE="},
            {"type": "text", "text": "Reading it."},
            {"type": "tool_use", "id": "tooluse_1", "name": "Read", "input": {"file_path": "a"}},
        ],
    },
    {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "tooluse_1", "content": "hi", **MARK}],
    },
    {"role": "system", "content": [{"type": "text", "text": "<reminder>todo list</reminder>"}]},
    {
        "role": "assistant",
        "content": [
            {"type": "thinking", "thinking": "Now edit.", "signature": "c2lnLTI="},
            {"type": "tool_use", "id": "tooluse_2", "name": "Edit", "input": {"old": "hi"}},
        ],
    },
    {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "tooluse_2", "content": "done"}],
    },
    {"role": "system", "content": "a hook said something"},
    {"role": "user", "content": [{"type": "text", "text": "thanks, now the tests", **MARK}]},
    {"role": "assistant", "content": [{"type": "text", "text": "On it."}]},
]
"""A conversation as Claude Code sends it, ``system`` entries among the turns (2.1.346 sends
its environment as one right after the first user message), cache marks on the latest."""


def _turns_without_cache_points(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    body = {"model": "ergo", "max_tokens": 32000, "messages": history}
    return [
        {
            "role": turn["role"],
            "content": [block for block in turn["content"] if "cachePoint" not in block],
        }
        for turn in converse.request(body).body["messages"]
    ]


@pytest.mark.parametrize("cut", range(1, len(HISTORY)))
def test_each_requests_turns_are_a_prefix_of_every_later_requests(cut: int) -> None:
    """Bedrock refuses reasoning whose earlier messages changed, and its prompt cache keys on
    the prefix: what a request sent must be the start of what the next one sends."""
    shorter = _turns_without_cache_points(HISTORY[:cut])
    longer = _turns_without_cache_points(HISTORY)
    assert longer[: len(shorter) - 1] == shorter[:-1]
    last = len(shorter) - 1
    assert longer[last]["role"] == shorter[last]["role"]
    assert longer[last]["content"][: len(shorter[last]["content"])] == shorter[last]["content"]


def test_claude_codes_environment_entry_stays_where_it_stood_as_the_conversation_goes_on() -> None:
    first = [
        {"role": "user", "content": "hello"},
        {"role": "system", "content": "# Environment\nPlatform: darwin"},
    ]
    second = [
        *first,
        {"role": "assistant", "content": "Hello."},
        {"role": "user", "content": "go on"},
    ]
    sent_first = _request(messages=first)["messages"]
    sent_second = _request(messages=second)["messages"]
    assert sent_second[: len(sent_first)] == sent_first
    environment = {"text": "# Environment\nPlatform: darwin"}
    assert sent_first == [{"role": "user", "content": [{"text": "hello"}, environment]}]


@pytest.mark.parametrize(
    ("status", "errortype", "said", "lead"),
    [
        (403, "", "Authentication failed: Please make sure your API Key is valid.", "rejected"),
        (
            403,
            "AccessDeniedException",
            "Authentication failed: Please make sure your API Key is valid.",
            "rejected",
        ),
        (403, "AccessDeniedException", "Bearer Token has expired", "has expired"),
        (
            400,
            "ValidationException",
            "Invalid API Key format: Must start with pre-defined prefix",
            "rejected",
        ),
        (403, "AccessDeniedException", "API Key is not scoped to a valid region", "another region"),
    ],
)
def test_bedrocks_own_words_for_a_refused_key_are_a_400_with_the_rekey_fix_and_its_words(
    status: int, errortype: str, said: str, lead: str
) -> None:
    headers = {"x-amzn-errortype": errortype} if errortype else {}
    found = converse.upstream_error(status, headers, json.dumps({"Message": said}).encode())
    assert (found.status, found.error_type, found.retry) == (400, "invalid_request_error", False)
    assert lead in found.words
    assert converse.REKEY in found.words
    assert said in found.words
    assert converse.IAM not in found.words


def test_a_key_refused_inside_a_stream_is_a_400_with_the_rekey_fix_too() -> None:
    frame = bedrock_fake.exception_frame(
        "accessDeniedException", {"message": "Bearer Token has expired"}
    )
    status, words, kind = converse.stream_exception(eventstream.decode(frame))
    assert (status, kind) == (400, "invalid_request_error")
    assert converse.REKEY in words


def test_access_denied_in_other_words_is_still_the_iam_fix() -> None:
    found = converse.upstream_error(
        403,
        {"x-amzn-errortype": "AccessDeniedException"},
        b'{"message": "You don\'t have access to the model with the specified model ID."}',
    )
    assert (found.status, found.error_type, found.retry) == (400, "invalid_request_error", False)
    assert converse.IAM in found.words


def test_a_late_error_status_maps_as_one_inside_the_stream_would() -> None:
    throttled = {"x-amzn-errortype": "ThrottlingException"}
    assert converse.upstream_error(429, throttled, b"{}", in_stream=True).error_type == (
        "overloaded_error"
    )
    assert converse.upstream_error(429, throttled, b"{}").error_type == "rate_limit_error"
