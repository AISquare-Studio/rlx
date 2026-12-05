"""Kimi Code CLI's session transcript (#111, KB2): its answers to ``types.AgentTranscript``.

A session is ``<KIMI_CODE_HOME>/sessions/wd_<slug>_<hash>/<session id>/``, its main agent's
record ``agents/main/wire.jsonl`` and each subagent's ``agents/<id>/wire.jsonl`` beside it.
Measured on Kimi Code 2.9.0 under tmux against a loopback model (the moments in
``tests/fixtures/agent_transcripts/kimi.json``): one JSON record a line, appended, each with a
``type`` and its time in epoch milliseconds (``time``), which this reader hands on as an ISO
``timestamp`` (:func:`stamped`) as every shared reader of a transcript expects.

- **A turn** opens with ``turn.prompt`` (``input``: its text parts; ``origin.kind``: ``user``
  for the human's words, ``task`` for a background task's news, ``system_trigger`` named
  ``stop_hook`` for a Stop hook that kept the turn going, ``subagent`` in a subagent's file)
  and ends with ``turn.ended`` (``reason`` ``completed``, ``cancelled`` for an Esc, ``failed``
  with its ``error``: a quota's ``name`` is ``APIProviderQuotaExhaustedError``).
- **The model's work** is ``context.append_loop_event`` records: ``event.type``
  ``content.part`` (``part.text``: its words), ``tool.call`` (``toolCallId``, ``name``,
  ``args``), ``tool.result`` and ``step.end``. Each model request leaves one ``usage.record``
  (``model``: the alias it ran, ``usage``: ``inputOther``, ``inputCacheRead``,
  ``inputCacheCreation``, ``output``) before what it said; a request the human cut short
  leaves none.
- **A permission prompt** is ``interaction.request`` (``kind`` ``approval``, its
  ``toolCallId``, ``request.toolName`` and ``request.display.command``), written before the
  call's own ``tool.call``, which follows its ``interaction.resolved``; a refusal is
  ``permission.record_approval_result`` ``rejected``. A question is the ``AskUserQuestion``
  call, then its ``interaction.request`` ``question``.
- **Context the hooks gave** is ``context.append_message`` with ``origin.kind``
  ``injection`` (a ``SessionStart`` hook's ``<hook_result …>``). A compaction writes
  ``context.apply_compaction``. Background work is ``task.started`` and ``task.terminated``
  (``info.taskId``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aisquare.core import ledger, prompt_origin
from aisquare.core.agent_adapters.transcripts import (
    YOU,
    PendingTool,
    TranscriptTail,
    dim_note,
    first_question,
    head_records,
    kept_input,
    lines_backwards,
    parse_line,
    question_lines,
    record_time,
    speaker_line,
    wrap,
)
from aisquare.core.agent_adapters.types import (
    FACT_CONTINUATION,
    FACT_DENIAL,
    FACT_EDIT,
    FACT_INTERRUPT,
    FACT_PROMPT,
    AnswerKey,
    AnswerKind,
    CallAsk,
    HoldsOpen,
    TranscriptFact,
    TurnsScan,
    UsageScan,
)
from aisquare.core.agent_adapters.usage_tally import (
    Tally,
    appended,
    carries_context,
    cut_turns,
    is_lookup_command,
    is_lookup_server,
    trace,
)
from aisquare.core.ledger import SessionLedger
from aisquare.core.pricing import RequestTokens
from aisquare.core.usage import Usage

SPEAKER = "kimi"
MAIN = "main"
"""The main agent's folder under a session's ``agents/``: a subagent's is its own id."""
WIRE = "wire.jsonl"
LOOP = "context.append_loop_event"
QUESTION_TOOL = "AskUserQuestion"
SUBAGENT_TOOL = "Agent"
PLAN_TOOL = "ExitPlanMode"
EDIT_TOOLS = frozenset({"Write", "Edit"})
"""Its tools that write a file, the ``path`` they name: the first call of one ends
exploration."""
_SHELL_TOOL = "Bash"
_MCP = re.compile(r"mcp__(?P<server>[^_]+(?:_[^_]+)*?)__")
_ANSWERS: Mapping[AnswerKind, tuple[AnswerKey, ...]] = {
    "permission": (AnswerKey("Approve once", ("1",)), AnswerKey("Reject", ("Escape",))),
    "question": (AnswerKey("Cancel", ("Escape",)),),
}
"""Its approval panel picks by number (``1. Approve once`` … ``3. Reject``) and Esc rejects;
its question panel picks an option by its number and Esc cancels (2.9.0, on screen)."""
_COUNTED = (b'"usage.record"', b'"tool.call"', b'"tool.result"', b'"injection"')
"""A line the usage scan reads holds one of these."""
_TURN_COUNTED = (*_COUNTED, b'"turn.prompt"')


def stamped(record: dict[str, Any]) -> dict[str, Any]:
    """``record`` with its ``time`` (epoch milliseconds) as an ISO ``timestamp`` in UTC, the
    shape every shared reader reads (``transcripts.record_time``, ``usage_tally``)."""
    raw = record.get("time")
    if "timestamp" in record or isinstance(raw, bool) or not isinstance(raw, int | float):
        return record
    with suppress(OverflowError, OSError, ValueError):
        when = datetime.fromtimestamp(raw / 1000, tz=UTC)
        record["timestamp"] = when.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return record


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _event(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """A loop record's ``event``; ``{}`` for any other record."""
    event = record.get("event") if record.get("type") == LOOP else None
    return event if isinstance(event, dict) else {}


def _origin(record: Mapping[str, Any]) -> Mapping[str, Any]:
    holder = record.get("message") if record.get("type") == "context.append_message" else record
    origin = holder.get("origin") if isinstance(holder, dict) else None
    return origin if isinstance(origin, dict) else {}


def _text(parts: object) -> str:
    """The text parts of a prompt's ``input`` or a message's ``content``, joined."""
    if not isinstance(parts, list):
        return ""
    return "\n".join(
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    )


def is_prompt(record: Mapping[str, Any]) -> bool:
    """Whether ``record`` is the human's prompt: a ``turn.prompt`` of ``origin.kind`` ``user``."""
    return record.get("type") == "turn.prompt" and _origin(record).get("kind") == "user"


def prompt_text(record: Mapping[str, Any]) -> str:
    return _text(record.get("input"))


def words(record: Mapping[str, Any]) -> str | None:
    """The model's words a record holds (a ``content.part`` of text), else ``None``."""
    event = _event(record)
    part = event.get("part") if event.get("type") == "content.part" else None
    text = part.get("text") if isinstance(part, dict) and part.get("type") == "text" else None
    return text if isinstance(text, str) else None


def _call(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    event = _event(record)
    return event if event.get("type") == "tool.call" else None


def _args(call: Mapping[str, Any]) -> Mapping[str, Any]:
    args = call.get("args")
    return args if isinstance(args, dict) else {}


def _question_input(args: Mapping[str, Any]) -> dict[str, Any]:
    """``AskUserQuestion``'s arguments as the transcript slot hands a card its questions
    (``multiSelect``, where Kimi's call says ``multi_select``)."""
    asked = args.get("questions")
    questions = [
        {
            **{k: v for k, v in q.items() if k != "multi_select"},
            "multiSelect": bool(q.get("multi_select")),
        }
        for q in (asked if isinstance(asked, list) else [])
        if isinstance(q, dict)
    ]
    return {**args, "questions": questions}


def _pending(call_id: str, name: str, args: Mapping[str, Any], at: datetime | None) -> PendingTool:
    given = _question_input(args) if name == QUESTION_TOOL else args
    kept, dropped = kept_input(given)
    command = _string(args.get("command"))
    summary = f"{name}({command})" if command else name
    return PendingTool(call_id, name, summary, kept, at, input_dropped=dropped)


def _approval(record: Mapping[str, Any]) -> tuple[str, PendingTool] | None:
    """An ``interaction.request`` for an approval as the call it asks about, by its id."""
    if record.get("type") != "interaction.request" or record.get("kind") != "approval":
        return None
    request = record.get("request")
    request = request if isinstance(request, dict) else {}
    call_id = _string(record.get("toolCallId")) or _string(request.get("toolCallId"))
    if not call_id:
        return None
    display = request.get("display")
    display = display if isinstance(display, dict) else {}
    args: dict[str, Any] = {}
    if isinstance(display.get("command"), str):
        args["command"] = display["command"]
    if isinstance(display.get("path"), str):
        args["path"] = display["path"]
    name = _string(request.get("toolName")) or "tool"
    return _string(record.get("id")), _pending(call_id, name, args, record_time(record))


# --- the tail: what the needs-you scan reads -----------------------------------------------


def _tail(file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
    """Back from the end to the human's newest prompt: the calls still waiting (an approval
    asked and not answered; a call with no result), the newest record's kind and the model's
    newest words."""
    pending: dict[str, PendingTool] = {}
    answered: set[str] = set()
    resolved: set[str] = set()
    newest, newest_at, key = "none", None, None
    text: list[str] = []
    text_at: datetime | None = None
    words_done = False
    seen = 0
    for offset, raw in lines_backwards(file, size, budget=budget):
        record = parse_line(raw)
        if record is None:
            continue
        record = stamped(record)
        seen += 1
        kind = record.get("type")
        at = record_time(record)
        said: str | None = None
        event = _event(record)
        if kind == "turn.ended" and record.get("reason") == "cancelled":
            said = "interrupted"
        elif kind == "interaction.resolved":
            resolved.add(_string(record.get("id")))
        elif event.get("type") == "tool.result":
            answered.add(_string(event.get("toolCallId")))
        elif (asked := _approval(record)) is not None:
            request_id, tool = asked
            if request_id not in resolved and tool.tool_use_id not in answered:
                pending.setdefault(tool.tool_use_id, tool)
            said = "assistant_tool"
        elif (call := _call(record)) is not None:
            call_id = _string(call.get("toolCallId"))
            if call_id and call_id not in answered:
                pending.setdefault(
                    call_id, _pending(call_id, _string(call.get("name")) or "tool", _args(call), at)
                )
            said = "assistant_tool"
            words_done = words_done or bool(text)
        elif (spoken := words(record)) is not None:
            said = "assistant_text"
            if not words_done:
                text.insert(0, spoken)
                text_at = text_at or at
        elif is_prompt(record):
            said = "user_prompt"
        if said is not None and newest == "none":
            newest, newest_at, key = said, at, str(offset)
            if said == "interrupted":
                break
        if said == "user_prompt" or seen >= 400:
            break
    return TranscriptTail(
        pending=tuple(reversed(list(pending.values()))),
        newest=newest,
        newest_at=newest_at,
        last_text="".join(text) if text else None,
        last_text_at=text_at,
        marker_key=key,
        cut_at=written if newest == "none" and seen >= 400 else None,
    )


# --- the page ------------------------------------------------------------------------------


def _page(record: dict[str, Any], width: int) -> list[str]:
    if is_prompt(record):
        return [YOU, *wrap(prompt_text(record), width), ""]
    spoken = words(record)
    if spoken is not None:
        return [speaker_line(SPEAKER), *wrap(spoken, width), ""] if spoken.strip() else []
    call = _call(record)
    if call is None:
        return []
    name = _string(call.get("name")) or "tool"
    args = _args(call)
    if name == QUESTION_TOOL:
        return [
            speaker_line(SPEAKER),
            *question_lines(_question_input(args)["questions"], width),
            "",
        ]
    shown = _pending("", name, args, None).summary
    return [speaker_line(SPEAKER), dim_note(shown, width), ""]


# --- usage ---------------------------------------------------------------------------------


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def request_tokens(record: Mapping[str, Any]) -> RequestTokens | None:
    """A ``usage.record``'s tokens: ``inputOther`` billed as input, the cache read and the cache
    written apart, the output (its thinking within)."""
    raw = record.get("usage") if record.get("type") == "usage.record" else None
    if not isinstance(raw, dict):
        return None
    return RequestTokens(
        input=_count(raw.get("inputOther")),
        cache_write_5m=_count(raw.get("inputCacheCreation")),
        cache_read=_count(raw.get("inputCacheRead")),
        output=_count(raw.get("output")),
    )


def _count_record(record: Mapping[str, Any], tally: Tally, found: Usage) -> None:
    """One record into ``found``: a request's tokens by its model, a call, a result's size and
    the context aisquare's hooks gave."""
    tokens = request_tokens(record)
    if tokens is not None:
        model = _string(record.get("model")).strip() or "unknown"
        tally.request(found, None, model, None, tokens)
        return
    event = _event(record)
    if event.get("type") == "tool.call":
        name = _string(event.get("name")) or "tool"
        server = _MCP.match(name)
        command = _args(event).get("command") if name == _SHELL_TOOL else None
        mcp = server is not None and is_lookup_server(server["server"])
        if mcp:
            trace(found, f"aisquare MCP tool called: {name}")
        tally.tool(
            found,
            name,
            _string(event.get("toolCallId")) or None,
            edits=name in EDIT_TOOLS,
            lookup=mcp or (isinstance(command, str) and is_lookup_command(command)),
        )
    elif event.get("type") == "tool.result":
        result = event.get("result")
        output = result.get("output") if isinstance(result, dict) else None
        found.tool_result_chars += len(output if isinstance(output, str) else _text(output))
    elif (
        record.get("type") == "context.append_message"
        and _origin(record).get("kind") == "injection"
    ):
        message = record.get("message")
        text = _text(message.get("content")) if isinstance(message, dict) else ""
        if carries_context(text):
            found.injected_chars += len(text)
            trace(found, "aisquare context in a hook's injection")


def usage(file: Path, state: str | None) -> UsageScan:
    tally = Tally.parse(state)
    found = Usage()
    for record in tally.read(file, _COUNTED, normalize=stamped):
        _count_record(record, tally, found)
    return tally.scan(found)


def turns(file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
    tally = Tally.parse(state)
    return cut_turns(
        tally,
        tally.read(file, _TURN_COUNTED, normalize=stamped),
        lambda record, found: _count_record(record, tally, found),
        is_prompt,
        day_of,
    )


# --- the ledger ----------------------------------------------------------------------------


def _ledger(file: Path, since: datetime | None, until: datetime | None) -> SessionLedger:
    row = SessionLedger(session_id="", role="", transcript_found=True)
    window = ledger.Window(row)
    trigger = "auto"
    for raw in ledger.entries(file, row):
        record = stamped(raw)
        if not ledger.within(record, since, until):
            continue
        kind = record.get("type")
        tokens = request_tokens(record)
        if tokens is not None:
            if row.baseline is None:
                row.baseline = tokens.input + tokens.cache_write_5m + tokens.cache_read
            window.request(tokens.input, tokens.cache_write_5m, tokens.cache_read, tokens.output)
        elif (call := _call(record)) is not None:
            command = _args(call).get("command")
            read = isinstance(command, str) and ledger.is_board_read(command)
            window.tool(_string(call.get("name")) or "tool", board_read=read)
        elif is_prompt(record):
            text = prompt_text(record)
            if " ".join(text.split()) == prompt_origin.WAKE_TEXT:
                window.wake()
            else:
                window.turn_ended()
        elif kind == "turn.ended":
            window.turn_ended()
        elif kind == "full_compaction.begin":
            trigger = "manual" if record.get("source") == "manual" else "auto"
        elif kind == "context.apply_compaction":
            window.compacted(trigger)
            trigger = "auto"
        elif kind == "context.append_message" and _origin(record).get("kind") == "injection":
            message = record.get("message")
            window.deltas(_text(message.get("content")) if isinstance(message, dict) else "")
    return window.finish()


def _context_tokens(file: Path) -> int | None:
    row = SessionLedger(session_id="", role="")
    latest: int | None = None
    for record in ledger.entries(file, row):
        tokens = request_tokens(record)
        if tokens is not None:
            latest = tokens.input + tokens.cache_write_5m + tokens.cache_read
    return latest


def _compacted_since(file: Path, since: datetime) -> bool:
    row = SessionLedger(session_id="", role="")
    for raw in ledger.entries(file, row):
        if raw.get("type") != "context.apply_compaction":
            continue
        at = record_time(stamped(raw))
        if at is not None and at >= since:
            return True
    return False


# --- the captain's reply, background work, activity ----------------------------------------


def _reply(file: Path, since: datetime | None) -> str | None:
    said: list[str] = []
    answered = cancelled = False
    try:
        lines = list(lines_backwards(file, file.stat().st_size, budget=1 << 22))
    except OSError:
        return None
    for _offset, raw in lines:
        record = parse_line(raw)
        if record is None:
            continue
        if is_prompt(record):
            at = record_time(stamped(record))
            if since is not None and at is not None and at < since:
                return None
            if cancelled:
                return ""  # cut short by Esc: what streamed before it is no reply
            return "\n".join(said).strip() if answered else None
        if record.get("type") == "turn.ended" and record.get("reason") == "cancelled":
            answered = cancelled = True
            continue
        spoken = words(record)
        if spoken is not None:
            answered = True
            said.insert(0, spoken)
        elif _call(record) is not None:
            answered = True
    return None


def _ms(value: object) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    with suppress(OverflowError, OSError, ValueError):
        return datetime.fromtimestamp(value / 1000, tz=UTC)
    return None


def _background(file: Path, since: datetime | None) -> list[str]:
    """The background tasks its turns started (``task.started``) not seen to end
    (``task.terminated``), and the background subagents not seen to finish, started at or
    after ``since``."""
    running: dict[str, datetime | None] = {}
    with file.open("rb") as handle:
        for raw in handle:
            if b'"task.' not in raw and b'"subagent.' not in raw:
                continue
            record = parse_line(raw)
            if record is None:
                continue
            kind = record.get("type")
            info = record.get("info")
            info = info if isinstance(info, dict) else {}
            if kind == "task.started" and _string(info.get("taskId")):
                running[info["taskId"]] = _ms(info.get("startedAt")) or _ms(record.get("time"))
            elif kind == "task.terminated":
                running.pop(_string(info.get("taskId")), None)
            elif kind == "subagent.spawned" and record.get("runInBackground") is True:
                running[f"agent:{_string(record.get('subagentId'))}"] = _ms(record.get("time"))
            elif kind in ("subagent.completed", "subagent.failed", "subagent.cancelled"):
                running.pop(f"agent:{_string(record.get('subagentId'))}", None)
    return [task for task, at in running.items() if since is None or at is None or at >= since]


_BEGINS = (b'"turn.prompt"', b'"content.part"', b'"tool.call"')


def _begun(file: Path, offset: int) -> bool:
    """A turn opened after ``offset``: a prompt of any origin (the human's, a task's news), or
    the model's words or call."""
    with file.open("rb") as handle:
        if handle.seek(0, 2) < offset:
            return True
        handle.seek(offset)
        for raw in handle:
            if not any(mark in raw for mark in _BEGINS):
                continue
            record = parse_line(raw)
            if record is None:
                return True  # a line it cannot read, counted as begun
            if record.get("type") == "turn.prompt" or words(record) is not None:
                return True
            if _call(record) is not None:
                return True
    return False


# --- who steered: aisquare outcomes ---------------------------------------------------------


def _prompt_fact(record: Mapping[str, Any], stamp: str) -> TranscriptFact | None:
    origin = _origin(record)
    kind, name = origin.get("kind"), origin.get("name")
    if kind == "user":
        text = prompt_text(record)
        wake = " ".join(text.split()) == prompt_origin.WAKE_TEXT
        return TranscriptFact(stamp, FACT_PROMPT, "wake" if wake else "text")
    if kind == "system_trigger" and name == "stop_hook":
        return TranscriptFact(stamp, FACT_CONTINUATION)
    if kind in ("task", "cron_job", "cron_missed"):
        return TranscriptFact(stamp, FACT_PROMPT, "notice")
    if kind == "plugin_command" or (
        kind == "skill_activation" and origin.get("trigger") == "user-slash"
    ):
        return TranscriptFact(stamp, FACT_PROMPT, "command")
    return None


def _facts(file: Path, start: int) -> tuple[list[TranscriptFact], int]:
    lines, consumed, restarted = appended(file, start)
    found: list[TranscriptFact] = []
    for raw in lines:
        record = parse_line(raw) if raw else None
        if record is None:
            continue
        # A subagent's wire (``related_files``) adds its edits and refusals alone: its every
        # record names its agent (``agentId``: ``agent-0``…), the session's own ``main``.
        main = record.get("agentId", MAIN) == MAIN
        stamp = _string(stamped(record).get("timestamp"))
        if not stamp:
            continue
        kind = record.get("type")
        if kind == "turn.prompt" and main:
            fact = _prompt_fact(record, stamp)
            if fact is not None:
                found.append(fact)
        elif kind == "turn.ended" and main and record.get("reason") == "cancelled":
            found.append(TranscriptFact(stamp, FACT_INTERRUPT))
        elif kind == "permission.record_approval_result":
            result = record.get("result")
            if isinstance(result, dict) and result.get("decision") == "rejected":
                found.append(TranscriptFact(stamp, FACT_DENIAL))
        elif (call := _call(record)) is not None and call.get("name") in EDIT_TOOLS:
            path = _args(call).get("path")
            if isinstance(path, str) and path:
                found.append(TranscriptFact(stamp, FACT_EDIT, path))
    return found, (0 if restarted else start) + consumed


# --- the reader ----------------------------------------------------------------------------


def _one_per_line(
    lines: Iterable[tuple[int, bytes]],
) -> Iterator[tuple[int, dict[str, Any] | None]]:
    for offset, raw in lines:
        record = parse_line(raw)
        yield offset, (stamped(record) if record is not None else None)


class KimiTranscript:
    """Kimi Code CLI's answers to the transcript slot (``types.AgentTranscript``)."""

    speaker = SPEAKER

    def records(
        self, lines: Iterable[tuple[int, bytes]], ahead: Iterable[tuple[int, bytes]] = ()
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        return _one_per_line(lines)  # one whole record a line: none read ahead

    def tail_facts(self, file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
        return _tail(file, size, budget, written)

    def page_lines(self, record: dict[str, Any], width: int) -> list[str]:
        return _page(record, width)

    def call_asks(self, tool: PendingTool) -> CallAsk:
        if tool.name == QUESTION_TOOL:
            return "question"
        if tool.name == PLAN_TOOL:
            return "plan"
        return "subagent" if tool.name == SUBAGENT_TOOL else "tool"

    def call_mark(self, tool: PendingTool) -> str | None:
        """What its panel shows of the call: a command (``$ <command>``), a file's base name, a
        question's words."""
        if tool.name == QUESTION_TOOL:
            return first_question(tool.input)
        command = tool.input.get("command")
        if isinstance(command, str) and command:
            return command
        path = tool.input.get("path")
        return (
            path.replace("\\", "/").rsplit("/", 1)[-1] if isinstance(path, str) and path else None
        )

    def answer_keys(self, kind: AnswerKind, options: int = 0) -> tuple[AnswerKey, ...]:
        keys = _ANSWERS.get(kind, ())
        if kind != "question":
            return keys
        picks = tuple(AnswerKey(str(n), (str(n),)) for n in range(1, min(options, 9) + 1))
        return (*picks, *keys)

    def usage(self, file: Path, state: str | None) -> UsageScan:
        """Its ``usage.record`` lines, a request each, by the model alias it ran, unpriced: a
        Kimi plan includes them (``pricing.included_in_plan``)."""
        return usage(file, state)

    def ledger(
        self, file: Path, *, since: datetime | None, until: datetime | None
    ) -> SessionLedger:
        return _ledger(file, since, until)

    def context_tokens(self, file: Path) -> int | None:
        return _context_tokens(file)

    def compacted_since(self, file: Path, since: datetime) -> bool:
        return _compacted_since(file, since)

    def reply_since(self, file: Path, since: datetime | None) -> str | None:
        return _reply(file, since)

    def held_open(self, args: Sequence[str]) -> HoldsOpen | None:
        """None, unmeasured: nothing is asked of the process table for it."""
        return None

    def server_note(self, run: Sequence[str]) -> str:
        return ""  # no process of its holds a session for others (``held_open``)

    def conversations(self, home: Path) -> Iterator[tuple[str, Path]]:
        """``sessions/<workspace>/<id>/agents/main/wire.jsonl``, by the session's folder."""
        with suppress(OSError):
            for path in (home / "sessions").glob(f"*/*/agents/{MAIN}/{WIRE}"):
                yield path.parents[2].name, path

    def opening(self, file: Path) -> tuple[str | None, str | None]:
        """The workspace its session ran in (``changeNotifier.snapshot``'s one primary root) and
        the human's first prompt."""
        cwd: str | None = None
        first: str | None = None
        for record in head_records(file):
            if cwd is None and record.get("type") == "changeNotifier.snapshot":
                roots = record.get("workspacePrimaryByWorkspace")
                found = list(roots.values()) if isinstance(roots, dict) else []
                cwd = found[0] if len(found) == 1 and isinstance(found[0], str) else None
            if first is None and is_prompt(record):
                first = prompt_text(record) or None
            if cwd is not None and first is not None:
                break
        return cwd, first

    def background_work(self, file: Path, since: datetime | None) -> list[str]:
        return _background(file, since)

    def activity_since(self, file: Path, offset: int) -> bool:
        return _begun(file, offset)

    def turns(self, file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
        return turns(file, state, day_of)

    def related_files(self, file: Path) -> list[Path]:
        """Its subagents' wires: ``agents/<id>/wire.jsonl`` beside the main agent's folder."""
        if file.name != WIRE or file.parent.name != MAIN:
            return []
        try:
            return sorted(
                folder / WIRE
                for folder in file.parent.parent.iterdir()
                if folder.name != MAIN and (folder / WIRE).is_file()
            )
        except OSError:
            return []

    def parent_session(self, file: Path) -> str | None:
        """None: a subagent's wire is under its session's ``agents/``, never listed apart."""
        return None

    def facts(self, file: Path, start: int) -> tuple[list[TranscriptFact], int]:
        return _facts(file, start)
