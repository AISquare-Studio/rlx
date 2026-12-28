"""Write rr questions, answers, and current results to the local team store."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from aisquare.core import harness
from aisquare.core.orchestrator import team_project
from aisquare.core.store import ContextStore, store_session
from aisquare.models import TeamEvent, TeamSession
from aisquare.services import team as team_service

AGENT_START_LINES = (
    "rr is where people read what agents do. Ask when you need a person. Use done when it is done.",
    "Ask the person named in your start pack, another person by name, or team with one "
    "short question. Only team may add --agent-may; with a person's name it is refused.",
    "Keep the question to 80 letters, aiming for 50; add no summary when it fits. "
    'Example: rlx rr ask "Dev A" "Use the second host?" --ends-with answer.',
    "Say what ends each question: answer, a pull request, an issue, or a task. "
    "Give known choices with repeated --choice; the person answers with one key.",
    "After ask, go on with other work; the answer comes to you by itself. Do not ask again; "
    "if the question changes, add --replaces <older-question-id>.",
    "A person's name in a note calls nobody: use ask, or mark it --fyi.",
    "Use done to replace your own current result; never open a second result for the same work.",
    "Say done only when something is true and finished; rlx links the run itself.",
    "Answer under the question with answer. Never answer a question that is for a person; "
    "a team question is for a person too unless it says agents may answer. "
    'Example: rlx rr answer --in-reply-to q7 --to-version 1 "Use the second host."; '
    "the id and version stand in the question that reached you; person_only means stop.",
    "Use hand for an agent when no person is needed; nobody is asked.",
    "Merge, release, send, pay and delete belong to the person alone; the rail marks such "
    "a question only you. Use take-back for other settled questions, and write what was "
    "decided and where.",
    "Before you stop, take back or hand over every open question and read each refusal's repair.",
)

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
    "person_only": (
        "A person must answer. For a team question, the writer may ask again with "
        "`--agent-may`; a named person always needs a person."
    ),
}
_ONLY_YOU = re.compile(r"\b(?:merge|release|send|pay|delete)\b", re.IGNORECASE)


def _names_a_person(text: str, known_people: Iterable[str] = ()) -> bool:
    """Temporary local form of the shared pending name rule."""

    def mentioned(name: str) -> bool:
        escaped = re.escape(name.strip())
        return (
            bool(escaped)
            and re.search(rf"(?<![\w@./-]){escaped}(?![\w@./-])", text, re.IGNORECASE) is not None
        )

    return any(mentioned(name) for name in (*known_people, "the owner", "the user"))


class WriteRefused(ValueError):
    """A write that was not stored, with the repair its caller can act on."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.repair = _REPAIRS[code]
        super().__init__(f"{code}: {self.repair}")


def _short_line(text: str, summary: str | None) -> str:
    first = text.splitlines()[0].strip() if text.strip() else ""
    shown = summary.strip() if summary is not None else first
    if not first or len(first) > 80 or shown != first or len(shown) > 80:
        raise WriteRefused("short_line")
    return first


def _writer(store: ContextStore, session_ref: str | None) -> TeamSession | None:
    return team_service._resolve_session(store, session_ref)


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
    return team_service.add_note(
        text,
        session_ref=session_ref,
        to_role=audience,
        kind="question",
        cwd=cwd,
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
    with store_session() as store:
        writer = _writer(store, session_ref)
        project_id = _board_id(writer, cwd)
        question = _question(store, project_id, in_reply_to)
        question_meta = question.meta or {}
        if writer is not None and (
            question_meta.get("only_you") is True or question_meta.get("agent_may") is not True
        ):
            raise WriteRefused("person_only")
        session_id = writer.id if writer is not None else None
        previous = _answers(store, project_id, question.id)
        duplicate = next(
            (
                event
                for event in previous
                if event.session_id == session_id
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
        meta={
            "rr": 1,
            "reply_to": question.id,
            "to_version": to_version,
            "status": status,
        },
    )


def note(
    text: str,
    *,
    fyi: bool = False,
    session_ref: str | None = None,
    cwd: Path | None = None,
) -> TeamEvent:
    """Write information, returning a named-person note once for its repair."""
    with store_session() as store:
        writer = _writer(store, session_ref)
        project_id = _board_id(writer, cwd)
        seats = set(harness.ROLE_PROFILES) | {"all", "everyone", "manager", "team"}
        sessions = store.team_sessions(project_id)
        for session in sessions:
            seats.update(
                name.lower()
                for name in (session.role, session.label, harness.base_role(session.role))
                if name
            )
        seats.update(
            label.lower()
            for label in store.fleet_labels_for_sessions(
                [session.id for session in sessions]
            ).values()
        )
        known = {
            event.to_role
            for event in store.filtered_events(project_id, kind="question", limit=100_000)
            if event.to_role is not None and event.to_role.lower() not in seats
        }
    if not fyi and _names_a_person(text, known):
        raise WriteRefused("names_a_person")
    return team_service.add_note(
        text, session_ref=session_ref, kind="note", cwd=cwd, meta={"rr": 1, "fyi": fyi}
    )


def done(text: str, *, session_ref: str | None = None, cwd: Path | None = None) -> TeamEvent:
    """Keep the writer's one current result, with its run attached."""
    short = _short_line(text, None)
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
                and (session_id is not None or event.session_id is None)
            ),
            None,
        )
        if current is not None:
            meta = {**(current.meta or {}), "run_id": session_id or "local"}
            if not store.fold_team_event(
                current.seq, text=short, created_at=datetime.now(tz=UTC), meta=meta
            ):
                raise WriteRefused("which_question")
            stored = store.get_event(current.id)
            if stored is None:
                raise WriteRefused("which_question")
            return stored
    return team_service.add_note(
        short,
        session_ref=session_ref,
        kind="result",
        cwd=cwd,
        meta={"rr": 1, "rr_done": True, "run_id": session_id or "local"},
    )
