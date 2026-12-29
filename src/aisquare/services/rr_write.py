"""Write rr questions, answers, and current results to the local team store."""

from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

from aisquare.core import program as prog
from aisquare.core.orchestrator import team_project
from aisquare.core.store import ContextStore, store_session
from aisquare.models import TeamEvent, TeamSession
from aisquare.services import pending
from aisquare.services import team as team_service


def _rr_word(text: str) -> str:
    return text.replace("{prog}", prog.word())


_AGENT_START_LINES = (
    "rr is where people read what agents do. Ask when you need a person. Use done when it is done.",
    "Ask the person kept by {prog} pending iam, or team, with one short question; another "
    "name gets unknown_person. Only team may add --agent-may.",
    "Keep the question to 80 letters, aiming for 50; add no summary when it fits. "
    'Example: {prog} rr ask "Dev A" "Use the second host?" --ends-with answer.',
    "Say what ends each question: answer, a pull request, an issue, or a task. "
    "Give known choices with repeated --choice; the person answers with one key.",
    "After ask, go on with other work; the answer comes to you by itself. Do not ask again; "
    "if the question changes, add --replaces <older-question-id>.",
    "A person's name in a note calls nobody: use ask, or mark it --fyi.",
    "Use done for your current result: rlx adds a new line that names your earlier one. "
    "An old row never changes.",
    "Say done only when something is true and finished; rlx links the run itself.",
    "Answer under the question with answer. Never answer a question that is for a person; "
    "a team question is for a person too unless it says agents may answer. "
    'Example: {prog} rr answer --in-reply-to q7 --to-version 1 "Use the second host."; '
    "the id and version stand in the question that reached you; needs_the_person means stop.",
    "Use hand for an agent when no person is needed; nobody is asked.",
    "Merge, release, send, pay and delete belong to the person alone: ask the person to do "
    'it ("Please merge draft 12: it is green."). A yes on the board is no permit for you. '
    "Use take-back for other settled questions, and write what was decided and where.",
    "Before you stop, take back or hand over every open question and read each refusal's repair.",
)


def agent_start_lines() -> tuple[str, ...]:
    return tuple(_rr_word(line) for line in _AGENT_START_LINES)


SIDEKICK_START_LINES = (
    "Your four acts are take back what is over, join two, move a line to its right post "
    "and write a missing short line.",
    "Every act says why and has an undo.",
    "Never answer for the person, touch only you, or alter another writer's words, "
    "placement or answerer.",
    "Each morning report how many you took back and joined, and what still waits.",
    "Preserve the question, evidence and correction links so the person can check you.",
    "Do not change the person's consent, identity or studio access.",
)

_REPAIRS = {
    "who": "Name a person or `team`, then call `ask` again.",
    "unknown_person": (
        "Name the person kept by `{prog} pending iam`, or `team`; no other addressee is known."
    ),
    "usage": "Use `--agent-may` with `team` only; a named person always answers.",
    "ends_with": (
        "Say what ends the question: `--ends-with answer`, a pull request, an issue, or a task."
    ),
    "names_a_person": (
        "Use `ask` if the person must act; otherwise send the note again with `--fyi`."
    ),
    "short_line": (
        "Make the first line at most 80 letters, aiming for 50; omit `summary` when it fits."
    ),
    "which_question": (
        "Give a real `in_reply_to` and its current `to_version`; "
        "use the newer question after replacement."
    ),
    "needs_the_person": (
        "A person must answer in a terminal with no agent mark. "
        "A team question needs `--agent-may` before an agent may answer."
    ),
}
_ONLY_YOU = re.compile(r"\b(?:merge|release|send|pay|delete)\b", re.IGNORECASE)


class WriteRefused(ValueError):
    """A write that was not stored, with the repair its caller can act on."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.repair = _rr_word(_REPAIRS[code])
        super().__init__(f"{code}: {self.repair}")


def _short_line(text: str, summary: str | None) -> str:
    first = text.splitlines()[0].strip() if text.strip() else ""
    shown = summary.strip() if summary is not None else first
    if not first or len(first) > 80 or shown != first or len(shown) > 80:
        raise WriteRefused("short_line")
    return first


def _writer(store: ContextStore, session_ref: str | None) -> TeamSession | None:
    return team_service._resolve_session(store, session_ref)


_AGENT = "agent"
"""The ``actor`` of a line that an agent wrote: what tells it apart from the person's own line
when neither has an rlx session."""


def _writer_kind() -> str | None:
    """The kind of writer of EVERY rr write, as its line's ``actor`` keeps it: ``None`` for the
    person (its command reads from a terminal and carries no agent's mark, whatever happens to
    its output: :func:`pending.a_persons_line`), :data:`_AGENT` for anything else. The session,
    when there is one, says which agent. 'Me posting shows up as me, my agent posting shows up
    as the agent'. The act of answering what only a person may answer keeps the strict test."""
    return None if pending.a_persons_line() else _AGENT


def _still_waits(question: TeamEvent) -> bool:
    """Whether ``question`` still waits, by rlx pending's one rule (:func:`pending.find_waiting`):
    an answer, a close by number or a newer question that replaced it ended it."""
    try:
        pending.find_waiting(str(question.seq))
    except pending.NotWaiting:
        return False
    return True


def _same_writer(event: TeamEvent, session_id: str | None, kind: str | None) -> bool:
    """Whether ``event`` is this writer's own line: the same session and the same kind of
    writer, so that an agent with no session never takes the person's line for its own."""
    return event.session_id == session_id and event.actor == kind


def _board_id(session: TeamSession | None, cwd: Path | None) -> str:
    return session.project_id if session is not None else team_project(cwd).id


def _question(store: ContextStore, project_id: str, ref: str) -> TeamEvent:
    question = store.find_event_by_id(ref)
    if question is None or question.project_id != project_id or question.kind != "question":
        raise WriteRefused("which_question")
    return question


def _answers(store: ContextStore, project_id: str, question_id: str) -> list[TeamEvent]:
    return [
        event
        for event in store.filtered_events(project_id, kind="answer", limit=100_000)
        if event.meta is not None and event.meta.get("reply_to") == question_id
    ]


def ask(
    for_: str,
    text: str,
    *,
    ends_with: str | None,
    summary: str | None = None,
    replaces: str | None = None,
    choices: list[str] | None = None,
    agent_may: bool = False,
    session_ref: str | None = None,
    cwd: Path | None = None,
) -> TeamEvent:
    """Store one addressed question and the rules needed to answer it."""
    audience = for_.strip()
    if not audience:
        raise WriteRefused("who")
    if agent_may and audience.lower() != "team":
        raise WriteRefused("usage")
    if ends_with is None or not ends_with.strip():
        raise WriteRefused("ends_with")
    named = pending.names_a_person(audience, pending.get_person())
    if audience.lower() != "team" and (named is None or named == "the owner"):
        raise WriteRefused("unknown_person")
    short = _short_line(text, summary)
    meta: dict[str, object] = {
        "rr": 1,
        "summary": short,
        "version": 1,
        "ends_with": ends_with.strip(),
        "choices": list(choices or ()),
    }
    if agent_may:
        meta["agent_may"] = True
    if replaces is not None:
        meta["replaces"] = replaces
    if _ONLY_YOU.search(short):
        meta.update({"only_you": True, "a_person": True})
    kind = _writer_kind()
    with store_session() as store:
        writer = _writer(store, session_ref)
        project_id = _board_id(writer, cwd)
        session_id = writer.id if writer is not None else None
        questions = store.filtered_events(project_id, kind="question", limit=100_000)
        same = [
            question
            for question in questions
            if question.text == text
            and question.to_role == audience
            and _same_writer(question, session_id, kind)
            and not (question.meta or {}).get("over")
        ]
    for question in same:  # the same question only while it still waits, by pending's rule
        if _still_waits(question):
            return question
    return team_service.add_note(
        text,
        session_ref=session_ref,
        to_role=audience,
        kind="question",
        cwd=cwd,
        actor=kind,
        meta=meta,
    )


def answer(
    text: str,
    *,
    in_reply_to: str,
    to_version: int,
    session_ref: str | None = None,
    cwd: Path | None = None,
) -> TeamEvent:
    """Answer the named question version, preserving late and repeated words safely."""
    if not text.strip():
        raise WriteRefused("which_question")
    kind = _writer_kind()
    with store_session() as store:
        writer = _writer(store, session_ref)
        project_id = _board_id(writer, cwd)
        question = _question(store, project_id, in_reply_to)
        question_meta = question.meta or {}
        agent_may = (
            (question.to_role or "").lower() == "team"
            and question_meta.get("agent_may") is True
            and question_meta.get("only_you") is not True
        )
        if not agent_may and not pending.a_person_runs_this():  # an act: the strict test
            raise WriteRefused("needs_the_person")
        session_id = writer.id if writer is not None else None
        previous = _answers(store, project_id, question.id)
        duplicate = next(  # the same writer's same words: by session and by kind of writer
            (
                event
                for event in previous
                if _same_writer(event, session_id, kind)
                and event.text == text
                and event.meta is not None
                and event.meta.get("to_version") == to_version
            ),
            None,
        )
        if duplicate is not None:
            return duplicate
        version = question_meta.get("version", 1)
        status = "ok" if version == to_version else "question_changed"
        if status == "ok" and question_meta.get("over"):
            status = "stopped"
        elif status == "ok" and pending.newest_replacement(store, question) is not None:
            status = "question_changed"  # a newer question replaced it: that one waits
        elif status == "ok" and any(
            event.meta and event.meta.get("status") == "ok" for event in previous
        ):
            status = "already"
    return team_service.add_note(
        text,
        session_ref=session_ref,
        to_role=question.session_id,
        kind="answer",
        cwd=cwd,
        actor=kind,
        meta={
            "rr": 1,
            "reply_to": question.id,
            "to_version": to_version,
            "status": status,
        },
    )


class AnswerReceipt(NamedTuple):
    """What an answer did, for the person's screen: read by the rules that rlx pending and the
    rail read it with."""

    question: TeamEvent | None
    """The question it is kept under."""
    ends: bool
    """Whether it ends that question (:func:`pending.ends_its_question`)."""
    newer: TeamEvent | None = None
    """What waits in the question's place when a newer one replaced it
    (:func:`pending.newest_replacement`)."""
    newer_waits: bool = False


def answer_receipt(answer_event: TeamEvent) -> AnswerReceipt:
    """What ``answer_event`` did: the question, whether it ends it, and what replaced it."""
    ref = (answer_event.meta or {}).get("reply_to")
    if not isinstance(ref, str):
        return AnswerReceipt(None, False)
    with store_session() as store:
        question = store.find_event_by_id(ref)
        newer = pending.newest_replacement(store, question) if question is not None else None
    if question is None:
        return AnswerReceipt(None, False)
    if newer is None:
        return AnswerReceipt(question, pending.ends_its_question(answer_event, question))
    try:
        pending.find_waiting(str(newer.seq))
    except pending.NotWaiting:
        return AnswerReceipt(question, False, newer, False)
    return AnswerReceipt(question, False, newer, True)


def note(
    text: str,
    *,
    fyi: bool = False,
    session_ref: str | None = None,
    cwd: Path | None = None,
) -> TeamEvent:
    """Write information, returning a named-person note once for its repair."""
    if not fyi and pending.names_a_person(text, pending.get_person(), ("the user",)):
        raise WriteRefused("names_a_person")
    return team_service.add_note(
        text,
        session_ref=session_ref,
        kind="note",
        cwd=cwd,
        actor=_writer_kind(),
        meta={"rr": 1, "fyi": fyi},
    )


def done(text: str, *, session_ref: str | None = None, cwd: Path | None = None) -> TeamEvent:
    """Keep the writer's one current result, with its run attached."""
    short = _short_line(text, None)
    kind = _writer_kind()
    with store_session() as store:
        writer = _writer(store, session_ref)
        project_id = _board_id(writer, cwd)
        session_id = writer.id if writer is not None else None
        current = next(
            (
                event
                for event in reversed(
                    store.filtered_events(
                        project_id, session_id=session_id, kind="result", limit=100_000
                    )
                )
                if event.meta is not None
                and event.meta.get("rr_done") is True
                and _same_writer(event, session_id, kind)
            ),
            None,
        )
    meta: dict[str, object] = {"rr": 1, "rr_done": True, "run_id": session_id or "local"}
    if current is not None:
        meta["replaces"] = current.id
    return team_service.add_note(
        short, session_ref=session_ref, kind="result", cwd=cwd, actor=kind, meta=meta
    )
