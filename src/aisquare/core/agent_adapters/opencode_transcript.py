"""What an opencode session said: the transcript slot's answers for ``opencode``
(``types.AgentTranscript``), read off the journal rlx's plugin writes.

opencode keeps its sessions in a database whose tables change from release to release (26 of the
81 migrations up to 2.7.0 touch the ones a reader needs), so rlx never reads it: its plugin
writes each event down as it comes (``opencode_plugin/journal.js``, which lists the records).

- **Where.** ``<OPENCODE_CONFIG_DIR>/journals/<ses_id>.jsonl``, a file a session, a subagent's
  too, whose first line names its ``parent``. A session without the plugin has none: no page and
  no figures.
- **Lines.** One record a line, only ever added to, of at most 128 KB: a long string is cut, its
  whole length in ``cut``. Each has a ``type`` and a ``timestamp``.
- **A turn** is ``turn`` ``began`` to ``ended``, ``failed`` or ``interrupted``. In it a model
  response is what carries one ``step``: its ``text``, its ``call`` records, each ``result`` as it
  comes, and then the ``step`` record with its tokens. A message told while a turn runs is a
  ``prompt`` inside it.
- **Waiting.** A call without its ``result``. A permission question is an ``ask`` beside its
  call; a question is a call of the tool ``question``. ``open`` and ``closed`` are the process's
  start and end, past which nothing before waits or runs any more.
- **A copy** (a fork, a session moved to another account) begins with an ``open`` that names the
  session it is ``copied`` from, and that one's records, each with ``was``: its past, which it shows
  and never counts.
- **Undone.** ``undo`` ``committed`` drops the messages from ``to`` of the ``staged`` before it
  in opencode; they stay here, as they were said and paid for.

Its tokens and cost are :mod:`opencode_usage`'s.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aisquare.core import prompt_origin
from aisquare.core.agent_adapters import opencode_prices
from aisquare.core.agent_adapters.transcripts import (
    MAX_LINE,
    TAIL_NOTHING,
    TAIL_RECORDS,
    YOU,
    PendingTool,
    Prompted,
    TranscriptTail,
    dim_note,
    first_question,
    head_records,
    kept_input,
    lines_backwards,
    lines_forward,
    one_per_line,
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
    AgentTranscript,
    AnswerKey,
    AnswerKind,
    CallAsk,
    EndedTurn,
    HoldsOpen,
    PriceTable,
    PromptRecord,
    TranscriptFact,
    TurnsScan,
    UsageScan,
)
from aisquare.core.ledger import SessionLedger

SPEAKER = "opencode"
JOURNALS = "journals"
SESSION_ID = re.compile(r"ses_[0-9A-Za-z-]{1,64}")

QUESTION_TOOL = "question"
SHELL_TOOL = "shell"
SCRIPT_TOOL = "execute"
"""Its code mode: a script whose own calls are ``call`` records ``inside`` it."""
PATCH_TOOL = "patch"
EDIT_TOOLS = frozenset({"edit", "write", PATCH_TOOL})

_ANSWERS: Mapping[AnswerKind, tuple[AnswerKey, ...]] = {
    "permission": (AnswerKey("Allow once", ("Enter",)), AnswerKey("No", ("Escape",))),
    "question": (AnswerKey("Cancel", ("Escape",)),),
}
"""Seen on 2.7.0: its permission panel opens on ``Allow once``, which Enter takes, and no digit
picks there; Esc rejects and ends the turn. A question's options are its digits, each answering at
once; Esc dismisses it and ends the turn."""

_PATCHED = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$", re.MULTILINE)
_REPLY_MAX_BYTES = 64_000_000
_BEGINS = frozenset({"queued", "prompt", "text", "call", "step"})


def _string(value: object) -> str:
    return value if isinstance(value, str) else ""


def _object(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def rlx_note(record: Mapping[str, Any]) -> str:
    """Which of rlx's own notes a ``note`` is: ``context`` (the board's news), ``again`` (words
    that kept a finished turn going), else ``""``."""
    return (
        _string(_object(record.get("metadata")).get("rlx")) if record.get("type") == "note" else ""
    )


def human_prompt(record: Mapping[str, Any]) -> str | None:
    """The words of a message the person or ``fleet tell`` sent, else ``None``."""
    return _string(record.get("text")) if record.get("type") == "prompt" else None


def tool_input(record: Mapping[str, Any]) -> dict[str, Any]:
    """A call's input, its questions as the shared readers know them (``multiSelect``)."""
    given = dict(_object(record.get("input")))
    questions = given.get("questions")
    if record.get("name") == QUESTION_TOOL and isinstance(questions, list):
        given["questions"] = [
            {**asked, "multiSelect": asked.get("multiple") is True}
            for asked in questions
            if isinstance(asked, dict)
        ]
    return given


def _tool(record: Mapping[str, Any]) -> str:
    return _string(record.get("name")) or "tool"


def summary(name: str, given: Mapping[str, Any]) -> str:
    """A call as one line: its name, and the first line of what it runs, reads or asks."""
    keys = ("command", "path", "pattern", "url", "query", "description", "prompt", "code")
    said = next((given[key] for key in keys if _string(given.get(key)).strip()), None)
    detail = _string(said) or ", ".join(patched(given)) or first_question(given)
    first = detail.strip().splitlines()[0] if detail.strip() else ""
    return f"{name}({first[:72]})" if first else name


def patched(given: Mapping[str, Any]) -> list[str]:
    """The files a ``patch`` call names."""
    return _PATCHED.findall(_string(given.get("patchText")))


def _pending(record: Mapping[str, Any]) -> PendingTool:
    given = tool_input(record)
    kept, dropped = kept_input(given)
    return PendingTool(
        tool_use_id=_string(record.get("id")),
        name=_tool(record),
        summary=summary(_tool(record), given),
        input=kept,
        at=record_time(record),
        input_dropped=dropped or bool(record.get("cut")),
    )


def failure_words(record: Mapping[str, Any]) -> str:
    """A failed turn's error as words: ``provider.quota: usage limit reached``."""
    error = _object(record.get("error"))
    kind, message = _string(error.get("type")) or "error", _string(error.get("message"))
    return f"{kind}: {message}" if message else kind


# --- the reader ---------------------------------------------------------------------------------


class OpencodeTranscript:
    """opencode's answers to the transcript slot (``types.AgentTranscript``)."""

    speaker = SPEAKER

    def records(
        self, lines: Iterable[tuple[int, bytes]], ahead: Iterable[tuple[int, bytes]] = ()
    ) -> Iterator[tuple[int, dict[str, Any] | None]]:
        return one_per_line(lines)

    def tail_facts(self, file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
        return _tail(file, size, budget, written)

    def page_lines(self, record: dict[str, Any], width: int) -> list[str]:
        return _page_lines(record, width)

    def call_asks(self, tool: PendingTool) -> CallAsk:
        """``subagent`` never: one runs beside its parent, whose call returns at once."""
        return "question" if tool.name == QUESTION_TOOL else "tool"

    def call_mark(self, tool: PendingTool) -> str | None:
        """What its panel shows of a call: a command, a file's name, a question."""
        if tool.name == QUESTION_TOOL:
            return first_question(tool.input) or None
        command = _string(tool.input.get("command"))
        if command:
            return command
        path = _string(tool.input.get("path")) or next(iter(patched(tool.input)), "")
        return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or None

    def answer_keys(self, kind: AnswerKind, options: int = 0) -> tuple[AnswerKey, ...]:
        keys = _ANSWERS.get(kind, ())
        if kind != "question":
            return keys
        return (*(AnswerKey(str(n), (str(n),)) for n in range(1, options + 1)), *keys)

    def usage(self, file: Path, state: str | None) -> UsageScan:
        from aisquare.core.agent_adapters import opencode_usage

        return opencode_usage.usage(file, state)

    def turns(self, file: Path, state: str | None, day_of: Callable[[str], str]) -> TurnsScan:
        from aisquare.core.agent_adapters import opencode_usage

        return opencode_usage.turns(file, state, day_of)

    def ledger(
        self, file: Path, *, since: datetime | None, until: datetime | None
    ) -> SessionLedger:
        from aisquare.core.agent_adapters import opencode_usage

        return opencode_usage.read_ledger(file, since=since, until=until)

    def context_tokens(self, file: Path) -> int | None:
        from aisquare.core.agent_adapters import opencode_usage

        return opencode_usage.context_tokens(file)

    def compacted_since(self, file: Path, since: datetime) -> bool:
        from aisquare.core.agent_adapters import opencode_usage

        return opencode_usage.compacted_since(file, since)

    def reply_since(self, file: Path, since: datetime | None) -> str | None:
        return _reply_since(file, since)

    def held_open(self, args: Sequence[str]) -> HoldsOpen | None:
        return None  # a line at a time; its ``--session`` says who runs one

    def server_note(self, run: Sequence[str]) -> str:
        return ""  # every window has a server of its own

    def conversations(self, home: Path) -> Iterator[tuple[str, Path]]:
        """Each journal, a subagent's too (:meth:`parent_session` tells)."""
        with suppress(OSError):
            for path in sorted((home / JOURNALS).glob("*.jsonl")):
                if SESSION_ID.fullmatch(path.stem):
                    yield path.stem, path

    def compressed(self, home: Path) -> Iterator[Path]:
        return iter(())

    def opening(self, file: Path) -> tuple[str | None, str | None]:
        return _opening(head_records(file))

    def background_work(self, file: Path, since: datetime | None) -> list[str]:
        return _running_jobs(file, since)

    def activity_since(self, file: Path, offset: int) -> bool:
        return _turn_begun(file, offset)

    def ended_turn(self, file: Path) -> EndedTurn | None:
        return None  # its plugin numbers its own turns and says how each ended

    def who_typed(self, file: Path | None, at: datetime, size: int | None) -> Prompted:
        """As the message's own records say, which one id holds together: ``queued`` right after
        its hook, then ``prompt`` as the model gets it, or ``unqueued``."""
        try:
            return _whose(file, at, size) if file is not None else Prompted(None)
        except (OSError, ValueError):
            return Prompted(None)

    def related_files(self, file: Path) -> tuple[Path, ...]:
        return ()  # a subagent's journal is listed, and names its parent

    def parent_session(self, file: Path) -> str | None:
        first = next(_first_lines(file, 1), {})
        return _string(first.get("parent")) or None

    def facts(self, file: Path, start: int) -> tuple[list[TranscriptFact], int]:
        return _facts(file, start)


TRANSCRIPT: AgentTranscript | None = OpencodeTranscript()
PRICES: PriceTable | None = opencode_prices.PRICES


def _opening(records: Iterable[Mapping[str, Any]]) -> tuple[str | None, str | None]:
    cwd = first = None
    for record in records:
        if cwd is None and record.get("type") == "open":
            cwd = _string(record.get("cwd")) or None
        text = human_prompt(record)
        if text is not None and text.strip():
            first = text
            break
    return cwd, first


def _its_own(file: Path) -> Iterator[Mapping[str, Any]]:
    """A journal's records without the past of the session it is a copy of."""
    for _offset, raw in lines_forward(file, 0, budget=1 << 62):
        record = parse_line(raw) or {}
        if "was" not in record:
            yield record


def _first_lines(file: Path, most: int) -> Iterator[dict[str, Any]]:
    """The file's first ``most`` records, no more of it read than they take."""
    with suppress(OSError):
        for index, (_offset, raw) in enumerate(lines_forward(file, 0, budget=MAX_LINE)):
            if index >= most:
                return
            yield parse_line(raw) or {}


def first_prompts(home: Path, cwd: Path, since: datetime) -> PromptRecord | None:
    """``AgentAdapter.first_prompts_since``: the first message of each session begun in ``cwd``
    since ``since``. Not ``own``: a journal names its opencode's process, not its window's."""
    found: list[tuple[datetime, str]] = []
    folder = os.path.realpath(cwd)
    for _session, file in OpencodeTranscript().conversations(home):
        first = next(_first_lines(file, 1), {})
        began = record_time(first)
        if began is None or began < since or first.get("parent"):
            continue
        ran, prompt = (
            _opening(_its_own(file)) if "copied" in first else _opening(head_records(file))
        )
        if ran is not None and os.path.realpath(ran) == folder and prompt is not None:
            found.append((began, prompt))
    return PromptRecord(tuple(text for _, text in sorted(found)), own=False)


# --- the Transcript tab's pages -----------------------------------------------------------------


def _page_lines(record: Mapping[str, Any], width: int) -> list[str]:
    """One record as terminal lines, or ``[]`` for what is not conversation: results, a permission
    asked (its call stands there), the board's news and the bookkeeping."""
    kind, state = record.get("type"), record.get("state")
    text = _string(record.get("text"))
    if kind == "prompt":
        files = [name for name in record.get("files") or [] if isinstance(name, str)]
        said = "\n".join(filter(str.strip, [text, *(f"[{name}]" for name in files)]))
        return [YOU, *wrap(said, width), ""] if said else []
    if kind == "text":
        return [speaker_line(SPEAKER), *wrap(text, width), ""] if text.strip() else []
    if kind == "call":
        given = tool_input(record)
        if record.get("name") == QUESTION_TOOL:
            asked = question_lines(given.get("questions"), width)
            return [speaker_line(SPEAKER), *asked, ""] if asked else []
        return [speaker_line(SPEAKER), dim_note(summary(_tool(record), given), width), ""]
    note = ""
    if kind == "turn" and state == "interrupted":
        note = "declined" if record.get("after") == "declined" else "interrupted"
    elif kind == "turn" and state == "failed":
        note = f"failed: {failure_words(record)}"
    elif kind == "compaction" and state == "ended":
        note = "conversation compacted"
    elif kind == "undo" and state == "committed":
        note = "the messages before this were undone"
    elif kind == "shell" and state == "began":
        note = f"you ran: {_string(record.get('command'))}"
    elif kind == "note" and (source := _string(_object(record.get("metadata")).get("source"))):
        what = _string(record.get("description"))
        note = f"{source} finished{f': {what}' if what else ''}"
    return [dim_note(" ".join(note.split()), width), ""] if note else []


# --- the tail: what the needs-you scan classifies on --------------------------------------------


def _tail(file: Path, size: int, budget: int, written: datetime) -> TranscriptTail:
    """What the end of a journal says, free to raise ``OSError``.

    Newest record first, up to the person's message, the response before the newest, or the end of
    an earlier turn: nothing before those waits on anyone. A turn that ended, and a process that
    did, wait on nothing. A turn that failed ends on its error, as the agent's last words."""
    if size <= 0:
        return TAIL_NOTHING
    answered: set[str] = set()
    pending: list[tuple[PendingTool, bool]] = []  # newest first, and whether a script made it
    newest: tuple[str, datetime | None, str | None] = ("none", None, None)
    under = newest  # below records that are opencode's own
    words: list[str] = []
    words_at: datetime | None = None
    step: str | None = None  # the newest response's
    over = cut = False
    examined = 0

    def said(kind: str, at: datetime | None, offset: int) -> None:
        nonlocal newest, under
        here = (kind, at, f"{file.stem}:{offset}")
        if newest[0] == "none":
            newest = here
        elif newest[0] == "own" and under[0] == "none" and kind != "own":
            under = here

    for offset, raw in lines_backwards(file, size, budget=budget):
        record = parse_line(raw)
        if record is None:
            continue
        at = record_time(record)
        kind, state = record.get("type"), record.get("state")
        met = newest[0] not in ("none", "own") or under[0] != "none"
        if kind in ("open", "closed"):
            over = True
        elif kind == "turn" and state != "began":
            if met:
                break
            over = True
            if state == "interrupted":
                said("interrupted", at, offset)
            elif state == "failed":
                said("assistant_text", at, offset)
                words, words_at, step = [failure_words(record)], at, ""
        elif kind == "prompt":
            said("user_prompt", at, offset)
            break
        elif (kind == "compaction" and state == "ended") or kind in ("shell", "undo"):
            said("own", at, offset)
        elif kind == "result":
            answered.add(_string(record.get("id")))
            said("tool_result", at, offset)
        elif kind in ("call", "text"):
            if step and record.get("step") != step:
                break
            examined += 1
            if examined > TAIL_RECORDS:
                cut = True
                break
            step = _string(record.get("step")) if step is None else step
            if kind == "call":
                if record.get("id") not in answered and not over:
                    pending.append((_pending(record), bool(record.get("inside"))))
                said("assistant_tool", at, offset)
            elif step:
                said("assistant_text", at, offset)
                words.insert(0, _string(record.get("text")))
                words_at = words_at or at
    else:
        cut = size > budget
    # A script's call waits, not its script; and none once the script is over: one that was
    # refused before it ran has no result of its own.
    running = cut or any(call.name == SCRIPT_TOOL for call, _ in pending)
    scripted = running and any(inside for _, inside in pending)
    waits = [
        call
        for call, inside in pending
        if (running if inside else not (scripted and call.name == SCRIPT_TOOL))
    ]
    return TranscriptTail(
        pending=tuple(reversed(waits)),
        newest=newest[0],
        newest_at=newest[1],
        last_text="\n".join(words) if words else None,
        last_text_at=words_at,
        marker_key=newest[2],
        cut_at=written if cut and not over else None,
        under_own=under[0],
        under_own_at=under[1],
        under_own_key=under[2],
    )


# --- the captain's reply ------------------------------------------------------------------------


def _reply_since(file: Path, since: datetime | None) -> str | None:
    words: list[str] = []
    answered = False
    with suppress(OSError):
        for _, raw in lines_backwards(file, file.stat().st_size, budget=_REPLY_MAX_BYTES):
            record = parse_line(raw) or {}
            kind = record.get("type")
            if kind == "prompt":
                asked_at = record_time(record)
                if since is not None and asked_at is not None and asked_at < since:
                    return None  # an older turn's: the reply is not written yet
                return "\n".join(words).strip() if answered else None
            if kind == "text":
                words.insert(0, _string(record.get("text")))
            ended = kind == "turn" and record.get("state") != "began"
            answered = answered or ended or kind in ("text", "call")
    return None


# --- before a hand-over: work left running, a turn begun ----------------------------------------


def _running_jobs(file: Path, since: datetime | None) -> list[str]:
    """The background commands and subagents started (at or after ``since``) and not seen to end.
    They are the process's own: a later ``open`` has none of them."""
    running: dict[str, None] = {}
    with file.open("rb") as handle:
        for raw in handle:
            if b'"job"' not in raw and b'"open"' not in raw:
                continue
            record = parse_line(raw.rstrip(b"\n")) or {}
            if record.get("type") == "open":
                running.clear()
            if record.get("type") != "job":
                continue
            job, at = _string(record.get("id")), record_time(record)
            if record.get("state") in ("completed", "error", "cancelled"):
                running.pop(job, None)
            elif since is None or at is None or at >= since:
                running[job] = None
    return list(running)


def _turn_begun(file: Path, offset: int) -> bool:
    if file.stat().st_size < offset:
        return True
    for _start, raw in lines_forward(file, offset, budget=1 << 62):
        if len(raw) > MAX_LINE:
            return True
        record = parse_line(raw) or {}
        began = record.get("type") == "turn" and record.get("state") == "began"
        if began or record.get("type") in _BEGINS:
            return True
    return False


# --- who steered: the facts ``aisquare outcomes`` reads -----------------------------------------


_WRITTEN_WITHIN = timedelta(seconds=30)
"""How long after its hook looked at the clock a message is written down: opencode takes it once
the hook has passed, which has 20 s."""
_BESIDE = timedelta(seconds=1)
"""How near a second message must be for the time not to say which of the two it is."""
_READS_BACK = 33_554_432
_READS_ON = 67_108_864
"""Most bytes read back for one whose place is not known, and on for one that waits."""


def _by_a_person(message: Mapping[str, Any]) -> bool:
    """Whether a person wrote it: what they type has no ``metadata``, nor has a command of
    theirs. rlx hands over a launch's own ``first``; any other word is no person's, one that
    nobody has looked at too. (What opencode's schedule or a goal sends is a ``note``.)"""
    given = message.get("metadata")
    return not given or _object(given).get("rlx") == "first"


def _since(file: Path, at: datetime, size: int | None) -> Iterator[tuple[datetime, dict[str, Any]]]:
    """The session's own records from ``at`` on, each with its time: from byte ``size``, or
    looked for from the end back where that is not known."""
    facts = file.stat()
    if not stat.S_ISREG(facts.st_mode):
        return
    start = facts.st_size if size is None or size > facts.st_size else size
    if start != size:
        for offset, raw in lines_backwards(file, start, budget=_READS_BACK):
            when = record_time(parse_line(raw) or {})
            if when is not None and when < at:
                break
            start = offset
    for _offset, raw in lines_forward(file, start, budget=_READS_ON):
        record = parse_line(raw)
        when = record_time(record or {})
        if record is not None and when is not None and when >= at and "was" not in record:
            yield when, record


def _sent(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The message a ``queued`` record holds; ``None`` for a note, and any other record."""
    item = _object(record.get("item"))
    return item if record.get("type") == "queued" and item.get("kind") == "prompt" else None


def _whose(file: Path, at: datetime, size: int | None) -> Prompted:
    """``AgentTranscript.who_typed``, of the first message taken after ``at``."""
    records = _since(file, at, size)
    for taken, record in records:
        if taken > at + _WRITTEN_WITHIN:
            return Prompted(None)
        message = _sent(record)
        if message is not None:
            break
    else:
        return Prompted(None)
    ident, theirs = record.get("id"), _by_a_person(message)
    words = _string(message.get("text")) if "cut" not in message else None
    found: Prompted | None = None
    opens = False  # a turn began, and nothing was given to it yet
    for when, record in records:
        near = when < taken + _BESIDE
        if found is not None and not near:
            break
        kind, other = record.get("type"), _sent(record)
        if other is not None and near and _by_a_person(other) != theirs:
            return Prompted(None)
        if kind == "unqueued" and record.get("id") == ident:
            found = Prompted(theirs, False, words=words)
        elif kind == "prompt" and record.get("id") == ident:
            found = Prompted(theirs, opens, when, words=words)
        if kind == "turn":
            opens = record.get("state") == "began"
        elif kind == "prompt" or (kind == "note" and rlx_note(record) != "context"):
            opens = False
    return found or Prompted(theirs, waits=True, words=words)


def _facts(file: Path, start: int) -> tuple[list[TranscriptFact], int]:
    found: list[TranscriptFact] = []
    try:
        reached = start if file.stat().st_size >= start else 0
        first = next(_first_lines(file, 1), {})
        with file.open("rb") as handle:
            handle.seek(reached)
            for raw in handle:
                if not raw.endswith(b"\n"):
                    break  # still being written: read next time
                reached += len(raw)
                record = parse_line(raw.rstrip(b"\r\n"))
                if record is not None and "was" not in record:  # a copy's past is no new fact
                    found.extend(_record_facts(record, first))
    except OSError:
        return [], start
    return found, reached


def _record_facts(record: Mapping[str, Any], first: Mapping[str, Any]) -> list[TranscriptFact]:
    """What one record says of who steered; of a subagent's journal (``first`` names its parent)
    its edits and refusals alone."""
    stamp, kind = _string(record.get("timestamp")), record.get("type")
    if kind == "call" and record.get("name") in EDIT_TOOLS:
        given = tool_input(record)
        named = [_string(given.get("path"))] if given.get("path") else patched(given)
        cwd = _string(first.get("cwd"))
        return [TranscriptFact(stamp, FACT_EDIT, os.path.join(cwd, path)) for path in named]
    if kind == "answer" and record.get("reply") == "reject":
        return [TranscriptFact(stamp, FACT_DENIAL)]
    if first.get("parent"):
        return []
    if kind == "turn" and record.get("state") == "interrupted":
        by_hand = record.get("reason") == "user" and record.get("after") != "declined"
        return [TranscriptFact(stamp, FACT_INTERRUPT)] if by_hand else []
    if kind == "note":
        if rlx_note(record) == "again":
            return [TranscriptFact(stamp, FACT_CONTINUATION)]
        return [TranscriptFact(stamp, FACT_PROMPT, "notice")] if record.get("opens") else []
    text = human_prompt(record)
    if text is None or not (text.strip() or record.get("files")):
        return []
    return [TranscriptFact(stamp, FACT_PROMPT, "wake" if prompt_origin.is_wake(text) else "text")]
