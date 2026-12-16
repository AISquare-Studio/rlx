"""Anthropic Messages ⇄ Amazon Bedrock Converse, both directions, stateless and deterministic.

Converse's content model is the Messages API's block for block, so a request translates on
its own and the bridge holds nothing between requests: a reasoning block's signature rides in
Claude Code's own ``thinking`` block and comes back with the next request unchanged, as Bedrock
requires. The same history always gives byte-identical Converse JSON: Bedrock refuses reasoning
whose earlier messages changed, and the prompt cache keys on the prefix.

**Request** (:func:`request`), Messages → Converse:

--------------------------------------  -----------------------------------------------------
Messages                                Converse
--------------------------------------  -----------------------------------------------------
``system`` (text or text blocks)        ``system: [{text}]``, empty text dropped
``cache_control`` on a block            ``{cachePoint: {type: default}}`` after it; system and
                                        messages only, at most :data:`MAX_CACHE_POINTS` (the
                                        system's and the latest kept)
a ``role: system`` entry mid-way        user text where it stands (merged with the
                                        run of user turns it falls in); never moved by
                                        what follows, so each request's turns are a
                                        prefix of the next one's
consecutive messages of one role        one message; a user message's ``toolResult`` first
``text``                                ``{text}``; an empty one dropped, never filled
``image`` / ``document``                a ``{text}`` note (a text document: its text)
``tool_use``                            ``{toolUse: {toolUseId, name, input}}``, id unchanged
``tool_result``                         ``{toolResult: {toolUseId, content}}``; ``is_error``
                                        as a leading ``[tool error]`` text, not ``status``
``thinking`` (+ ``signature``)          ``{reasoningContent: {reasoningText: {text,
                                        signature}}}``, an empty signature left out
``redacted_thinking``                   ``{reasoningContent: {redactedContent}}``
``server_tool_use``, ``*_tool_result``  dropped
``tools``                               ``toolConfig.tools: [{toolSpec}]``; a name Converse
                                        refuses gets a short form (:func:`wire_name`), mapped
                                        back in the reply; ``web_search_*`` and ``advisor_*``
                                        refused with a 400, other server tools dropped
no ``tools``, tool blocks in history    one ``toolSpec`` per name the history uses
``tool_choice`` auto / any / tool       ``toolChoice`` auto / any / tool; ``none`` leaves it
                                        out
``max_tokens``                          ``inferenceConfig.maxTokens`` in [8192, 131072]
``stop_sequences``                      ``inferenceConfig.stopSequences``
``output_config.effort``                ``additionalModelRequestFields.reasoning_config``
``temperature``, ``top_p``, ``top_k``,  dropped (Ergo refuses the first two; it always
``thinking``, ``metadata``, the rest    reasons)
--------------------------------------  -----------------------------------------------------

**Reply** (:func:`message`, :class:`StreamTranslator`), Converse → Messages: the rows the other
way; ``stopReason`` by :data:`STOP_REASONS` (``malformed_model_output`` an error); usage
``inputTokens``, ``outputTokens``, ``cacheReadInputTokens`` and ``cacheWriteInputTokens`` as
``input_tokens``, ``output_tokens``, ``cache_read_input_tokens`` and
``cache_creation_input_tokens``.

**Errors** (:func:`upstream_error`, :func:`stream_exception`): each Bedrock error under the
status Claude Code acts on, its words starting with the AWS exception's name, and the
``capability_rejected:`` token that sets off Claude Code's own recovery where one applies.
A key Bedrock refuses in its own words (:data:`KEY_WORDS`: wrong, expired, cut short, of
another region) gets the re-key fix and Bedrock's words, whatever the name. That refusal and a
missing IAM permission go out as a 400 ``invalid_request_error``, which Claude Code shows at
once (a 401 or 403 it would retry for minutes first).
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Final
from urllib.parse import quote

from aisquare.services.bedrock_bridge import messages as anthropic
from aisquare.services.bedrock_bridge.eventstream import Message
from aisquare.services.bedrock_bridge.messages import Event, MessageStream, Usage
from aisquare.services.bedrock_bridge.slot_files import redacted

PROFILES: Final = ("global.amazon.ergo-1.0", "us.amazon.ergo-1.0")
"""The inference profiles a slot may call; never the base model id, which Bedrock refuses."""

MIN_MAX_TOKENS: Final = 8192
MAX_MAX_TOKENS: Final = 131_072
MAX_CACHE_POINTS: Final = 4
EFFORTS: Final = ("low", "medium", "high", "xhigh", "max")
"""Ergo's ``reasoning_config`` levels; Claude Code's effort names are the same five words."""

TEXT_ONLY_NOTE: Final = "[{kind} omitted: this model reads text only]"
EMPTY_RESULT: Final = "(no output)"
TOOL_ERROR: Final = "[tool error]"
CACHE_POINT: Final = {"cachePoint": {"type": "default"}}
TOOL_NAME: Final = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
"""A tool name Converse takes (``ToolSpecification.name``)."""

STOP_REASONS: Final = {
    "end_turn": "end_turn",
    "tool_use": "tool_use",
    "max_tokens": "max_tokens",
    "stop_sequence": "stop_sequence",
    "guardrail_intervened": "refusal",
    "content_filtered": "refusal",
    "model_context_window_exceeded": "model_context_window_exceeded",
    "malformed_tool_use": "tool_use",
}
"""Converse's ``stopReason`` as the Messages API's ``stop_reason``. ``malformed_tool_use`` is
``tool_use`` with no block made up: Claude Code then asks again for the call.
``malformed_model_output`` is not here: it is an error (:data:`MALFORMED_OUTPUT`)."""

MALFORMED_OUTPUT: Final = "malformed_model_output"
TEXT_GUARD_CHARS: Final = 16
TEXT_TOOL_CALL: Final = "<ctrl3>"
"""How Ergo has been seen to write a tool call as text (JSON between ``<ctrl3>`` and
``<ctrl4>``). Such text is never passed on: the turn ends with an error Claude Code retries."""


class Refused(ValueError):
    """A request the bridge will not send; its text is said to Claude Code as a 400."""


class Failed(Exception):
    """A reply that failed: the status it maps to, the words, and the Messages error type."""

    def __init__(self, status: int, words: str, kind: str | None = None) -> None:
        super().__init__(words)
        self.status = status
        self.words = words
        self.kind = kind or anthropic.error_type(status)


def path(profile: str, *, stream: bool) -> str:
    """``/model/<profile>/converse-stream`` (or ``/converse``), the profile URL-encoded."""
    return f"/model/{quote(profile, safe='')}/{'converse-stream' if stream else 'converse'}"


# --- request ---------------------------------------------------------------------------


def wire_name(name: str) -> str:
    """``name`` as Converse takes it: unchanged when it fits ``[a-zA-Z0-9_-]{1,64}``, else a
    short form, the same every time (its readable part and a hash of the whole)."""
    if TOOL_NAME.match(name):
        return name
    readable = re.sub(r"[^a-zA-Z0-9_-]", "_", name)[:55] or "tool"
    return f"{readable}_{hashlib.sha256(name.encode('utf-8')).hexdigest()[:8]}"


@dataclass(frozen=True)
class Translated:
    """A Converse request, and the tool names it renamed (wire name → the name asked)."""

    body: dict[str, Any]
    names: Mapping[str, str]


def _texts_of(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content] if content else []
    return [
        str(block["text"])
        for block in content or []
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text")
    ]


def _note(kind: str) -> dict[str, Any]:
    return {"text": TEXT_ONLY_NOTE.format(kind=kind)}


def _document(block: dict[str, Any]) -> dict[str, Any]:
    source = block.get("source")
    if isinstance(source, dict) and source.get("type") == "text" and source.get("data"):
        return {"text": str(source["data"])}
    return _note("document")


def _result_content(content: Any, *, is_error: bool) -> list[dict[str, Any]]:
    """A ``tool_result``'s content as Converse's: text kept, anything else said as text."""
    blocks: list[dict[str, Any]] = [{"text": TOOL_ERROR}] if is_error else []
    if isinstance(content, str):
        if content:
            blocks.append({"text": content})
    else:
        for block in content or []:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text" and block.get("text"):
                blocks.append({"text": str(block["text"])})
            elif kind == "image":
                blocks.append(_note("image"))
            elif kind == "document":
                blocks.append(_document(block))
            elif kind == "search_result":
                said = [str(block.get("title") or ""), str(block.get("source") or "")]
                said += _texts_of(block.get("content"))
                blocks.append({"text": "\n".join(part for part in said if part) or EMPTY_RESULT})
            elif kind == "tool_reference":
                name = block.get("tool_name") or block.get("name") or ""
                blocks.append({"text": f"tool loaded: {name}"})
    if not blocks or blocks == [{"text": TOOL_ERROR}]:
        blocks.append({"text": EMPTY_RESULT})
    return blocks


def _content(role: str, content: Any) -> list[dict[str, Any]]:
    """A message's blocks as Converse's, a cache point after each block marked for one."""
    if isinstance(content, str):
        return [{"text": content}] if content else []
    blocks: list[dict[str, Any]] = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        converted: dict[str, Any] | None = None
        if kind == "text":
            if block.get("text"):
                converted = {"text": str(block["text"])}
        elif kind == "image":
            converted = _note("image")
        elif kind == "document":
            converted = _document(block)
        elif kind == "tool_use" and role == "assistant":
            arguments = block.get("input")
            converted = {
                "toolUse": {
                    "toolUseId": str(block.get("id") or ""),
                    "name": wire_name(str(block.get("name") or "")),
                    "input": arguments if isinstance(arguments, dict) else {},
                }
            }
        elif kind == "tool_result" and role == "user":
            converted = {
                "toolResult": {
                    "toolUseId": str(block.get("tool_use_id") or ""),
                    "content": _result_content(
                        block.get("content"), is_error=bool(block.get("is_error"))
                    ),
                }
            }
        elif kind == "thinking" and role == "assistant":
            reasoning: dict[str, Any] = {"text": str(block.get("thinking") or "")}
            signature = block.get("signature")
            if isinstance(signature, str) and signature:
                reasoning["signature"] = signature
            converted = {"reasoningContent": {"reasoningText": reasoning}}
        elif kind == "redacted_thinking" and role == "assistant":
            data = block.get("data")
            if isinstance(data, str) and data:
                converted = {"reasoningContent": {"redactedContent": data}}
        if converted is None:
            continue  # server_tool_use, *_tool_result, or nothing to send
        blocks.append(converted)
        if isinstance(block.get("cache_control"), dict):
            blocks.append(dict(CACHE_POINT))
    return blocks


def _system(system: Any) -> list[dict[str, Any]]:
    if isinstance(system, str):
        return [{"text": system}] if system else []
    blocks: list[dict[str, Any]] = []
    for block in system or []:
        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
            blocks.append({"text": str(block["text"])})
            if isinstance(block.get("cache_control"), dict):
                blocks.append(dict(CACHE_POINT))
    return blocks


def _turns(items: Any) -> list[dict[str, Any]]:
    """The messages as Converse turns: a ``system`` entry becomes user text where it stands,
    then one message per run of a role (a user message's tool results first), none left
    empty. Where an entry lands never depends on what comes after it, so a conversation's turns
    are the same in each later request, and Bedrock's prompt cache keeps matching them."""
    merged: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        if role == "system":
            role, content = "user", [{"text": text} for text in _texts_of(item.get("content"))]
        elif role in ("user", "assistant"):
            content = _content(str(role), item.get("content"))
        else:
            continue
        if not any("cachePoint" not in block for block in content):
            continue
        if merged and merged[-1]["role"] == role:
            merged[-1]["content"].extend(content)
        else:
            merged.append({"role": role, "content": list(content)})
    for turn in merged:
        if turn["role"] == "user":
            results = [block for block in turn["content"] if "toolResult" in block]
            others = [block for block in turn["content"] if "toolResult" not in block]
            turn["content"] = results + others
    return merged


def _capped(system: list[dict[str, Any]], turns: list[dict[str, Any]]) -> None:
    """At most :data:`MAX_CACHE_POINTS` cache points: the system's first and the latest."""
    places: list[tuple[int, int]] = []  # (which list: 0 the system, n the nth turn; position)
    lists = [system, *(turn["content"] for turn in turns)]
    for which, blocks in enumerate(lists):
        places += [(which, at) for at, block in enumerate(blocks) if "cachePoint" in block]
    if len(places) <= MAX_CACHE_POINTS:
        return
    kept: list[tuple[int, int]] = [places[0]] if places[0][0] == 0 else []
    kept += places[len(places) - (MAX_CACHE_POINTS - len(kept)) :]
    for which, at in sorted(set(places) - set(kept), reverse=True):
        del lists[which][at]


def _server_tool(kind: str) -> None:
    """A server tool (Anthropic's to run, never Bedrock's): refused in the words Claude Code
    recovers from where it has some, otherwise left out."""
    if kind.startswith("web_search"):
        raise Refused("web search is not available on Amazon Bedrock")
    if kind.startswith("advisor"):
        raise Refused(
            f"Input tag '{kind}' found using 'type' does not match any of the expected tags"
        )


def _tools(tools: Any, names: dict[str, str]) -> list[dict[str, Any]]:
    specs: list[dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        kind = tool.get("type")
        if kind not in (None, "custom"):
            _server_tool(str(kind))
            continue
        name = tool.get("name")
        if not isinstance(name, str) or not name:
            continue
        wire = wire_name(name)
        names[wire] = name
        schema = tool.get("input_schema")
        spec: dict[str, Any] = {
            "name": wire,
            "inputSchema": {"json": schema if isinstance(schema, dict) else {"type": "object"}},
        }
        if isinstance(tool.get("description"), str) and tool["description"]:
            spec["description"] = tool["description"]
        specs.append({"toolSpec": spec})
    return specs


def _history_tools(
    turns: list[dict[str, Any]], names: dict[str, str], items: Any
) -> list[dict[str, Any]]:
    """One ``toolSpec`` per tool name the history's calls use: Converse refuses tool blocks
    in a request with no ``toolConfig``."""
    for item in items or []:
        if isinstance(item, dict) and isinstance(item.get("content"), list):
            for block in item["content"]:
                if (
                    isinstance(block, dict)
                    and block.get("type") == "tool_use"
                    and block.get("name")
                ):
                    names.setdefault(wire_name(str(block["name"])), str(block["name"]))
    used = sorted(
        {
            block["toolUse"]["name"]
            for turn in turns
            for block in turn["content"]
            if "toolUse" in block
        }
    )
    return [
        {"toolSpec": {"name": name, "inputSchema": {"json": {"type": "object"}}}} for name in used
    ]


def _tool_choice(choice: Any) -> dict[str, Any] | None:
    if not isinstance(choice, dict):
        return None
    kind = choice.get("type")
    if kind == "any":
        return {"any": {}}
    if kind == "tool" and isinstance(choice.get("name"), str):
        return {"tool": {"name": wire_name(choice["name"])}}
    if kind == "auto":
        return {"auto": {}}
    return None


def effort_of(body: dict[str, Any]) -> str | None:
    """The reasoning level a request asks for (``output_config.effort``); ``None`` when it
    names none Ergo knows, and Bedrock's default (medium) holds."""
    config = body.get("output_config")
    effort = config.get("effort") if isinstance(config, dict) else None
    if not isinstance(effort, str):
        return None
    effort = effort.strip().lower()
    return effort if effort in EFFORTS else None


def _checked(body: dict[str, Any]) -> None:
    """:class:`Refused` for a body that is no Messages request: its messages, system, tools or
    a message's content of another kind than the API's."""
    messages = body.get("messages")
    if not isinstance(messages, list):
        raise Refused("the request's messages are not a list of messages")
    for item in messages:
        content = item.get("content") if isinstance(item, dict) else None
        if content is not None and not isinstance(content, str | list):
            raise Refused("a message's content is neither text nor a list of blocks")
    system = body.get("system")
    if system is not None and not isinstance(system, str | list):
        raise Refused("the request's system is neither text nor a list of blocks")
    tools = body.get("tools")
    if tools is not None and not isinstance(tools, list):
        raise Refused("the request's tools are not a list")


def request(body: dict[str, Any]) -> Translated:
    """The Converse request for ``body``, a Messages request. :class:`Refused` for one the
    bridge will not send: no message, a body that is no Messages request, or a server tool
    Bedrock cannot run."""
    _checked(body)
    names: dict[str, str] = {}
    system = _system(body.get("system"))
    turns = _turns(body.get("messages"))
    if not turns:
        raise Refused("the request holds no message with any content")
    _capped(system, turns)
    converse: dict[str, Any] = {"messages": turns}
    if system:
        converse["system"] = system
    asked = body.get("max_tokens")
    wanted = asked if isinstance(asked, int) and not isinstance(asked, bool) else MIN_MAX_TOKENS
    inference: dict[str, Any] = {"maxTokens": max(MIN_MAX_TOKENS, min(MAX_MAX_TOKENS, wanted))}
    stops = body.get("stop_sequences")
    if isinstance(stops, list) and any(isinstance(stop, str) and stop for stop in stops):
        inference["stopSequences"] = [stop for stop in stops if isinstance(stop, str) and stop]
    converse["inferenceConfig"] = inference
    tools = _tools(body.get("tools"), names)
    choice = body.get("tool_choice")
    none_chosen = isinstance(choice, dict) and choice.get("type") == "none"
    in_history = any(
        "toolUse" in block or "toolResult" in block for turn in turns for block in turn["content"]
    )
    if tools and none_chosen and not in_history:
        tools = []
    if not tools and in_history:
        tools = _history_tools(turns, names, body.get("messages"))
    if tools:
        tool_config: dict[str, Any] = {"tools": tools}
        picked = None if none_chosen else _tool_choice(choice)
        if picked is not None:
            tool_config["toolChoice"] = picked
        converse["toolConfig"] = tool_config
    effort = effort_of(body)
    if effort is not None:
        converse["additionalModelRequestFields"] = {"reasoning_config": effort}
    return Translated(converse, {wire: name for wire, name in names.items() if wire != name})


# --- reply -----------------------------------------------------------------------------


def usage(found: Any) -> Usage:
    """Converse's ``usage`` as the Messages API's."""
    if not isinstance(found, dict):
        return Usage()

    def count(name: str) -> int:
        value = found.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    return Usage(
        input_tokens=count("inputTokens"),
        output_tokens=count("outputTokens"),
        cache_read_input_tokens=count("cacheReadInputTokens"),
        cache_creation_input_tokens=count("cacheWriteInputTokens"),
    )


def stop_reason(found: Any) -> str:
    """Converse's ``stopReason`` as the Messages API's; :class:`Failed` for malformed output."""
    if found == MALFORMED_OUTPUT:
        raise Failed(
            500,
            "ModelErrorException: Amazon Ergo's output could not be read (malformed_model_output)",
            "api_error",
        )
    return STOP_REASONS.get(str(found or ""), "end_turn")


def message_id(request_id: str | None) -> str:
    """``msg_bdrk_`` and Bedrock's request id (a random one without it)."""
    if request_id and re.fullmatch(r"[A-Za-z0-9-]{1,80}", request_id):
        return f"msg_bdrk_{request_id}"
    return anthropic.message_id()


def message(
    reply: dict[str, Any],
    model: str,
    names: Mapping[str, str] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """A Converse reply as a Messages API message, answering for ``model``; :class:`Failed` for
    a reply that is an error (malformed output, a tool call written as text)."""
    names = names or {}
    output = reply.get("output")
    said = output.get("message") if isinstance(output, dict) else None
    blocks = said.get("content") if isinstance(said, dict) else None
    content: list[dict[str, Any]] = []
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict):
            continue
        if isinstance(block.get("text"), str):
            if TEXT_TOOL_CALL in block["text"]:
                raise Failed(
                    500, "ModelErrorException: Ergo wrote a tool call as text", "api_error"
                )
            if block["text"]:
                content.append({"type": "text", "text": block["text"]})
        elif isinstance(block.get("toolUse"), dict):
            use = block["toolUse"]
            arguments = use.get("input")
            name = str(use.get("name") or "")
            content.append(
                {
                    "type": "tool_use",
                    "id": str(use.get("toolUseId") or anthropic.tool_use_id()),
                    "name": names.get(name, name),
                    "input": arguments if isinstance(arguments, dict) else {},
                }
            )
        elif isinstance(block.get("reasoningContent"), dict):
            reasoning = block["reasoningContent"]
            text = reasoning.get("reasoningText")
            if isinstance(text, dict):
                content.append(
                    {
                        "type": "thinking",
                        "thinking": str(text.get("text") or ""),
                        "signature": str(text.get("signature") or ""),
                    }
                )
            elif isinstance(reasoning.get("redactedContent"), str):
                content.append({"type": "redacted_thinking", "data": reasoning["redactedContent"]})
    return {
        "id": message_id(request_id),
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason(reply.get("stopReason")),
        "stop_sequence": None,
        "usage": usage(reply.get("usage")).as_json(),
    }


@dataclass
class StreamTranslator:
    """ConverseStream's events as the Messages API's streamed events.

    - Text and reasoning blocks have no ``contentBlockStart`` in Converse: a block opens on the
      first delta at a new ``contentBlockIndex``, and a delta at another index closes the open
      one first, so one block is open at a time and the Messages indices run 0, 1, 2….
    - A text block's first :data:`TEXT_GUARD_CHARS` characters are held before it opens; text
      holding :data:`TEXT_TOOL_CALL` is never passed on, and ends the turn with an error.
    - Redacted reasoning is gathered as bytes and sent whole at its block's stop.
    - A thinking block that got no signature gets an empty one; a tool call that got no input
      gets ``{}``.
    - ``messageStop`` comes before ``metadata`` (the usage), so the stop is held until then.
    """

    model: str
    names: Mapping[str, str] = field(default_factory=dict)
    request_id: str | None = None
    out: MessageStream = field(init=False)
    stop: str | None = None
    usage: Usage = field(default_factory=Usage)
    index: Any = None
    """The Converse index of the open block."""
    kind: str | None = None
    signed: bool = False
    tool_input: bool = False
    redacted: bytearray = field(default_factory=bytearray)
    held: str = ""
    opened: bool = False
    scanned: str = ""
    text_tool_calls: int = 0
    shape: dict[str, int] = field(default_factory=dict)
    """What the stream held, for the bridge's log line: blocks by kind (``reasoning``,
    ``signed``, ``redacted``, ``text``, ``tools``)."""
    secrets: tuple[str | None, ...] = ()
    """What Bedrock's words lose before they are cut or kept (the request's key)."""
    bedrock_stop: str | None = None
    """Converse's own ``stopReason`` (``malformed_tool_use`` among them), for the log."""

    def _count(self, what: str) -> None:
        self.shape[what] = self.shape.get(what, 0) + 1

    def described(self) -> str:
        """The stream's shape in the log's words: ``reasoning=1 signed=1 redacted=0 text=1
        tools=2 bedrock_stop=tool_use in=1200 out=40 cache_read=0 cache_write=0``."""
        kinds = ("reasoning", "signed", "redacted", "text", "tools")
        said = " ".join(f"{kind}={self.shape.get(kind, 0)}" for kind in kinds)
        used = self.usage
        return (
            f"{said} bedrock_stop={self.bedrock_stop or '-'} in={used.input_tokens} "
            f"out={used.output_tokens} cache_read={used.cache_read_input_tokens} "
            f"cache_write={used.cache_creation_input_tokens}"
        )

    def __post_init__(self) -> None:
        self.out = MessageStream(self.model, id=message_id(self.request_id))

    def message_start(self, usage_: Usage | None = None) -> list[Event]:
        return self.out.message_start(usage_)

    # -- blocks ---------------------------------------------------------------------------

    def _finish_block(self) -> list[Event]:
        """Close the open block, completed as the Messages API needs it."""
        events: list[Event] = []
        if self.kind == "thinking" and not self.signed:
            events += self.out.block_delta({"type": "signature_delta", "signature": ""})
        elif self.kind == "tool_use" and not self.tool_input:
            events += self.out.block_delta({"type": "input_json_delta", "partial_json": "{}"})
        elif self.kind == "redacted":
            data = base64.b64encode(bytes(self.redacted)).decode("ascii")
            events += self.out.block_start({"type": "redacted_thinking", "data": data})
        elif self.kind == "text" and not self.opened and self.held:
            events += self.out.block_start({"type": "text", "text": ""})
            events += self.out.block_delta({"type": "text_delta", "text": self.held})
        events += self.out.block_stop()
        self.index, self.kind = None, None
        self.signed = self.tool_input = self.opened = False
        self.redacted = bytearray()
        self.held = self.scanned = ""
        return events

    def _block_at(self, index: Any, kind: str) -> list[Event]:
        """Make the block at Converse ``index`` the open one, of ``kind``."""
        if self.index == index and self.kind == kind:
            return []
        events = self._finish_block() if self.kind is not None else []
        self.index, self.kind = index, kind
        self._count({"thinking": "reasoning"}.get(kind, kind))
        if kind == "thinking":
            events += self.out.block_start({"type": "thinking", "thinking": "", "signature": ""})
        return events

    def _text_delta(self, index: Any, text: str) -> list[Event]:
        events = self._block_at(index, "text")
        if TEXT_TOOL_CALL in self.scanned + text:
            self.text_tool_calls += 1
            raise Failed(500, "ModelErrorException: Ergo wrote a tool call as text", "api_error")
        self.scanned = (self.scanned + text)[-(len(TEXT_TOOL_CALL) - 1) :]
        if self.opened:
            return events + self.out.block_delta({"type": "text_delta", "text": text})
        self.held += text
        if len(self.held) < TEXT_GUARD_CHARS:
            return events
        events += self.out.block_start({"type": "text", "text": ""})
        events += self.out.block_delta({"type": "text_delta", "text": self.held})
        self.opened, self.held = True, ""
        return events

    def _reasoning(self, index: Any, reasoning: dict[str, Any]) -> list[Event]:
        if isinstance(reasoning.get("redactedContent"), str):
            events = self._block_at(index, "redacted")
            with contextlib.suppress(binascii.Error, ValueError):
                self.redacted += base64.b64decode(reasoning["redactedContent"], validate=True)
            return events
        if isinstance(reasoning.get("text"), str):
            events = self._block_at(index, "thinking")
            if reasoning["text"]:
                events += self.out.block_delta(
                    {"type": "thinking_delta", "thinking": reasoning["text"]}
                )
            return events
        if isinstance(reasoning.get("signature"), str):
            events = self._block_at(index, "thinking")
            self.signed = True
            self._count("signed")
            return events + self.out.block_delta(
                {"type": "signature_delta", "signature": reasoning["signature"]}
            )
        return []

    # -- events ---------------------------------------------------------------------------

    def feed_event(self, event: Message) -> list[Event]:
        """The Messages events one ConverseStream event makes; :class:`Failed` for an exception
        Bedrock sent in the stream, or a reply that must not be passed on."""
        if event.message_type in ("exception", "error"):
            raise Failed(*stream_exception(event, self.secrets))
        try:
            payload: Any = json.loads(event.payload or b"{}")
        except ValueError:
            return []
        if not isinstance(payload, dict):
            return []
        kind = event.event_type
        index = payload.get("contentBlockIndex")
        if kind == "contentBlockStart":
            start = payload.get("start")
            use = start.get("toolUse") if isinstance(start, dict) else None
            if not isinstance(use, dict):
                return []
            events = self._finish_block() if self.kind is not None else []
            self.index, self.kind = index, "tool_use"
            self._count("tools")
            name = str(use.get("name") or "")
            return events + self.out.block_start(
                {
                    "type": "tool_use",
                    "id": str(use.get("toolUseId") or anthropic.tool_use_id()),
                    "name": self.names.get(name, name),
                    "input": {},
                }
            )
        if kind == "contentBlockDelta":
            delta = payload.get("delta")
            if not isinstance(delta, dict):
                return []
            if isinstance(delta.get("text"), str):
                return self._text_delta(index, delta["text"]) if delta["text"] else []
            use = delta.get("toolUse")
            if isinstance(use, dict):
                piece = str(use.get("input") or "")
                if self.kind != "tool_use" or self.index != index or not piece:
                    return []
                self.tool_input = True
                return self.out.block_delta({"type": "input_json_delta", "partial_json": piece})
            reasoning = delta.get("reasoningContent")
            return self._reasoning(index, reasoning) if isinstance(reasoning, dict) else []
        if kind == "contentBlockStop":
            if self.kind is not None and self.index == index:
                return self._finish_block()
            return []
        if kind == "messageStop":
            events = self._finish_block() if self.kind is not None else []
            self.bedrock_stop = str(payload.get("stopReason") or "") or None
            self.stop = stop_reason(payload.get("stopReason"))
            return events
        if kind == "metadata":
            self.usage = usage(payload.get("usage"))
            return self.finish_stream()
        return []  # messageStart, and anything new

    def finish_stream(self) -> list[Event]:
        """The end of the message: the stop held for the usage; for a stream that ended before
        its ``messageStop``, an error (the reply was cut short)."""
        if self.out.stopped:
            return []
        if self.stop is None:
            return self.out.stream_error(
                502, "ModelStreamErrorException: Amazon Bedrock's stream ended early", "api_error"
            )
        events = self._finish_block() if self.kind is not None else []
        return events + self.out.message_stop(self.stop, self.usage)

    def fail_stream(self, failed: Failed) -> list[Event]:
        return self.out.stream_error(failed.status, failed.words, failed.kind)


# --- errors ----------------------------------------------------------------------------

REKEY: Final = (
    "re-key the Amazon Ergo slot in rlx (Accounts) with a Bedrock API key made in its region"
)
IAM: Final = (
    "check the key's IAM permissions (bedrock:InvokeModel, bedrock:InvokeModelWithResponseStream, "
    "bedrock:CallWithBearerToken) and its access to Amazon Ergo"
)
PROMPT_TOO_LONG: Final = "capability_rejected: prompt_too_long"
THINKING_SIGNATURE: Final = "capability_rejected: thinking_signature"
_CONTEXT_WORDS: Final = re.compile(
    r"too long|context window|context length|maximum context|exceed\w*[^.]{0,60}tokens",
    re.IGNORECASE,
)
_SIGNATURE_WORDS: Final = re.compile(r"signature|reasoningcontent|redacted", re.IGNORECASE)
KEY_WORDS: Final = re.compile(
    r"authentication failed|api key is valid|bearer token has expired|invalid api key format"
    r"|scoped to a valid region",
    re.IGNORECASE,
)
"""Bedrock's own words when it refuses a Bedrock API key itself (wrong, expired, cut short, made
in another region), whatever exception name or status they come under (a 403 among them):
matched before the name, so such a key is told to be re-keyed, never sent to IAM."""


@dataclass(frozen=True)
class Mapped:
    """A Bedrock error as Claude Code gets it."""

    status: int
    words: str
    retry: bool
    retry_after: str | None = None
    kind: str | None = None

    @property
    def error_type(self) -> str:
        return self.kind or anthropic.error_type(self.status)


_NAMES: Final[dict[str, str]] = {
    name.lower(): name
    for name in (
        "ValidationException",
        "AccessDeniedException",
        "UnrecognizedClientException",
        "ExpiredTokenException",
        "InvalidSignatureException",
        "ResourceNotFoundException",
        "ThrottlingException",
        "ServiceQuotaExceededException",
        "ModelNotReadyException",
        "ModelTimeoutException",
        "ModelErrorException",
        "ModelStreamErrorException",
        "InternalServerException",
        "ServiceUnavailableException",
    )
}

_BY_STATUS: Final[dict[int, str]] = {
    400: "ValidationException",
    401: "UnrecognizedClientException",
    403: "AccessDeniedException",
    404: "ResourceNotFoundException",
    408: "ModelTimeoutException",
    424: "ModelErrorException",
    429: "ThrottlingException",
    500: "InternalServerException",
    503: "ServiceUnavailableException",
}

_KEY_REFUSALS: Final = (
    "UnrecognizedClientException",
    "ExpiredTokenException",
    "InvalidSignatureException",
)


def exception_name(found: str) -> str:
    """``ValidationException`` out of ``ValidationException:http://internal.amazon.com/…``,
    ``com.amazon.bedrock#ValidationException`` or ``validationException``."""
    name = found.split(":", 1)[0].rsplit("#", 1)[-1].strip()
    return _NAMES.get(name.lower(), name[:1].upper() + name[1:])


def _refused(name: str, detail: str) -> str:
    return f"{name}: Amazon Bedrock refused the request" + (f": {detail}" if detail else "")


def key_refused(name: str | None, detail: str | None) -> bool:
    """Whether Bedrock refused the key itself: its words say so (:data:`KEY_WORDS`), or the
    exception's name does."""
    return bool(detail and KEY_WORDS.search(detail)) or (name or "") in _KEY_REFUSALS


def _key_refusal(name: str, detail: str) -> Mapped:
    lowered = detail.lower()
    if "scoped to a valid region" in lowered:
        lead = "this key was made for another region"
    elif "expired" in lowered:
        lead = "the slot's key has expired"
    else:
        lead = "Amazon Bedrock rejected the slot's key"
    said = f"{name}: {lead}: {REKEY}" + (f" (Amazon Bedrock said: {detail})" if detail else "")
    return _for_a_person(said)


def _for_a_person(words: str) -> Mapped:
    """A refusal only a person can fix (another key, the key's IAM permissions): a 400
    ``invalid_request_error``, which Claude Code shows at once. A 401 or 403 would have it
    retry for minutes first, as it does while it has a key helper; the bridge's own local
    token refusal stays a 401, so Claude Code runs the helper again."""
    return Mapped(400, words, retry=False, kind="invalid_request_error")


def bedrock_words(detail: str, secrets: Iterable[str | None] = ()) -> str:
    """Bedrock's words as the bridge keeps and passes them: ``secrets`` taken out FIRST, then
    one line, cut to 500 characters (a key that crossed the cut would no longer match)."""
    return " ".join(redacted(detail, secrets).split())[:500]


def _mapped(
    name: str, status: int, detail: str, *, in_stream: bool, secrets: Iterable[str | None] = ()
) -> Mapped:
    detail = bedrock_words(detail, secrets)
    lowered = detail.lower()
    if not name:
        fallback = "InternalServerException" if status >= 500 else "ValidationException"
        name = _BY_STATUS.get(status, fallback)
    if key_refused(name, detail):
        return _key_refusal(name, detail)
    if name == "ValidationException":
        said = _refused(name, detail)
        if _CONTEXT_WORDS.search(detail):
            said += f" {PROMPT_TOO_LONG}"
        elif _SIGNATURE_WORDS.search(detail):
            said += f" {THINKING_SIGNATURE}"
        return Mapped(400, said, retry=False)
    if name == "AccessDeniedException":
        return _for_a_person(f"{name}: Amazon Bedrock refused the request: {IAM}")
    if name == "ResourceNotFoundException":
        said = f"{name}: the Amazon Ergo profile is not available to this key in its region"
        return Mapped(404, said + (f": {detail}" if detail else ""), retry=False)
    if name in ("ThrottlingException", "ServiceQuotaExceededException"):
        said = f"{name}: Amazon Bedrock is throttling the slot's requests"
        if "per day" in lowered:
            return Mapped(429, f"{said} (a daily quota)", retry=False)
        if in_stream:
            return Mapped(529, f"{said}; retrying", retry=True, kind="overloaded_error")
        return Mapped(429, f"{said} (a per-minute quota); retrying", retry=True, retry_after="20")
    if name in ("ModelNotReadyException", "ServiceUnavailableException"):
        return Mapped(529, f"{name}: Amazon Bedrock is overloaded; retrying", retry=True)
    if name == "ModelTimeoutException":
        return Mapped(504, f"{name}: Amazon Ergo took too long to answer; retrying", retry=True)
    if name in ("ModelErrorException", "ModelStreamErrorException"):
        return Mapped(500, f"{name}: Amazon Ergo failed to answer; retrying", retry=True)
    if name == "InternalServerException" or status >= 500:
        return Mapped(500, f"{name}: Amazon Bedrock had an internal error; retrying", retry=True)
    return Mapped(400, _refused(name, detail), retry=False)


def upstream_error(
    status: int,
    headers: Mapping[str, str],
    body: bytes,
    *,
    in_stream: bool = False,
    secrets: Iterable[str | None] = (),
) -> Mapped:
    """A Bedrock error answer as Claude Code gets it. Bedrock's own message is kept only where
    it says what to fix (a refused request, a missing profile, a refused key); an explicit
    ``retry-after`` from Bedrock wins over the default. ``in_stream``: the answer came after
    the bridge had opened Claude Code's stream, so it goes out as an exception inside a stream
    would (a throttle as ``overloaded_error``)."""
    try:
        found: Any = json.loads(body or b"{}")
    except ValueError:
        found = {}
    detail = ""
    typed = headers.get("x-amzn-errortype", "")
    if isinstance(found, dict):
        detail = str(found.get("message") or found.get("Message") or "")
        typed = typed or str(found.get("__type") or "")
    name = exception_name(typed) if typed else ""
    mapped = _mapped(name, status, detail, in_stream=in_stream, secrets=secrets)
    given = headers.get("retry-after")
    if mapped.retry and given and given.strip().isdigit():
        return Mapped(mapped.status, mapped.words, mapped.retry, given.strip(), mapped.kind)
    return mapped


def stream_exception(event: Message, secrets: Iterable[str | None] = ()) -> tuple[int, str, str]:
    """An exception sent inside a ConverseStream as (status, words, Messages error type)."""
    detail = ""
    try:
        found: Any = json.loads(event.payload or b"{}")
        if isinstance(found, dict):
            detail = str(found.get("message") or found.get("Message") or "")
    except ValueError:
        pass
    if not detail:
        detail = str(event.headers.get(":error-message", ""))
    typed = event.exception_type
    name = exception_name(typed) if typed else ""
    mapped = _mapped(name, 500, detail, in_stream=True, secrets=secrets)
    return mapped.status, mapped.words, mapped.error_type


def stream_events(translator: StreamTranslator, events: Iterator[Message]) -> Iterator[Event]:
    """Every Messages event ``events`` (a ConverseStream) makes, ended by the stop or an
    ``error`` event, begun as the server begins one: what the tests replay a stream through."""
    yield from translator.message_start()
    try:
        for event in events:
            yield from translator.feed_event(event)
    except Failed as failed:
        yield from translator.fail_stream(failed)
        return
    yield from translator.finish_stream()
