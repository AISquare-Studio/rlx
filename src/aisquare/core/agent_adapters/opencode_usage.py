"""An opencode session's tokens and cost, off its journal (:mod:`opencode_transcript`): its
answers to ``AgentTranscript.usage`` and ``turns``, ``ledger``, ``context_tokens`` and
``compacted_since``.

- **A request** is a ``step`` record, written after the calls it made; a ``compaction``'s; and a
  ``usage`` record, what the session spent beside them (its title: opencode counts that in the
  session's sum and tells it nowhere else). Together they are the session's sum in opencode.
- **Its tokens** are apart: ``input`` is neither read from the cache nor written to it, and
  ``reasoning`` is beside ``output`` and paid as output, so rlx counts it there.
- **Its cost** is opencode's own (:mod:`opencode_prices`).
- **A subagent's** are in its own journal, which the usage sweep counts under its parent.
- **A copy's past** (``was``: a fork's, a moved session's) is counted where it was spent.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from aisquare.core import ledger, transcripts
from aisquare.core.agent_adapters import opencode_prices
from aisquare.core.agent_adapters.opencode_transcript import (
    EDIT_TOOLS,
    SHELL_TOOL,
    human_prompt,
    rlx_note,
    tool_input,
)
from aisquare.core.agent_adapters.types import TurnsScan, UsageScan
from aisquare.core.agent_adapters.usage_tally import (
    Tally,
    cut_turns,
    is_lookup_command,
    is_lookup_server,
    trace,
)
from aisquare.core.ledger import SessionLedger
from aisquare.core.pricing import RequestTokens
from aisquare.core.usage import Usage

_WANTED = tuple(
    f'"type":"{kind}"'.encode()
    for kind in ("step", "compaction", "usage", "call", "result", "note", "context", "prompt")
)


def request_tokens(record: Mapping[str, Any]) -> RequestTokens | None:
    """What the request a record tells of was billed for, or ``None`` for a record of none."""
    raw = record.get("tokens")
    if not isinstance(raw, dict):
        return None

    def count(kind: str) -> int:
        value = raw.get(kind)
        return value if isinstance(value, int) and value > 0 else 0

    return RequestTokens(
        input=count("input"),
        cache_write_5m=count("cache_write"),
        cache_read=count("cache_read"),
        output=count("output") + count("reasoning"),
    )


def _words(record: Mapping[str, Any]) -> str:
    text = record.get("text")
    return text if isinstance(text, str) else ""


def _length(record: Mapping[str, Any]) -> int:
    """How long a record's words were before they were cut."""
    cut = record.get("cut")
    return cut if isinstance(cut, int) else len(_words(record))


def _runs(record: Mapping[str, Any]) -> str:
    """The command a ``call`` runs in a shell, else ``""``."""
    command = tool_input(record).get("command") if record.get("name") == SHELL_TOOL else None
    return command if isinstance(command, str) else ""


def usage(file: Path, state: str | None) -> UsageScan:
    tally = Tally.parse(state)
    found = Usage()
    for record in tally.read(file, _WANTED):
        _count(record, tally, found)
    return tally.scan(found)


def turns(file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
    """:func:`usage`, cut at each message of the person's and wherever the local day changes."""
    tally = Tally.parse(state)
    return cut_turns(
        tally,
        tally.read(file, _WANTED),
        lambda record, found: _count(record, tally, found),
        lambda record: human_prompt(record) is not None and "was" not in record,
        day_of,
    )


def _count(record: Mapping[str, Any], tally: Tally, found: Usage) -> None:
    if "was" in record:
        return
    kind = record.get("type")
    tokens = request_tokens(record)
    if tokens is not None and tokens.total:
        named = record.get("model")
        model = named if isinstance(named, str) and named else "unknown"
        key = record.get("id") if kind == "step" else None
        price = opencode_prices.price_of(record)
        tally.request(found, price, model, key if isinstance(key, str) else None, tokens)
    elif kind == "call":
        name = str(record.get("name") or "tool")
        lookup = is_lookup_server(name)
        if lookup:
            trace(found, f"aisquare MCP tool called: {name}")
        call = record.get("id")
        tally.tool(
            found,
            name,
            call if isinstance(call, str) else None,
            edits=name in EDIT_TOOLS,
            lookup=lookup or is_lookup_command(_runs(record)),
            billed_after=True,
        )
    elif kind == "result":
        found.tool_result_chars += _length(record)
    elif kind == "context" or (kind == "note" and rlx_note(record)):
        found.injected_chars += _length(record)
        trace(found, "aisquare context in a message of its plugin's")


def read_ledger(file: Path, *, since: datetime | None, until: datetime | None) -> SessionLedger:
    row = SessionLedger(session_id="", role="", transcript_found=True)
    window = ledger.Window(row)
    for record in ledger.entries(file, row):
        if "was" in record:
            continue
        kind, tokens = record.get("type"), request_tokens(record)
        if kind == "step" and tokens is not None and row.baseline is None:
            row.baseline = tokens.prompt  # the session's first, whatever the window
        if not ledger.within(record, since, until):
            continue
        if tokens is not None:
            window.request(tokens.input, tokens.cache_write, tokens.cache_read, tokens.output)
        if kind == "compaction" and record.get("state") == "ended":
            window.compacted(str(record.get("reason") or "unknown"))
        elif kind == "turn" and record.get("state") != "began":
            window.turn_ended()
        elif kind in ("prompt", "note", "context"):
            text = _words(record)
            if ledger.WAKE_MARKER in text:
                window.wake()
            elif kind == "prompt":
                window.turn_ended()  # someone typed
            window.deltas(text)
        elif kind == "call":
            name = str(record.get("name") or "tool")
            window.tool(name, board_read=ledger.is_board_read(_runs(record)))
    return window.finish()


def context_tokens(file: Path) -> int | None:
    def sent(record: dict[str, Any]) -> int | None:
        tokens = request_tokens(record) if record.get("type") == "step" else None
        return tokens.prompt or None if tokens is not None else None

    return transcripts.latest_in_tail(file, sent)


def compacted_since(file: Path, since: datetime) -> bool:
    window = 262_144
    while True:
        reached = False
        for record in transcripts.tail_entries(file, window):
            stamp = ledger.stamped(record)
            if stamp is None:
                continue
            if stamp < since:
                reached = True
            elif record.get("type") == "compaction" and record.get("state") == "ended":
                return True
        if reached or window >= transcripts.size(file):
            return False
        window *= 4
