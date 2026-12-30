"""Kimi Code CLI's tokens: its answers to ``AgentTranscript.usage`` and ``turns`` (read
INCREMENTALLY, kept between scans in a ``usage_tally.Tally``), ``ledger``, ``context_tokens``
and ``compacted_since``, off a session's wire journals (KB2 of #111; ``kimi_transcript`` has
where they are and their records).

Measured on 2.9.0 with the native suite's loopback model (``tests/fixtures/kimi_wire/``):

- **Every model request** leaves one ``usage.record``: ``{agentId, model, usage: {inputOther,
  output, inputCacheRead, inputCacheCreation}, usageScope}``, written before the calls its
  response makes. The four are apart (``inputOther`` is the input that is neither read from
  the cache nor written to it), and the context the request was sent with is their input
  sum. ``usageScope`` is ``turn`` for a turn's step, ``prediction`` for a prompt prediction,
  ``session`` for any other request of the session's own (Kimi's code): each is a request
  its plan counts, and is counted; the context is read off a ``turn`` one alone.
- **The model** a record names is the one its config calls it: ``kimi-code/k3.1-pro`` after a
  ``kimi login`` (``k3.1-pro`` to the price table), ``__kimi_env_model__`` for the one the
  ``KIMI_MODEL_*`` environment names. A turn's ``turn.ended`` names the model that answered
  (``replyModel.model``, ``k3.1-pro``), after the turn's requests: from then on a request
  under that name is counted under the model it stood for. So the session's first turn on an
  environment's model is counted under its name, and every request is counted the same
  however the reads are cut (a Stop's scan ends before its turn's end is written). Every Kimi
  model is included in the Kimi plan, never priced (``KimiAdapter.price_table``).
- **Subagents** run in the session, each request of theirs a ``usage.record`` in their own
  journal (``agents/agent-<n>/wire.jsonl``), read with the main one in time order.
- **Tool calls** are the ``tool.call`` events by name; ``Write`` and ``Edit`` edit a file. A
  ``Bash`` that runs ``aisquare repo`` is a lookup.
- **Injected characters** are the messages of Kimi's own (no ``user`` origin) that hold
  aisquare's context markers (a hook's ``additionalContext``).
- **Compaction** is a ``context.apply_compaction`` (Kimi's code: not measured).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import Any

from aisquare.core import ledger, transcripts
from aisquare.core.agent_adapters.kimi_transcript import (
    COMPACTED,
    EDIT_TOOLS,
    ENDED,
    LOOP,
    MAIN,
    MESSAGE,
    PROMPT,
    SHELL_TOOL,
    TRANSCRIPT,
    event,
    human_prompt,
    parse,
    stamped,
    typed,
)
from aisquare.core.agent_adapters.transcripts import lines_backwards, record_time
from aisquare.core.agent_adapters.types import TurnsScan, UsageScan
from aisquare.core.agent_adapters.usage_tally import (
    Tally,
    carries_context,
    cut_turns,
    is_lookup_command,
    is_lookup_server,
    trace,
)
from aisquare.core.ledger import SessionLedger
from aisquare.core.pricing import RequestTokens
from aisquare.core.usage import Usage

USAGE = "usage.record"
TURN_SCOPE = "turn"
_WANTED = (
    b'"usage.record"',
    b'"turn.ended"',
    b'"tool.call"',
    b'"tool.result"',
    b"<aisquare-",
)
"""A line :func:`usage` may count carries one of these."""
_TURN_WANTED = (*_WANTED, b'"turn.prompt"')
"""And a line that may open a turn (:func:`turns`)."""
_MCP = "mcp__"
"""How an MCP tool's name begins, ``mcp__<server>__<tool>`` (Kimi Code's ``mcp.json``
tools, named as Claude Code names them)."""


def _files(file: Path) -> list[Path]:
    """The session's main journal, then its subagents' (``KimiTranscript.related_files``)."""
    return [file, *TRANSCRIPT.related_files(file)]


def _read(tally: Tally, file: Path, wanted: tuple[bytes, ...]) -> list[dict[str, Any]]:
    """What each of the session's journals appended since the tally's last read, in time
    order (the main journal's first where two say the same time)."""
    found: list[tuple[str, int, int, dict[str, Any]]] = []
    for order, path in enumerate(_files(file)):
        for index, record in enumerate(tally.read(path, wanted, stamped)):
            stamp = record.get("timestamp")
            found.append((stamp if isinstance(stamp, str) else "", order, index, record))
    found.sort(key=lambda item: item[:3])
    return [record for *_, record in found]


def replied_model(record: Mapping[str, Any]) -> str | None:
    """The model a ``turn.ended`` says answered the turn: its ``replyModel``, else its last
    step's."""
    reply = record.get("replyModel")
    model = reply.get("model") if isinstance(reply, dict) else None
    if isinstance(model, str) and model.strip():
        return model.strip()
    steps = record.get("modelSteps")
    for step in reversed(steps if isinstance(steps, list) else []):
        if isinstance(step, dict) and step.get("role") == "step":
            named = step.get("model")
            if isinstance(named, str) and named.strip():
                return named.strip()
    return None


def usage(file: Path, state: str | None) -> UsageScan:
    """What the session's journals added since ``state`` (module docstring)."""
    tally = Tally.parse(state)
    found = Usage()
    for record in _read(tally, file, _WANTED):
        _count(record, tally, found)
    return tally.scan(found)


def turns(file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
    """:func:`usage`, cut at each prompt the human typed into the main agent
    (``kimi_transcript.human_prompt``) and wherever the local day changes
    (``usage_tally.cut_turns``). The state is :func:`usage`'s."""
    tally = Tally.parse(state)
    return cut_turns(
        tally,
        _read(tally, file, _TURN_WANTED),
        lambda record, found: _count(record, tally, found),
        _opens,
        day_of,
    )


def _opens(record: Mapping[str, Any]) -> bool:
    agent = record.get("agentId")
    return (agent is None or agent == MAIN) and bool((human_prompt(record) or "").strip())


def _count_of(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def record_tokens(record: Mapping[str, Any]) -> RequestTokens | None:
    """The four billed kinds of a ``usage.record``, or ``None`` for a record that is none."""
    if record.get("type") != USAGE:
        return None
    raw = record.get("usage")
    if not isinstance(raw, dict):
        return None
    return RequestTokens(
        input=_count_of(raw.get("inputOther")),
        cache_write_5m=_count_of(raw.get("inputCacheCreation")),
        cache_read=_count_of(raw.get("inputCacheRead")),
        output=_count_of(raw.get("output")),
    )


_ASKED_AS = "\x00"
"""``Tally.turns`` holds what each name stood for (``name → model``) and, under this and an
agent's id, the name its newest ``turn`` request was asked by."""


def _named(record: Mapping[str, Any]) -> str:
    named = record.get("model")
    return named.strip() if isinstance(named, str) and named.strip() else "unknown"


def _count(record: Mapping[str, Any], tally: Tally, found: Usage) -> None:
    """Count one journal record into ``found``: a request's tokens, a call, a result; and
    learn what a model's name stood for at a turn's end (module docstring)."""
    from aisquare.core.agent_adapters.kimi import PRICE_TABLE

    kind = record.get("type")
    agent = _ASKED_AS + str(record.get("agentId") or MAIN)
    if kind == USAGE:
        tokens = record_tokens(record)
        if tokens is None:
            return
        named = _named(record)
        if record.get("usageScope") == TURN_SCOPE:
            tally.turns.pop(agent, None)
            tally.turns[agent] = named
        tally.request(found, PRICE_TABLE, tally.turns.get(named, named), None, tokens)
    elif kind == ENDED:
        asked_as, answered = tally.turns.get(agent), replied_model(record)
        if asked_as is not None and answered is not None and answered != asked_as:
            tally.turns.pop(asked_as, None)
            tally.turns[asked_as] = answered  # newest last: the LRU the tally keeps
    elif kind == LOOP:
        _loop_event(event(record), tally, found)
    elif kind in (MESSAGE, PROMPT):
        text = _message_text(record)
        if not carries_context(text):
            return
        if typed(record):
            trace(found, "aisquare context in a user message")
        else:
            found.injected_chars += len(text)
            trace(found, "aisquare context in a message of Kimi Code's own")


def _message_text(record: Mapping[str, Any]) -> str:
    if record.get("type") == PROMPT:
        parts: object = record.get("input")
    else:
        message = record.get("message")
        parts = message.get("content") if isinstance(message, dict) else None
    if isinstance(parts, str):
        return parts
    texts: Iterable[object] = (
        part.get("text")
        for part in (parts if isinstance(parts, list) else [])
        if isinstance(part, dict)
    )
    return "\n".join(text for text in texts if isinstance(text, str))


def _loop_event(found_event: Mapping[str, Any], tally: Tally, found: Usage) -> None:
    what = found_event.get("type")
    if what == "tool.result":
        result = found_event.get("result")
        output = result.get("output") if isinstance(result, dict) else None
        found.tool_result_chars += len(output) if isinstance(output, str) else 0
        return
    if what != "tool.call":
        return
    name = found_event.get("name")
    name = name if isinstance(name, str) and name else "tool"
    arguments = found_event.get("args")
    command = arguments.get("command") if isinstance(arguments, dict) else None
    server = name.removeprefix(_MCP).split("__", 1)[0] if name.startswith(_MCP) else ""
    lookup = (bool(server) and is_lookup_server(server)) or (
        name == SHELL_TOOL and isinstance(command, str) and is_lookup_command(command)
    )
    if server and is_lookup_server(server):
        trace(found, f"aisquare MCP tool called: {name}")
    call_id = found_event.get("toolCallId")
    tally.tool(
        found,
        name,
        call_id if isinstance(call_id, str) else None,
        edits=name in EDIT_TOOLS,
        lookup=lookup,
    )


# --- the token ledger (#296's WS-0), the context now, a compaction ------------------------------


def read_ledger(file: Path, *, since: datetime | None, until: datetime | None) -> SessionLedger:
    """The counts of the main journal ``file``, from the records stamped in ``[since,
    until]``: each ``usage.record`` a request, its input split as written; the baseline the
    first ``turn`` request's context; a wake the fleet's nudge typed as a prompt (its window
    closes at the turn's end or another prompt); a delta the blocks aisquare's hooks hand
    Kimi; a compaction its ``context.apply_compaction`` (trigger ``unknown``); a tool call by
    name, a board read a ``Bash`` that only reads the board."""
    row = SessionLedger(session_id="", role="", transcript_found=True)
    window = ledger.Window(row)
    for raw in ledger.entries(file, row):
        record = stamped(raw)
        kind = record.get("type")
        tokens = record_tokens(record)
        scoped = record.get("usageScope") == TURN_SCOPE
        if tokens is not None and scoped and row.baseline is None:
            row.baseline = tokens.prompt  # the session's first, whatever the window
        if not ledger.within(record, since, until):
            continue
        if tokens is not None:
            window.request(tokens.input, tokens.cache_write, tokens.cache_read, tokens.output)
        elif kind == COMPACTED:
            window.compacted("unknown")
        elif kind == ENDED and record.get("agentId", MAIN) == MAIN:
            window.turn_ended()
        elif kind == PROMPT and record.get("agentId", MAIN) == MAIN:
            text = human_prompt(record)
            if text is not None and ledger.WAKE_MARKER in text:
                window.wake()
            elif text is not None and text.strip():
                window.turn_ended()  # someone typed
            window.deltas(_message_text(record))
        elif kind == MESSAGE and not typed(record):
            window.deltas(_message_text(record))  # Kimi's own context: a hook's among it
        elif kind == LOOP:
            found = event(record)
            if found.get("type") == "tool.call":
                name = found.get("name")
                name = name if isinstance(name, str) and name else "tool"
                arguments = found.get("args")
                command = arguments.get("command") if isinstance(arguments, dict) else None
                shell = name == SHELL_TOOL and isinstance(command, str)
                board_read = shell and isinstance(command, str) and ledger.is_board_read(command)
                window.tool(name, board_read=board_read)
    return window.finish()


def _context(record: dict[str, Any]) -> int | None:
    if record.get("usageScope") != TURN_SCOPE:
        return None
    tokens = record_tokens(record)
    return tokens.prompt if tokens is not None else None


def context_tokens(file: Path) -> int | None:
    """The context now: the newest ``turn`` ``usage.record``'s input, read from the main
    journal's tail (``transcripts.latest_in_tail``)."""
    return transcripts.latest_in_tail(file, _context)


def compacted_since(file: Path, since: datetime) -> bool:
    """Whether a ``context.apply_compaction`` was written at or after ``since``, read from
    the main journal's tail."""
    window = 262_144
    size = transcripts.size(file)
    while True:
        reached = False
        for raw in transcripts.tail_entries(file, window):
            record = stamped(raw)
            stamp = ledger.stamped(record)
            if stamp is None:
                continue
            if stamp < since:
                reached = True
            elif record.get("type") == COMPACTED:
                return True
        if reached or window >= size:
            return False
        window *= 4


_NEWEST_REQUEST_BYTES = 8 * 1024 * 1024
"""How far back from a journal's end its newest request is looked for."""


def latest_model(file: Path, since: datetime) -> str | None:
    """The model that answered the session's newest request since ``since``, by the name its
    config calls it (``kimi-code/k3.1-pro``, what ``--model`` takes too): the one place Kimi Code
    says what a session runs, on disk before its ``Stop`` hook is called (2.9.0,
    ``agentExternalHooksService.runStop``). Its ``SessionStart`` names its home's default.
    ``None`` for no request since, or a journal that cannot be read."""
    with suppress(OSError):
        for _, raw in lines_backwards(file, file.stat().st_size, budget=_NEWEST_REQUEST_BYTES):
            record = parse(raw)
            if record is None:
                continue
            at = record_time(record)
            if at is not None and at < since:
                return None
            if record.get("type") != USAGE or record.get("usageScope") != TURN_SCOPE:
                continue
            if record.get("agentId", MAIN) == MAIN and isinstance(record.get("model"), str):
                return str(record["model"]).strip() or None
    return None
