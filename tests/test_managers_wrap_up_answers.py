"""What answers a question a manager that wraps up waits for (MM1; MM0, 10), and what does not:
only what a person wrote is their answer, and only an answer is another manager's. An open
question outlives the conversation that asked it. Its agents' questions count as its own."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks, power_saver
from aisquare.services import team as team_service
from aisquare.services.captain import actions
from aisquare.services.remote_server import live_writes
from tests.test_managers_add import _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _after_a_crash,
    _at_rest,
    _paused_and_resumed,
    _read_up,
    _restarted,
    _restarted_fresh,
    _resumable,
    _resumed,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as
from tests.test_managers_whose_words import (
    _doctor,
    _first_line,
    _in_its_window,
    _news,
    _persona,
    _quit_and_back,
    _submits,
    _typed_into,
    captain,
)
from tests.test_managers_wrap_up import _look, _told, tree, workers
from tests.test_managers_wrap_up_waits import _ends, _line, _now, _stays

__all__ = [
    "_starts_at_once",
    "captain",
    "claude_box",
    "claude_on_path",
    "pair",
    "project",
    "repo",
    "tmux",
    "tree",
    "workers",
]

pytestmark = pytest.mark.usefixtures("claude_box", "tree")

ASKS = "Shall I drop chapter 4?"
YOURS = "wrapping up, waits for your answer"
ITS = "wrapping up, waits for an answer to coder-2's question"


def _turn(pair: Pair, label: str, text: str, last: str | None) -> None:
    """``label`` takes ``text`` as its prompt, reads its board, and ends its turn on ``last``."""
    row = pair.now()[label]
    _submits(row, text)
    _read_up(row)
    with _in_its_window(row):
        hooks.turn_stopped(pair.project.root, session_id=row.session_id, last_message=last)
    pair.tmux.typed.clear()


def _ends_its_turn(pair: Pair, last: str) -> None:
    """docs, in a turn, reads its board and ends the turn on ``last``."""
    _read_up(pair.now()["docs"])
    hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, last_message=last)
    pair.tmux.typed.clear()


def _asked(pair: Pair) -> None:
    """docs wraps up, and its turn ended on a question to its person."""
    _told(pair)
    _ends(pair, pair.docs, ASKS)
    assert _line(pair) == YOURS


# --- rlx's own lines answer nothing ------------------------------------------------------------


def _all_restarted(pair: Pair, label: str, tmp_path: Path) -> None:
    for row in pair.now().values():
        _resumable(row, tmp_path)
    fleet_service.bulk("restart")


def _project_paused_and_resumed(pair: Pair, label: str, tmp_path: Path) -> None:
    _resumable(pair.now()[label], tmp_path)
    fleet_service.bulk("pause", projects=[pair.project])
    fleet_service.bulk("resume", projects=[pair.project])


@pytest.mark.parametrize(
    "again",
    [
        _restarted,
        _restarted_fresh,
        _resumed,
        _after_a_crash,
        _all_restarted,
        _paused_and_resumed,
        _project_paused_and_resumed,
        _quit_and_back,
    ],
)
def test_starting_it_again_answers_no_question(
    again: Callable[[Pair, str, Path], None], pair: Pair, tmp_path: Path
) -> None:
    """The person who ran it wrote nothing. Also with a conversation of its own that never
    asked: the question is the manager's, and stays open."""
    _asked(pair)
    again(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _turn(pair, "docs", _first_line(docs), "I am back.")
    for label in ("coder-2", "manager", "coder-1"):
        row = _at_rest(pair.now()[label], pair.tmux)
        if row.first_prompt == "pending":
            _turn(pair, label, _first_line(row), "Nothing is left.")
    fleet_service.tend_managers()
    _look(docs)
    assert pair.now()["docs"].ended_at is None and _line(pair) == YOURS
    _turn(pair, "docs", "Drop it.", "Dropped.")
    assert _look(docs) == "wrapped up"


def _power_saver(pair: Pair) -> None:
    power_saver._note_to_manager(pair.docs, "The power saver paused coder-2.")


def _sandbox(pair: Pair) -> None:
    with _in_its_window(pair.writer):
        assert team_service.note_refusal(pair.project.id, "refused: task drop", key="k")


def _by_an_agent_that_does_not_say_so(pair: Pair) -> None:
    code, said = _as(pair, "coder-2", "note", "Drop it.", "--to", "docs")
    assert code == 0, said


def _under_a_sessions_name(pair: Pair) -> None:
    code, said = _as(
        pair, "a person", "note", "Drop it.", "--to", "docs", "--as", pair.writer.session_id or ""
    )
    assert code == 0, said


def _from_the_phone_as_a_session(pair: Pair) -> None:
    _the_phones(pair, **{"as": pair.writer.session_id or ""})


@pytest.mark.parametrize(
    "note",
    [
        _power_saver,
        _sandbox,
        _by_an_agent_that_does_not_say_so,
        _under_a_sessions_name,
        _from_the_phone_as_a_session,
    ],
)
def test_a_note_no_person_wrote_answers_no_question(
    note: Callable[[Pair], None], pair: Pair
) -> None:
    _asked(pair)
    note(pair)
    _ends(pair, pair.docs, "Noted.")
    assert _stays(pair) and _line(pair) == YOURS


@pytest.mark.parametrize("written", [_doctor, _persona, _news])
def test_a_prompt_no_person_wrote_answers_no_question(
    written: Callable[[Pair], str], pair: Pair
) -> None:
    _asked(pair)
    _turn(pair, "docs", written(pair), "Noted.")
    assert _stays(pair) and _line(pair) == YOURS


# --- a person's words do, by each of their doors -----------------------------------------------


def _shell_note(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "Drop it.", "--to", "docs")
    assert code == 0, said


def _is_busy(pair: Pair) -> None:
    """docs is in a turn: what it is told is a note on its board."""
    _read_up(pair.docs, state="working")
    pair.tmux.output_at[pair.docs.pane_id] = _now()


def _tell_to_a_busy_one(pair: Pair) -> None:
    _is_busy(pair)
    code, said = _as(pair, "a person", "fleet", "tell", "docs", "Drop it.")
    assert code == 0 and "typed" not in said, said
    pair.tmux.output_at[pair.docs.pane_id] = _now() - timedelta(minutes=5)


def _the_phones(pair: Pair, **more: str) -> None:
    write = live_writes().handlers["note"]
    write({"project": pair.project.id, "text": "Drop it.", "to": "docs", **more})


@pytest.mark.parametrize("answers", [_shell_note, _tell_to_a_busy_one, _the_phones])
def test_a_persons_note_answers_it(answers: Callable[[Pair], None], pair: Pair) -> None:
    _asked(pair)
    answers(pair)
    _ends(pair, pair.docs, "Dropped.")
    assert _look(pair.docs) == "wrapped up"


@pytest.mark.needs_captain
@pytest.mark.parametrize("theirs", [True, False], ids=["the owner's", "its own"])
@pytest.mark.parametrize("busy", [False, True], ids=["typed", "filed"])
def test_the_owners_answer_through_the_captain_is_theirs(
    busy: bool, theirs: bool, captain: FleetAgent, pair: Pair
) -> None:
    """Under the condition of the captain's spawn: the owner has just written, in that turn."""
    _asked(pair)
    if theirs:
        _submits(captain, "tell docs to drop it")
    if busy:
        _is_busy(pair)
    with _in_its_window(captain):
        json.loads(actions.tell(pair.project.id, "docs", "Drop it."))
    if not busy:
        _submits(pair.docs, _typed_into(pair, pair.docs))
    pair.tmux.output_at[pair.docs.pane_id] = _now() - timedelta(minutes=5)
    _ends_its_turn(pair, "Dropped.")
    assert (_look(pair.docs) == "wrapped up") is theirs, _line(pair)


# --- it outlives the conversation that asked it --------------------------------------------------


def test_the_next_conversation_is_told_what_is_not_answered(pair: Pair, tmp_path: Path) -> None:
    _asked(pair)
    _restarted_fresh(pair, "docs", tmp_path)
    docs = pair.now()["docs"]
    with _in_its_window(docs):
        pack = team_service.hook_session_start(docs.session_id or "", docs.cwd, "startup")
    assert "not answered yet" in pack and ASKS in pack, pack


def test_a_conversation_that_ended_no_turn_yet_is_not_over(pair: Pair, tmp_path: Path) -> None:
    """The one before it was done and waited for coder-2 alone. The new one has read nothing."""
    _told(pair)
    _submits(pair.writer, "Fix the index.")
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for coder-2's turn to end"
    _restarted_fresh(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    with _in_its_window(docs):
        team_service.hook_session_start(docs.session_id or "", docs.cwd, "startup")
    _turn(pair, "coder-2", "Is it fixed?", "Fixed.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for its turn to end"
    _turn(pair, "docs", _first_line(docs), "Done.")
    assert _look(pair.now()["docs"]) == "wrapped up"


def test_a_manager_told_anew_starts_with_no_question(pair: Pair) -> None:
    _asked(pair)
    fleet_service.carry_on(pair.project, "docs")
    fleet_service.wrap_up(pair.project, "docs")
    _ends(pair, pair.docs, "All of it is done.")
    assert _look(pair.docs) == "wrapped up"


# --- an agent's question -----------------------------------------------------------------------


def _agent_asks(pair: Pair, last: str | None = "Shall I also fix the index?") -> None:
    _turn(pair, "coder-2", "Go on.", last)


def _its_manager_tells_it(pair: Pair) -> str:
    code, said = _as(pair, "docs", "fleet", "tell", "coder-2", "Yes, do.")
    assert code == 0, said
    [text] = [t for pane, how, t in pair.tmux.typed if pane == pair.writer.pane_id and how != "key"]
    return text


def _a_person_types(pair: Pair) -> str:
    return "Yes, do."


def _its_manager_writes_it(pair: Pair) -> str:
    """A note is read in a turn of its own, whatever starts that."""
    code, said = _as(pair, "docs", "note", "Yes, do.", "--to", "coder-2")
    assert code == 0, said
    return "<task-notification>\nthe build is done\n</task-notification>"


@pytest.mark.parametrize("answer", [_its_manager_tells_it, _a_person_types, _its_manager_writes_it])
def test_an_agent_that_asked_something_is_waited_for(
    answer: Callable[[Pair], str], pair: Pair
) -> None:
    """It has no task and its turn is over, but it is not done: it waits for its answer."""
    _told(pair)
    _agent_asks(pair)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == ITS
    _turn(pair, "coder-2", "<task-notification>\nit is done\n</task-notification>", "Noted.")
    assert _stays(pair) and _line(pair) == ITS, "what is no answer leaves it open"
    _turn(pair, "coder-2", answer(pair), "Fixed.")
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


def test_a_persona_is_no_answer_to_an_agent(pair: Pair) -> None:
    """A person gave it one: rlx wrote what it is told."""
    _told(pair)
    _agent_asks(pair)
    fleet_service.attach_persona(pair.project, "coder-2", "skeptic")
    _turn(pair, "coder-2", _typed_into(pair, pair.writer), "Noted.")
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == ITS


def test_a_teammates_note_is_no_answer_to_an_agent(pair: Pair) -> None:
    """Another manager's agent cannot write to it at all."""
    code, said = _as(pair, "docs", "fleet", "spawn", "coder", "--label", "coder-3", "--no-worktree")
    assert code == 0, said
    _at_rest(pair.now()["coder-3"], pair.tmux)
    _told(pair)
    _agent_asks(pair)
    code, said = _as(pair, "coder-3", "note", "The index is mine.", "--to", "coder-2")
    assert code == 0, said
    _turn(pair, "coder-2", "<task-notification>\nthe build is done\n</task-notification>", "Noted.")
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == ITS


@pytest.mark.parametrize("again", [_restarted, _resumed, _paused_and_resumed])
def test_an_agent_started_again_in_its_talk_still_waits(
    again: Callable[[Pair, str, Path], None], pair: Pair, tmp_path: Path
) -> None:
    _told(pair)
    _resumable(pair.writer, tmp_path)
    _agent_asks(pair)
    again(pair, "coder-2", tmp_path)
    writer = _at_rest(pair.now()["coder-2"], pair.tmux)
    assert writer.session_id == pair.writer.session_id
    _turn(pair, "coder-2", _first_line(writer), "I am back.")
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == ITS


def _writes(path: Path, *, said: str | None) -> None:
    """A Claude Code transcript that ends on ``said``, or on an Esc."""
    content = [{"type": "text", "text": said or "[Request interrupted by user]"}]
    role = "assistant" if said else "user"
    message: dict[str, Any] = {"role": role, "content": content}
    if said:
        message |= {"id": "m1", "stop_reason": "end_turn"}
    record = {
        "type": role,
        "uuid": "u1",
        "timestamp": "2026-12-24T10:00:00.000Z",
        "message": message,
    }
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")


def _keeps_its_talk_in(row: FleetAgent, path: Path) -> None:
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET transcript_path = ? WHERE id = ?",
            (str(path), row.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("said", "holds"), [("Shall I also fix the index?", True), ("All of it is done.", False)]
)
def test_what_an_agent_asked_before_is_read_when_its_manager_is_told(
    said: str, holds: bool, pair: Pair, tmp_path: Path
) -> None:
    _writes(tmp_path / "coder-2.jsonl", said=said)
    _keeps_its_talk_in(pair.writer, tmp_path / "coder-2.jsonl")
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) is holds
    assert not holds or _line(pair) == ITS


def test_an_agent_whose_last_message_is_not_known_yet_is_waited_for(
    pair: Pair, tmp_path: Path
) -> None:
    """Its hook names no message, and its transcript is written after it."""
    path = tmp_path / "coder-2.jsonl"
    path.write_text("", encoding="utf-8")
    _told(pair)
    _keeps_its_talk_in(pair.writer, path)
    _agent_asks(pair, None)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and "coder-2's last message" in _line(pair)
    _writes(path, said="Shall I also fix the index?")
    path.write_text(
        path.read_text().replace("2026-12-24T10:00:00.000Z", "2099-01-01T10:00:00.000Z")
    )
    fleet_service.tend_managers()
    assert _line(pair) == ITS


def test_an_agent_started_fresh_waits_for_no_answer_of_another_talk(
    pair: Pair, tmp_path: Path
) -> None:
    """Whoever started it so dropped that talk: it asks again, if it has to."""
    _told(pair)
    _agent_asks(pair)
    _restarted_fresh(pair, "coder-2", tmp_path)
    writer = _at_rest(pair.now()["coder-2"], pair.tmux)
    _turn(pair, "coder-2", _first_line(writer), "All done.")
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


def test_an_agent_of_a_manager_that_does_not_wrap_up_is_not_noted(pair: Pair) -> None:
    with store_session() as store:
        before = store.list_meta("wrap-up")
        _agent_asks(pair)
        assert store.list_meta("wrap-up") == before


# --- an answer of another manager's --------------------------------------------------------------


def _writes_to(pair: Pair, row: FleetAgent, to: str, text: str, kind: str = "note") -> None:
    team_service.add_note(text, kind=kind, to_role=to, session_ref=row.session_id)
    pair.tmux.typed.clear()


def test_a_question_back_is_no_answer(pair: Pair) -> None:
    _told(pair)
    _writes_to(pair, pair.docs, "manager", "Who keeps the index?")
    _writes_to(pair, pair.manager, "docs", "Which index do you mean?")
    _ends(pair, pair.docs, "Read.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for manager's answer"
    _writes_to(pair, pair.docs, "manager", "The one of the guide.")
    _ends(pair, pair.docs, "Told it.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for manager's answer", (
        "its answer takes its own question not back"
    )
    _writes_to(pair, pair.manager, "docs", "I do.")
    _ends(pair, pair.docs, "Written down.")
    assert _look(pair.docs) == "wrapped up"


def test_what_another_manager_asks_it_is_open_until_it_answers(pair: Pair) -> None:
    _told(pair)
    _writes_to(pair, pair.docs, "manager", "Who keeps the index?")
    _writes_to(pair, pair.manager, "docs", "I do. Where is the guide's?", kind="question")
    _writes_to(pair, pair.manager, "docs", "I keep the index.")
    _ends(pair, pair.docs, "Read.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for its answer to manager"
    _writes_to(pair, pair.docs, "manager", "In docs/index.md.")
    _ends(pair, pair.docs, "Told it.")
    assert _look(pair.docs) == "wrapped up"


def test_a_third_manager_answers_for_no_other(pair: Pair) -> None:
    fleet_service.add_manager(pair.project, "api", "The API")
    api = _at_rest(pair.now()["api"], pair.tmux)
    _submits(api, _first_line(api))
    _told(pair)
    _writes_to(pair, pair.docs, "manager", "Who keeps the index?")
    _writes_to(pair, api, "docs", "The API pages are up.")
    _ends(pair, pair.docs, "Read.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for manager's answer"


def test_what_it_was_asked_before_it_wrapped_up_holds_nothing(pair: Pair) -> None:
    _writes_to(pair, pair.manager, "docs", "Shall we meet?")
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


def test_a_fresh_start_keeps_what_it_asked_another_manager(pair: Pair, tmp_path: Path) -> None:
    _told(pair)
    _writes_to(pair, pair.docs, "manager", "Who keeps the index?")
    _ends(pair, pair.docs, "Asked.")
    _restarted_fresh(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _turn(pair, "docs", _first_line(docs), "Nothing is left.")
    fleet_service.tend_managers()
    _look(docs)
    assert pair.now()["docs"].ended_at is None
    assert _line(pair) == "wrapping up, waits for manager's answer"
