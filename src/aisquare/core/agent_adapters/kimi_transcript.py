"""Kimi Code CLI's session transcript, its wire journal: the transcript slot's answers for
``kimi`` (``types.AgentTranscript``, KB2 of #111), and where a session's journal is.

Measured on Kimi Code CLI 2.9.0 with the native suite's loopback model (``tests/
test_kimi_native_wire.py``, whose recording is ``tests/fixtures/kimi_wire/``):

- **Where.** A session is ``<KIMI_CODE_HOME>/sessions/<workspace>/session_<uuid>/``: its
  ``state.json`` (``cwd``, its agents), the main agent's journal ``agents/main/wire.jsonl``
  and each subagent's beside it, ``agents/agent-<n>/wire.jsonl``. The Stop hook's
  ``transcript_path`` is the main journal (2.9.0's ``wire.journalPath()``).
- **Lines.** One JSON record a line, appended (never held open: each write appends), its first
  ``{"type": "metadata", "protocol_version": "1.5", …}``. Every other record has a ``type``,
  the ``agentId`` that wrote it and ``time``, epoch milliseconds: :func:`parse` gives each a
  ``timestamp`` from it, ISO 8601 UTC, as the shared readers ask (``transcripts.record_time``).
- **The conversation.** A prompt is a ``turn.prompt`` (its ``input`` text parts, ``origin``
  ``{"kind": "user"}`` for the human's), copied as a ``context.append_message`` beside the
  context Kimi adds itself (``origin`` ``injection``: the date, the permission mode; a
  summary, ``compaction_summary``). Kimi opens a turn of its own on a background task's news
  (``origin`` ``task``). The
  agent's side is ``context.append_loop_event`` records, each one ``event``: a response is a
  step, ``step.begin`` to ``step.end`` (its ``usage``), and in it ``content.part`` (``part``
  of ``type`` ``text`` or ``think``), ``tool.call`` (``toolCallId``, ``name``, ``args``) and
  ``tool.result`` (``toolCallId``, ``result.output``, ``result.isError``). A turn ends with
  ``turn.ended``: ``reason`` ``completed``, ``cancelled`` (an Esc), ``failed`` (its
  ``error``: ``name`` the error class, ``APIProviderQuotaExhaustedError`` at a quota,
  ``message``, ``details.statusCode``) or ``blocked``.
- **A dialog.** A call that waits on the human is an ``interaction.request`` (``id``,
  ``kind`` ``approval`` or ``question``, ``toolCallId``, ``request``: an approval's
  ``toolName``, ``action`` and ``display``, ``{"kind": "command", "command": …}`` for a
  command; a question's ``questions``) written while the dialog is up, BEFORE its call:
  the ``tool.call`` is written once it is answered, after ``interaction.resolved`` (``id``,
  ``response.decision``) and ``permission.record_approval_result``. A refused call's
  result says so (``isError``), and the turn goes on.
- **Tokens.** Each model request leaves a ``usage.record`` (``kimi_usage``).
- **Subagents.** The ``Agent`` tool runs one in the same session: ``subagent.spawned`` (its
  ``subagentId``, ``agent-<n>``, and the call that started it), ``subagent.completed`` and
  its own journal beside the main one, read with it (:meth:`KimiTranscript.related_files`).

A refusal is ``permission.record_approval_result`` (``result.decision`` ``rejected``), a
background command ``task.started`` until ``task.terminated`` (``info.taskId``). coder-kimi-
fleet's recording (draft ``81c490b``) adds an Esc's ``turn.cancel``, ``/compact``'s
``context.apply_compaction``, a task's news and a monthly quota's 429.

Read from Kimi Code 2.9.0's own code, not measured: a Stop hook's block is queued
(``loop.notify``) and taken as a turn of its own, ``origin`` ``system_trigger`` ``stop_hook``;
the other origins that open one (``startsNewTurn``) are ``cron_job``, ``cron_missed``,
``plugin_command`` and ``skill_activation`` with ``trigger`` ``user-slash``; a subagent run
in the background is ``subagent.spawned`` with ``runInBackground`` and its ``taskId``, until
``subagent.completed``, ``failed`` or ``cancelled``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

from aisquare.core import prompt_origin
from aisquare.core.agent_adapters.transcripts import (
    DIM,
    MAX_LINE,
    OFF,
    TAIL_NOTHING,
    TAIL_RECORDS,
    YOU,
    PendingTool,
    Prompted,
    PromptLine,
    TranscriptTail,
    asked_at,
    dim_note,
    first_question,
    head_records,
    kept_input,
    lines_backwards,
    lines_forward,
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
    EndedTurn,
    HoldsOpen,
    TranscriptFact,
    TurnsScan,
    UsageScan,
)
from aisquare.core.ledger import SessionLedger

SPEAKER = "kimi"
WIRE = "wire.jsonl"
"""An agent's journal, in its folder under the session's ``agents/``."""
MAIN = "main"
"""The session's own agent: its journal is the session's transcript."""
SESSIONS = "sessions"
STATE = "state.json"

SESSION_ID = re.compile(r"session_[0-9a-fA-F-]{1,64}")
"""A session's id, its folder's name (``kimi -S <id>``)."""
_SUBAGENT_DIR = re.compile(r"agent-\d{1,9}")

LOOP = "context.append_loop_event"
MESSAGE = "context.append_message"
PROMPT = "turn.prompt"
ENDED = "turn.ended"
CANCEL = "turn.cancel"
COMPACTED = "context.apply_compaction"
APPROVAL = "permission.record_approval_result"
TASK_STARTED = "task.started"
TASK_ENDED = "task.terminated"
ASKED = "interaction.request"
ANSWERED = "interaction.resolved"

USER = "user"
"""A prompt's ``origin.kind`` when the human typed it."""
STOP_HOOK = "stop_hook"
"""``origin.name`` of a Stop hook's block, a ``system_trigger`` message that runs a turn."""

QUESTION_TOOL = "AskUserQuestion"
"""Kimi Code's tool for asking the human: ``questions`` of ``question``, ``header`` and
``options`` of ``label`` and ``description``, as Claude Code's."""
PLAN_TOOL = "ExitPlanMode"
SUBAGENT_TOOLS = frozenset({"Agent", "AgentSwarm"})
EDIT_TOOLS = frozenset({"Write", "Edit"})
"""Its tools that change a file, each naming it ``path``."""
SHELL_TOOL = "Bash"

_ANSWERS: Mapping[AnswerKind, tuple[AnswerKey, ...]] = {
    "permission": (AnswerKey("1", ("1",)), AnswerKey("2", ("2",)), AnswerKey("No", ("Escape",))),
    "question": (AnswerKey("Cancel", ("Escape",)),),
}
"""Kimi Code 2.9.0's approval (``1. Approve once``, ``2. Approve for this session``, ``3.
Reject``, ``4. Reject with feedback``, each chosen by its digit; Esc rejects, and the turn
goes on) and question (``[n]`` each option by its digit, then its own ``Other``; Esc
cancels), measured by ``tests/test_kimi_native_wire.py``: a ``1`` approved a write once and
answered a question's first option (``interaction.resolved``'s ``method`` ``number_key``)."""

_RAW_HEAD = 1024
"""How much of a line too long to parse holds its record's own keys: ``type``, ``agentId``
and an event's ``type`` and ids come before any content."""
_RAW_RESULT = re.compile(rb'"type":"tool\.result"')
_RAW_CALL_ID = re.compile(rb'"toolCallId":"([^"\\]{1,256})"')
_REPLY_MAX_BYTES = 64_000_000


def parse(raw: bytes) -> dict[str, Any] | None:
    """One journal line as a record, its ``time`` (epoch milliseconds) also its
    ``timestamp`` (ISO 8601 UTC, what every shared reader takes); ``None`` for a line that
    is none (too long, not JSON, not an object)."""
    if len(raw) > MAX_LINE:
        return None
    try:
        record = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    return stamped(record)


def stamped(record: dict[str, Any]) -> dict[str, Any]:
    """``record`` with a ``timestamp`` read off its ``time`` (its ``created_at``, the
    metadata line's), when it has one and no ``timestamp`` yet."""
    if "timestamp" not in record:
        stamp = iso_time(record.get("time", record.get("created_at")))
        if stamp is not None:
            record["timestamp"] = stamp
    return record


def iso_time(millis: object) -> str | None:
    """Epoch milliseconds as ``2026-12-05T08:49:14.517Z`` (which sorts as it reads), or
    ``None`` for what is not a time."""
    if not isinstance(millis, int | float) or isinstance(millis, bool) or millis <= 0:
        return None
    try:
        when = datetime.fromtimestamp(millis / 1000, UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def event(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """A loop event record's ``event``, else ``{}``."""
    found = record.get("event") if record.get("type") == LOOP else None
    return found if isinstance(found, dict) else {}


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _texts(parts: object) -> str:
    """The text parts of a prompt's ``input`` or a message's ``content``, joined."""
    if isinstance(parts, str):
        return parts
    found = [
        part["text"]
        for part in (parts if isinstance(parts, list) else [])
        if isinstance(part, dict) and part.get("type") == "text"
        if isinstance(part.get("text"), str)
    ]
    return "\n".join(found)


def _origin(record: Mapping[str, Any]) -> Mapping[str, Any]:
    holder = record.get("message") if record.get("type") == MESSAGE else record
    origin = holder.get("origin") if isinstance(holder, dict) else None
    return origin if isinstance(origin, dict) else {}


def typed(record: Mapping[str, Any]) -> bool:
    """A ``turn.prompt`` or ``context.append_message`` the human typed (``origin`` the
    user's), not one Kimi wrote itself."""
    return record.get("type") in (PROMPT, MESSAGE) and _origin(record).get("kind") == USER


def human_prompt(record: Mapping[str, Any]) -> str | None:
    """The words of a prompt the human typed (a ``turn.prompt`` whose ``origin`` is the
    user's), else ``None``: Kimi's own context, a Stop hook's block, a summary."""
    if record.get("type") != PROMPT or _origin(record).get("kind") != USER:
        return None
    return _texts(record.get("input"))


def _continuation(record: Mapping[str, Any]) -> bool:
    """A Stop hook's block: Kimi queues it (``loop.notify``) and takes it as a turn of its own
    (``turn.prompt``, origin ``system_trigger`` ``stop_hook``), or its copy in the context."""
    origin = _origin(record)
    return record.get("type") in (PROMPT, MESSAGE) and origin.get("name") == STOP_HOOK


_NOTICES = frozenset({"task", "cron_job", "cron_missed"})
"""The origins of a turn Kimi opens on its own news (``startsNewTurn`` in 2.9.0): a background
task's end, a scheduled job's run or one it missed; an outcome's ``notice``, as Claude Code's
``<task-notification>`` is."""


_SCHEDULES = frozenset({"cron_job", "cron_missed"})
"""Those of them that say the prompt's words are a schedule's."""


def _prompt_line(raw: bytes) -> PromptLine | None:
    """A line as ``transcripts.asked_at`` asks for it: a prompt of the session's own agent."""
    record = parse(raw) if PROMPT.encode() in raw else None
    if record is None or record.get("type") != PROMPT or not _main(record):
        return None
    theirs = _origin(record).get("kind") not in _SCHEDULES
    words = _texts(record.get("input"))
    return PromptLine(record_time(record), "begins", words, by_a_person=theirs)


def _main(record: Mapping[str, Any]) -> bool:
    """Written by the session's own agent (a record with no ``agentId`` is the session's)."""
    agent = record.get("agentId")
    return agent is None or agent == MAIN


def _call_args(found: Mapping[str, Any]) -> object:
    arguments = found.get("args")
    if isinstance(arguments, dict):
        return arguments
    raw = found.get("argsRaw")
    if isinstance(raw, str):
        with suppress(ValueError, RecursionError):
            return json.loads(raw)
    return {}


def summary(name: str, arguments: object) -> str:
    """A call as one line: its name, and the first line of what it runs, reads or asks."""
    detail = ""
    if isinstance(arguments, dict):
        for key in ("command", "path", "pattern", "url", "description", "prompt", "skill"):
            value = arguments.get(key)
            if isinstance(value, str) and value.strip():
                detail = value.strip().splitlines()[0]
                break
        else:
            asked = first_question(arguments)
            detail = asked.strip().splitlines()[0] if asked.strip() else ""
    return f"{name}({detail[:72]})" if detail else name


def _asked(record: Mapping[str, Any], at: datetime | None) -> PendingTool | None:
    """The call an ``interaction.request`` waits to run: an approval's tool, its ``display``
    (``{"kind": "command", "command": …}``) and ``action`` as its input; a question's
    ``AskUserQuestion`` and its ``questions``. ``None`` for one without a call."""
    call_id = _string(record.get("toolCallId"))
    request = record.get("request")
    request = request if isinstance(request, dict) else {}
    call_id = call_id or _string(request.get("toolCallId"))
    if not call_id:
        return None
    if record.get("kind") == "question":
        name, arguments = QUESTION_TOOL, {"questions": request.get("questions")}
    else:
        name = _string(request.get("toolName")) or "tool"
        display = request.get("display")
        shown = display if isinstance(display, dict) else {}
        arguments = {key: value for key, value in shown.items() if key != "kind"}
        if isinstance(request.get("action"), str):
            arguments["action"] = request["action"]
    kept, dropped = kept_input(arguments)
    return PendingTool(
        tool_use_id=call_id,
        name=name,
        summary=summary(name, arguments),
        input=kept,
        at=at,
        input_dropped=dropped,
    )


def _pending(found: Mapping[str, Any], call_id: str, at: datetime | None) -> PendingTool:
    name = _string(found.get("name")) or "tool"
    arguments = _call_args(found)
    kept, dropped = kept_input(arguments)
    return PendingTool(
        tool_use_id=call_id,
        name=name,
        summary=summary(name, arguments),
        input=kept,
        at=at,
        input_dropped=dropped,
    )


# --- where a session's journal is ---------------------------------------------------------------


def session_dir(file: Path) -> Path:
    """The session folder of a journal: ``<session>/agents/<agent>/wire.jsonl``'s."""
    return file.parent.parent.parent


class Failure(NamedTuple):
    """How the newest turn of a session failed (:func:`last_failure`)."""

    kind: str
    """The error's class, as the StopFailure hook's ``error_type`` names it
    (``APIProviderQuotaExhaustedError``), else its ``code`` (``provider.api_error``)."""
    message: str
    at: datetime | None
    status: int | None = None
    """The HTTP status the provider answered, where the error has one."""


def last_failure(file: Path, *, budget: int = 4_194_304) -> Failure | None:
    """How the session's newest ended turn failed, read back from the end of its main
    journal ``file``; ``None`` when that turn did not fail (it completed, was cancelled or
    blocked), when none has ended, or the file cannot be read. What a limit is read off
    when no StopFailure hook said it (#111's limits, coder-kimi-fleet's). Never raises."""
    try:
        size = file.stat().st_size
        for _offset, raw in lines_backwards(file, size, budget=budget):
            record = parse(raw)
            if record is None or record.get("type") != ENDED or not _main(record):
                continue
            if record.get("reason") != "failed":
                return None
            error = record.get("error")
            error = error if isinstance(error, dict) else {}
            details = error.get("details")
            status = details.get("statusCode") if isinstance(details, dict) else None
            return Failure(
                _string(error.get("name")) or _string(error.get("code")) or "unknown",
                _string(error.get("message")),
                record_time(record),
                status if isinstance(status, int) and not isinstance(status, bool) else None,
            )
    except OSError:
        return None
    return None


# --- the reader ---------------------------------------------------------------------------------


class KimiTranscript:
    """Kimi Code CLI's answers to the transcript slot (``types.AgentTranscript``)."""

    speaker = SPEAKER

    def records(
        self, lines: Iterable[tuple[int, bytes]], ahead: Iterable[tuple[int, bytes]] = ()
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        """One whole record a line, each stamped (:func:`parse`): none read ahead."""
        for offset, raw in lines:
            yield offset, parse(raw)

    def tail_facts(self, file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
        return _tail(file, size, budget, written)

    def page_lines(self, record: dict[str, Any], width: int) -> list[str]:
        return _page_lines(record, width)

    def call_asks(self, tool: PendingTool) -> CallAsk:
        if tool.name == QUESTION_TOOL:
            return "question"
        if tool.name == PLAN_TOOL and isinstance(tool.input.get("plan"), str):
            return "plan"
        return "subagent" if tool.name in SUBAGENT_TOOLS else "tool"

    def call_mark(self, tool: PendingTool) -> str | None:
        """What its approval shows of a call: a command, a file's base name, a question."""
        if tool.name == QUESTION_TOOL:
            return first_question(tool.input) or None
        command = tool.input.get("command")
        if isinstance(command, str) and command:
            return command
        path = tool.input.get("path")
        if isinstance(path, str) and path:
            return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None
        return None

    def answer_keys(self, kind: AnswerKind, options: int = 0) -> tuple[AnswerKey, ...]:
        keys = _ANSWERS.get(kind, ())
        if kind != "question":
            return keys
        return (*(AnswerKey(str(n), (str(n),)) for n in range(1, options + 1)), *keys)

    def usage(self, file: Path, state: str | None) -> UsageScan:
        """Its ``usage.record`` lines, the subagents' with them (:mod:`kimi_usage`)."""
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.usage(file, state)

    def ledger(
        self, file: Path, *, since: datetime | None, until: datetime | None
    ) -> SessionLedger:
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.read_ledger(file, since=since, until=until)

    def context_tokens(self, file: Path) -> int | None:
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.context_tokens(file)

    def compacted_since(self, file: Path, since: datetime) -> bool:
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.compacted_since(file, since)

    def reply_since(self, file: Path, since: datetime | None) -> str | None:
        return _reply_since(file, since)

    def held_open(self, args: Sequence[str]) -> HoldsOpen | None:
        """None: Kimi Code appends to its journal a write at a time and holds no file of it
        open (2.9.0's journal writer); who runs a session is its ``-S`` (``KimiAdapter.
        adoptable``)."""
        return None

    def server_note(self, run: Sequence[str]) -> str:
        return ""  # no process of its serves another's conversation

    def conversations(self, home: Path) -> Iterator[tuple[str, Path]]:
        """``sessions/<workspace>/<session id>/agents/main/wire.jsonl``, by its folders' names;
        a subagent's journal is the session's, no conversation of its own."""
        with suppress(OSError):
            for path in (home / SESSIONS).glob(f"*/*/agents/{MAIN}/{WIRE}"):
                session = path.parent.parent.parent.name
                if SESSION_ID.fullmatch(session):
                    yield session, path

    def compressed(self, home: Path) -> Iterator[Path]:
        """None: Kimi Code keeps each session's wire journal plain (2.9.0; archiving a session
        only marks its summary). The ``.zst`` names its bundle handles are other agents' sessions
        it imports."""
        return iter(())

    def opening(self, file: Path) -> tuple[str | None, str | None]:
        """The ``cwd`` its session's ``state.json`` names (else the head's ``profile.bind``
        disclosure), and the first prompt the human typed (:func:`human_prompt`)."""
        cwd = _state_cwd(file)
        first: str | None = None
        for raw in head_records(file):
            record = stamped(raw)
            if cwd is None and record.get("type") == "profile.bind":
                disclosed = record.get("environmentDisclosure")
                found = disclosed.get("cwd") if isinstance(disclosed, dict) else None
                cwd = found if isinstance(found, str) and found else None
            if first is None:
                text = human_prompt(record)
                first = text if text is not None and text.strip() else None
            if cwd is not None and first is not None:
                break
        return cwd, first

    def background_work(self, file: Path, since: datetime | None) -> list[str]:
        """The tasks its turns started that have not ended (``task.started`` without its
        ``task.terminated``, by ``info.taskId``): a background ``Bash`` or ``Agent``."""
        return _open_tasks(file, since)

    def activity_since(self, file: Path, offset: int) -> bool:
        return _turn_begun(file, offset)

    def ended_turn(self, file: Path) -> EndedTurn | None:
        return _ended_turn(file)

    def who_typed(self, file: Path | None, at: datetime, size: int | None) -> Prompted:
        """A person, unless the journal says that its schedule wrote the prompt (``cron_job``,
        ``cron_missed``: read from 2.9.0's code, not measured, so nothing else is held against
        a prompt, nor a journal that cannot be read)."""
        near = timedelta(seconds=20)  # nobody has measured how far its times are apart
        asked = None
        if file is not None:
            asked = asked_at(file, size, at, _prompt_line, before=near, after=near)
        its = asked.prompted if asked is not None else None
        if its is None:
            return Prompted(True)
        return Prompted(its.by_a_person is not False, its.opened_a_turn, words=its.words)

    def turns(self, file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
        from aisquare.core.agent_adapters import kimi_usage

        return kimi_usage.turns(file, state, day_of)

    def related_files(self, file: Path) -> tuple[Path, ...]:
        """Its subagents' journals, ``<session>/agents/agent-<n>/wire.jsonl``, by their
        number; none for a file that is itself a subagent's."""
        if file.parent.name != MAIN:
            return ()
        found: list[tuple[int, Path]] = []
        with suppress(OSError):
            for folder in file.parent.parent.iterdir():
                if _SUBAGENT_DIR.fullmatch(folder.name) and (folder / WIRE).is_file():
                    found.append((int(folder.name.removeprefix("agent-")), folder / WIRE))
        return tuple(path for _, path in sorted(found))

    def parent_session(self, file: Path) -> str | None:
        """None: :meth:`conversations` lists the main journals alone, and a subagent's is
        read with its session's (:meth:`related_files`)."""
        return None

    def facts(self, file: Path, start: int) -> tuple[list[TranscriptFact], int]:
        return _facts(file, start)


TRANSCRIPT = KimiTranscript()
"""``KimiAdapter.transcript_reader``."""


def _state_cwd(file: Path) -> str | None:
    """The ``cwd`` the session's ``state.json`` names (a small file of Kimi's own)."""
    with suppress(OSError, ValueError, RecursionError):
        state = session_dir(file) / STATE
        if state.stat().st_size <= 1_048_576:
            data = json.loads(state.read_bytes())
            found = data.get("cwd") if isinstance(data, dict) else None
            return found if isinstance(found, str) and found else None
    return None


# --- the Transcript tab's pages -----------------------------------------------------------------


def _page_lines(record: Mapping[str, Any], width: int) -> list[str]:
    """One record as terminal lines, or ``[]`` for what is not conversation: the human's
    prompt, the agent's words, each call as one dim line, a question in full when it is
    asked (its ``interaction.request``), an approval asked, a turn stopped or failed and a
    compaction as a dim note. Results, thinking, Kimi's own context
    and its bookkeeping are not shown, nor a subagent's records."""
    if not _main(record):
        return []
    kind = record.get("type")
    if kind == PROMPT:
        text = human_prompt(record)
        return [YOU, *wrap(text, width), ""] if text is not None and text.strip() else []
    if kind == ENDED:
        reason = record.get("reason")
        if reason == "cancelled":
            return [dim_note("interrupted", width), ""]
        if reason == "failed":
            error = record.get("error")
            message = _string(error.get("message")) if isinstance(error, dict) else ""
            return [dim_note(f"failed: {message}" if message else "failed", width), ""]
        return []
    if kind == COMPACTED:
        return [f"{DIM}  ⎿ conversation compacted{OFF}", ""]
    if kind == ASKED:
        request = record.get("request")
        request = request if isinstance(request, dict) else {}
        if record.get("kind") == "question":
            asked = question_lines(request.get("questions"), width)
            return [speaker_line(SPEAKER), *asked, ""] if asked else []
        action = _string(request.get("action")) or _string(request.get("toolName"))
        return [dim_note(f"asks: {action}", width), ""] if action else []
    found = event(record)
    what = found.get("type")
    if what == "content.part":
        part = found.get("part")
        text = part.get("text") if isinstance(part, dict) and part.get("type") == "text" else None
        if not isinstance(text, str) or not text.strip():
            return []
        return [speaker_line(SPEAKER), *wrap(text, width), ""]
    if what == "tool.call":
        name = _string(found.get("name")) or "tool"
        if name == QUESTION_TOOL:
            return []  # its questions are on the page already: its ``interaction.request``
        arguments = _call_args(found)
        return [speaker_line(SPEAKER), dim_note(summary(name, arguments), width), ""]
    return []


# --- the tail: what the needs-you scan classifies on --------------------------------------------


def _key(file: Path, offset: int) -> str:
    """A record's key: where it is in the journal, which only grows. The session's id is
    in its path, not its name: two sessions' records at one offset are two keys."""
    return f"{session_dir(file).name}:{offset}"


def _tail(file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
    """What the end of a Kimi journal says, free to raise ``OSError``.

    Newest record first, and the walk ends at whichever comes first: the human's prompt,
    the start of the newest response (its ``step.begin``, once a record of it has been met:
    a response's results come before its end), ``TAIL_RECORDS`` conversation records, or
    ``budget`` bytes. A turn that ended (its ``turn.ended`` met before anything of it but
    Kimi's own records) waits on nothing; one that failed ends on its error, as the agent's
    last words (Kimi shows it where its answer would be, as Claude Code writes its API
    error as one). Every result met answers its call; a call met
    without one is pending. A line too long to parse is read for a result's id alone. A
    walk that ran out inside the newest response of a turn still running says so
    (``cut_at``)."""
    if size <= 0:
        return TAIL_NOTHING
    answered: set[str] = set()
    resolved: set[str] = set()  # the dialogs answered
    pending: list[PendingTool] = []  # newest first
    newest, newest_at, marker_key = "none", None, None
    last_text: list[str] = []
    text_step: str | None = None
    text_at: datetime | None = None
    ended = False
    in_response = False
    own_only = True
    examined = 0
    cut = False
    under_own, under_own_at, under_own_key = "none", None, None

    def said(kind: str, at: datetime | None, key: str) -> None:
        nonlocal newest, newest_at, marker_key, own_only, under_own, under_own_at, under_own_key
        if newest == "none":
            newest, newest_at, marker_key = kind, at, key
        elif own_only and kind != "own":
            under_own, under_own_at, under_own_key = kind, at, key
        own_only = own_only and kind == "own"

    for offset, raw in lines_backwards(file, size, budget=budget):
        key = _key(file, offset)
        if len(raw) > MAX_LINE:
            head = raw[:_RAW_HEAD]
            if _RAW_RESULT.search(head) and (named := _RAW_CALL_ID.search(head)) is not None:
                answered.add(named.group(1).decode("utf-8", "replace"))
                in_response = True
            continue
        record = parse(raw)
        if record is None or not _main(record):
            continue
        kind = record.get("type")
        at = record_time(record)
        if kind == ENDED:
            if own_only and newest == "none":
                ended = True
                reason = record.get("reason")
                if reason == "cancelled":
                    examined += 1
                    said("interrupted", at, key)
                elif reason == "failed":
                    examined += 1
                    said("assistant_text", at, key)
                    last_text, text_step, text_at = [_failed_words(record)], "", at
            continue
        if kind == COMPACTED:
            examined += 1
            said("own", at, key)
            continue
        if kind == PROMPT:
            if human_prompt(record) is None:
                continue
            said("user_prompt", at, key)
            break  # the human's own prompt: nothing before it waits on anyone
        if kind == ANSWERED:
            resolved.add(_string(record.get("id")))
            continue
        if kind == ASKED:
            examined += 1
            in_response = True
            call = _asked(record, at)
            if (
                call is not None
                and _string(record.get("id")) not in resolved
                and call.tool_use_id not in answered
                and not ended
            ):
                pending.append(call)
                answered.add(call.tool_use_id)  # its call, written once answered, is this
                said("assistant_tool", at, key)
            continue
        found = event(record)
        what = found.get("type")
        if what == "step.begin":
            if in_response:
                break  # the newest response's start: what is older has its results
            continue
        if what not in ("content.part", "tool.call", "tool.result"):
            continue
        examined += 1
        if examined > TAIL_RECORDS:
            cut = True
            break
        in_response = True
        if what == "tool.result":
            call_id = _string(found.get("toolCallId"))
            if call_id:
                answered.add(call_id)
            said("tool_result", at, key)
        elif what == "tool.call":
            call_id = _string(found.get("toolCallId"))
            if call_id and call_id not in answered and not ended:
                pending.append(_pending(found, call_id, at))
            said("assistant_tool", at, key)
        else:
            part = found.get("part")
            said_text = isinstance(part, dict) and part.get("type") == "text"
            text = part.get("text") if said_text and isinstance(part, dict) else None
            if not isinstance(text, str) or not text.strip():
                continue  # thinking: the record before it says what the agent does
            said("assistant_text", at, key)
            step = _string(found.get("stepUuid"))
            if text_step is None:
                text_step, text_at = step, at
            if step == text_step:
                last_text.insert(0, text)
    else:
        cut = size > budget  # the walk stopped on its budget, short of the file's start
    return TranscriptTail(
        pending=() if ended else tuple(reversed(pending)),
        newest=newest,
        newest_at=newest_at,
        last_text="\n".join(last_text) if last_text else None,
        last_text_at=text_at,
        marker_key=marker_key,
        cut_at=written if cut and not ended else None,
        under_own=under_own,
        under_own_at=under_own_at,
        under_own_key=under_own_key,
    )


def _failed_words(record: Mapping[str, Any]) -> str:
    """A failed turn's error as words: ``<class>: <message>``."""
    error = record.get("error")
    error = error if isinstance(error, dict) else {}
    kind = _string(error.get("name")) or _string(error.get("code")) or "error"
    message = _string(error.get("message"))
    return f"{kind}: {message}" if message else kind


# --- the captain's reply -------------------------------------------------------------------------


def _reply_since(file: Path, since: datetime | None) -> str | None:
    """The agent's words since the journal's newest prompt of the human's
    (``AgentTranscript.reply_since``): each ``text`` part after it, oldest first, joined by
    newlines. A call answers it too, with no words, and so does the turn's end. Read
    backwards from the end up to :data:`_REPLY_MAX_BYTES`."""
    try:
        size = file.stat().st_size
    except OSError:
        return None
    words: list[str] = []
    answered = False
    try:
        for _, raw in lines_backwards(file, size, budget=_REPLY_MAX_BYTES):
            record = parse(raw)
            if record is None or not _main(record):
                continue
            kind = record.get("type")
            if kind == PROMPT:
                if human_prompt(record) is None:
                    continue
                asked_at = record_time(record)
                if since is not None and asked_at is not None and asked_at < since:
                    return None  # an older turn's prompt: the reply is not written yet
                return "\n".join(words).strip() if answered else None
            if kind == ENDED:
                answered = True
                continue
            found = event(record)
            if found.get("type") == "tool.call":
                answered = True
            elif found.get("type") == "content.part":
                part = found.get("part")
                if isinstance(part, dict) and part.get("type") == "text":
                    answered = True
                    text = part.get("text")
                    if isinstance(text, str) and text.strip():
                        words.insert(0, text)
    except OSError:
        return None
    return None


# --- before a hand-over: work left running, a turn begun -----------------------------------------


_SUBAGENT_SPAWNED = "subagent.spawned"
_SUBAGENT_ENDS = frozenset({"subagent.completed", "subagent.failed", "subagent.cancelled"})


def _open_tasks(file: Path, since: datetime | None) -> list[str]:
    """The ids of the tasks started (at or after ``since``) and not yet ended, oldest first: a
    background command's (``task.started`` until its ``task.terminated``) and a subagent's run
    in the background (``subagent.spawned`` with ``runInBackground``, by its ``taskId``, until
    it completes, fails or is cancelled), which an ``/exit`` would end too. ``OSError`` when
    the journal cannot be read."""
    running: dict[str, None] = {}
    subagents: dict[str, str] = {}  # a background subagent's id: its task's
    with file.open("rb") as handle:
        for raw in handle:
            if b'"task.' not in raw and b'"subagent.' not in raw:
                continue
            record = parse(raw.rstrip(b"\n"))
            if record is None:
                continue
            kind = record.get("type")
            at = record_time(record)
            fresh = since is None or at is None or at >= since
            if kind == _SUBAGENT_SPAWNED and record.get("runInBackground") is True:
                agent = _string(record.get("subagentId"))
                task = _string(record.get("taskId")) or f"agent:{agent}"
                subagents[agent] = task
                if fresh:
                    running[task] = None
                continue
            if kind in _SUBAGENT_ENDS:
                running.pop(subagents.pop(_string(record.get("subagentId")), ""), None)
                continue
            info = record.get("info")
            task = _string(info.get("taskId")) if isinstance(info, dict) else ""
            if not task:
                continue
            if kind == TASK_STARTED and fresh:
                running[task] = None
            elif kind == TASK_ENDED:
                running.pop(task, None)
    return list(running)


_BEGINS = frozenset({PROMPT, "prompt.started", "prompt.steered", "turn.started"})
"""What opens a turn, or takes a queued message into one."""


def _turn_begun(file: Path, offset: int) -> bool:
    """Whether a turn opened or the agent spoke after byte ``offset``: a prompt (any
    origin's, a Stop hook's block too), a queued message taken, or a step of the agent's.
    A file shorter than ``offset`` was rewritten, and a line too long to read may be either:
    both count. ``OSError`` when it cannot be read."""
    if file.stat().st_size < offset:
        return True
    for _start, raw in lines_forward(file, offset, budget=1 << 62):
        if len(raw) > MAX_LINE:
            return True
        record = parse(raw)
        if record is None:
            continue
        if record.get("type") in _BEGINS or event(record).get("type") == "step.begin":
            return True
    return False


def _ended_turn(file: Path, *, budget: int = 4_194_304) -> EndedTurn | None:
    """The main agent's newest turn off the end of its journal, where its ``turn.ended`` is
    there and nothing opened one since (:data:`_BEGINS`, a step of the agent's)."""
    with suppress(OSError):
        for _offset, raw in lines_backwards(file, file.stat().st_size, budget=budget):
            record = parse(raw)
            if record is None or not _main(record):
                continue
            if record.get("type") in _BEGINS or event(record).get("type") == "step.begin":
                return None
            if record.get("type") == ENDED:
                turn = record.get("turnId")
                if not isinstance(turn, int) or isinstance(turn, bool):
                    return None
                return EndedTurn(str(turn), _string(record.get("reason")))
    return None


# --- who steered: the facts ``aisquare outcomes`` reads ------------------------------------------


def _facts(file: Path, start: int) -> tuple[list[TranscriptFact], int]:
    """The prompts, Stop-hook continuations, interrupts, refusals and edits from byte
    ``start``, and the offset past the last whole line read. A subagent's records (its
    ``agentId`` not ``main``: its own journal's) add their edits and refusals alone. Never
    raises."""
    try:
        size = file.stat().st_size
    except OSError:
        return [], start
    if size < start:
        start = 0  # rewritten: read again from its start
    found: list[TranscriptFact] = []
    reached = start
    try:
        with file.open("rb") as handle:
            handle.seek(start)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # still being written: read next time
                reached += len(raw)
                record = parse(raw.rstrip(b"\r\n"))
                if record is not None:
                    found.extend(_record_facts(record))
    except OSError:
        return [], start
    return found, reached


def _record_facts(record: Mapping[str, Any]) -> list[TranscriptFact]:
    stamp = _string(record.get("timestamp"))
    kind = record.get("type")
    if kind == APPROVAL:
        result = record.get("result")
        decision = result.get("decision") if isinstance(result, dict) else None
        return [TranscriptFact(stamp, FACT_DENIAL)] if decision == "rejected" else []
    found = event(record)
    if found.get("type") == "tool.call" and found.get("name") in EDIT_TOOLS:
        arguments = _call_args(found)
        path = arguments.get("path") if isinstance(arguments, dict) else None
        return [TranscriptFact(stamp, FACT_EDIT, path)] if isinstance(path, str) and path else []
    if not _main(record):
        return []
    if kind == ENDED and record.get("reason") == "cancelled":
        return [TranscriptFact(stamp, FACT_INTERRUPT)]
    if kind != PROMPT:
        return []
    origin = _origin(record)
    if _continuation(record):
        return [TranscriptFact(stamp, FACT_CONTINUATION)]
    if origin.get("kind") in _NOTICES:
        return [TranscriptFact(stamp, FACT_PROMPT, "notice")]
    if origin.get("kind") == "plugin_command" or (
        origin.get("kind") == "skill_activation" and origin.get("trigger") == "user-slash"
    ):
        return [TranscriptFact(stamp, FACT_PROMPT, "command")]
    text = human_prompt(record)
    if text is None or not text.strip():
        return []
    return [TranscriptFact(stamp, FACT_PROMPT, "wake" if prompt_origin.is_wake(text) else "text")]
