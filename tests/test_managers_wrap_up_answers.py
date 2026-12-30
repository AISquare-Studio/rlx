"""What answers a question a manager that wraps up waits for (MM1; MM0, 10), and what does not:
only what a person wrote is their answer, and only an answer is another manager's. An open
question outlives the conversation that asked it. Its agents' questions count as its own."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import prompt_origin
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxServer
from aisquare.models import FleetAgent
from aisquare.services import delivery, hooks, managers, needs, power_saver, remote_actions
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import actions
from aisquare.services.remote_server import live_writes
from tests.claude_talk import By, started, writes
from tests.test_first_prompt_delivery import _box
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
from tests.test_managers_when_it_was_read import _a_while_ago, _is_next, _sends, _takes
from tests.test_managers_whose_words import (
    NOTICE,
    _doctor,
    _first_line,
    _hooked,
    _in_its_window,
    _news,
    _persona,
    _quit_and_back,
    _submits,
    _talk,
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
UNREAD = "wrapping up, waits for coder-2 to read its answer"


def _turn(pair: Pair, label: str, text: str, last: str | None, by: By = "typed") -> None:
    """``label`` takes ``text`` as its prompt, reads its board, and ends its turn on ``last``."""
    row = pair.now()[label]
    _submits(row, text, by)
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


def _needs(pair: Pair) -> list[tuple[str, str]]:
    found = needs.agent_needs(fleet_service.list_agents(pair.project))
    return [(need.kind, need.said) for need in found]


WAITS = [(needs.ANSWER, "docs waits for your answer before it quits")]


@pytest.mark.parametrize("ended_by", ["an answer", "carry on", "a stop"])
def test_one_that_waits_for_its_persons_answer_needs_them_until_it_has_it(
    ended_by: str, pair: Pair
) -> None:
    _asked(pair)
    assert _needs(pair) == WAITS
    if ended_by == "an answer":
        _turn(pair, "docs", "No, keep it.", "It stays.")
    elif ended_by == "carry on":
        fleet_service.carry_on(pair.project, "docs")
    else:
        fleet_service.stop_manager(pair.project, "docs")
    assert _needs(pair) == []


def test_what_it_asks_outside_a_wrap_up_is_no_need(pair: Pair) -> None:
    _ends(pair, pair.docs, ASKS)
    assert _needs(pair) == []


def _answers_its_dialog(pair: Pair) -> None:
    """Its person answers in its pane, which goes on: its board says so with its next hook."""
    pane, now = pair.docs.pane_id, datetime.now(tz=UTC)
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET last_seen_at = ? WHERE id = ?",
            ((now - timedelta(seconds=3)).isoformat(), pair.docs.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    pair.tmux.output_at[pane] = now


@pytest.mark.parametrize("asked", [False, True], ids=["a dialog alone", "a question before it"])
def test_a_dialog_it_is_asked_at_is_no_need_once_it_is_answered(asked: bool, pair: Pair) -> None:
    """Its turn goes on for as long as it takes, and asks its person for nothing more. What it
    asked them at the end of a turn before is another thing: that has no answer yet."""
    _told(pair)
    if asked:
        _ends(pair, pair.docs, ASKS)
    _read_up(pair.docs, state="attention")
    assert [kind for kind, _ in _needs(pair)] == [needs.WAITING] and _line(pair) == YOURS
    _answers_its_dialog(pair)
    assert _needs(pair) == (WAITS if asked else [])
    assert _line(pair) == (YOURS if asked else "wrapping up, waits for its turn to end")
    assert "docs" in {row.agent.label for row in fleet_service.list_agents(pair.project)}


def test_one_that_waits_for_its_agent_needs_nobody(pair: Pair) -> None:
    _told(pair)
    _agent_asks(pair)
    assert _line(pair) == ITS and _needs(pair) == []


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


@pytest.mark.parametrize("label", ["docs", "coder-2"])
def test_its_own_schedule_answers_no_question(label: str, pair: Pair) -> None:
    """A loop goes on in the very words that a person once typed."""
    _told(pair)
    line = YOURS if label == "docs" else ITS
    _turn(pair, label, "Go on.", ASKS)
    if label != "docs":
        _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == line
    _turn(pair, label, "Go on.", "Nothing new.", "schedule")
    assert _stays(pair) and _line(pair) == line
    _turn(pair, label, "Go on.", "Dropped.")
    if label != "docs":
        _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


def test_what_cannot_be_told_to_be_a_persons_answers_none(pair: Pair) -> None:
    """Its transcript is gone: rlx waits, and its line says for what."""
    _asked(pair)
    _submits(pair.docs, "Drop it.")
    _talk(pair.docs).unlink()
    _ends_its_turn(pair, "Dropped.")
    assert _stays(pair) and _line(pair) == YOURS


# --- a person's words do, by each of their doors -----------------------------------------------


def _shell_note(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "Drop it.", "--to", "docs")
    assert code == 0, said


def _to_every_manager(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "Drop what nobody reads.", "--to", "managers")
    assert code == 0, said


def _by_its_sessions_id(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "Drop it.", "--to", pair.docs.session_id or "")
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


def _the_phones_tell_at_a_dialog(pair: Pair) -> None:
    """Its Enter might answer the dialog: rlx files the words."""
    with pair.monkeypatch.context() as open_now:
        open_now.setattr(remote_actions, "action_may_answer", lambda snap: True)
        told = remote_actions.action_tell_auto(
            pair.project, "docs", "Drop it.", None, pin=pair.docs.id, agent_id=None, trail=str
        )
    assert told.typed == "no" and "filed" in told.how


@pytest.mark.parametrize(
    "answers",
    [
        _shell_note,
        _to_every_manager,
        _by_its_sessions_id,
        _tell_to_a_busy_one,
        _the_phones,
        _the_phones_tell_at_a_dialog,
    ],
)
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


@pytest.mark.parametrize("kind", ["note", "question"])
@pytest.mark.parametrize("wraps_up", [False, True])
def test_a_persons_note_wakes_the_manager_it_names_once(
    wraps_up: bool, kind: str, pair: Pair
) -> None:
    if wraps_up:
        _asked(pair)
    code, said = _as(pair, "a person", "note", "Drop it.", "--kind", kind, "--to", "docs")
    assert code == 0, said
    assert pair.nudged() == ["docs"]


def test_an_answer_is_not_lost_in_a_long_turn(pair: Pair) -> None:
    """More came after it in that turn than rlx keeps."""
    _asked(pair)
    _submits(pair.docs, "Drop it.")
    for _ in range(managers.PROMPTS_KEPT + 6):
        _submits(pair.docs, NOTICE, "notice", joins=True)
    _ends_its_turn(pair, "Dropped.")
    assert _look(pair.docs) == "wrapped up"


# --- an answer that comes before the question is whole -------------------------------------------


def _types_it(pair: Pair, row: FleetAgent) -> None:
    _sends(row, "Drop it.")


def _its_manager_types_it(pair: Pair, row: FleetAgent) -> None:
    with prompt_origin.sent_by(prompt_origin.AGENT):
        delivery.paste(TmuxServer("none"), row.pane_id, "Drop it.", agent="claude-code")
    _sends(row, "Drop it.")


@pytest.mark.parametrize("waited", [0, 90, 1785])
@pytest.mark.parametrize(
    ("label", "sends"),
    [("docs", _types_it), ("coder-2", _types_it), ("coder-2", _its_manager_types_it)],
)
def test_an_answer_sent_while_it_still_writes_is_read_after_it(
    label: str, sends: Callable[[Pair, FleetAgent], None], waited: int, pair: Pair
) -> None:
    """They read the question on its screen as it writes it, and answer. The answer waits for the
    end of that turn, as long as that takes, and begins the next."""
    pair.monkeypatch.setattr(TmuxServer, "paste", lambda *_: None)
    line = YOURS if label == "docs" else ITS
    _told(pair)
    row = pair.now()[label]
    _submits(row, NOTICE, "notice")
    sends(pair, row)
    _a_while_ago(row, timedelta(seconds=waited))
    _ends_on(pair, label, ASKS)
    assert _line(pair) == line, "it has not read it"
    _is_next(row, "Drop it.")
    _ends_on(pair, label, "Dropped.")
    assert _look(pair.docs) == "wrapped up", _line(pair)


@pytest.mark.parametrize("label", ["docs", "coder-2"])
def test_what_it_had_read_as_it_asked_is_no_answer(label: str, pair: Pair) -> None:
    line = YOURS if label == "docs" else ITS
    _told(pair)
    row = pair.now()[label]
    _submits(row, NOTICE, "notice")
    sent = _sends(row, "Look at chapter 4.")
    _takes(row, "Look at chapter 4.", sent)
    _ends_on(pair, label, ASKS)
    _submits(row, NOTICE, "notice")
    _ends_on(pair, label, "Noted.")
    assert _stays(pair) and _line(pair) == line


@pytest.mark.parametrize("label", ["docs", "coder-2"])
def test_an_answer_that_still_waits_is_none_yet(label: str, pair: Pair) -> None:
    """The phone types it into a turn that a notice began: that turn ends without it."""
    pair.monkeypatch.setattr(TmuxServer, "paste", lambda *_: None)
    line = YOURS if label == "docs" else ITS
    _told(pair)
    row = pair.now()[label]
    _submits(row, "Go on.")
    _ends_on(pair, label, ASKS)
    _submits(row, NOTICE, "notice")
    with prompt_origin.persons_words("Drop it."):
        delivery.paste(TmuxServer("none"), row.pane_id, "Drop it.", agent="claude-code")
    _sends(row, "Drop it.")
    _ends_on(pair, label, "Noted.")
    assert _stays(pair) and _line(pair) == line
    _is_next(row, "Drop it.")
    _ends_on(pair, label, "Dropped.")
    assert _look(pair.docs) == "wrapped up", _line(pair)


def test_an_answer_that_was_written_down_late_counts_all_the_same(pair: Pair) -> None:
    """The turn that read it ended, and its transcript did not show it yet."""
    _asked(pair)
    ran = _hooked(pair.docs, "Drop it.")
    _ends_on(pair, "docs", "Dropped.")
    assert _stays(pair) and _line(pair) == YOURS
    writes(_talk(pair.docs), started("Drop it.", "typed", ran))
    _submits(pair.docs, NOTICE, "notice")
    _ends_on(pair, "docs", "Noted.")
    assert _look(pair.docs) == "wrapped up", _line(pair)


@pytest.mark.parametrize("agent", ["codex", "kimi"])
def test_where_no_record_says_when_it_was_read_it_counts_from_its_hook(
    agent: str, pair: Pair
) -> None:
    _told(pair)
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET agent = ? WHERE id = ?", (agent, pair.docs.session_id)
        )
        store._conn.commit()  # type: ignore[attr-defined]
    _submits(pair.docs, "Go on.")
    _ends_on(pair, "docs", ASKS)
    assert _stays(pair) and _line(pair) == YOURS
    _submits(pair.docs, "Drop it.")
    _ends_on(pair, "docs", "Dropped.")
    assert _look(pair.docs) == "wrapped up"


@pytest.mark.parametrize(
    ("label", "who"), [("docs", "a person"), ("coder-2", "a person"), ("coder-2", "docs")]
)
def test_a_note_that_came_while_it_still_wrote_answers_it(label: str, who: str, pair: Pair) -> None:
    """The end of the turn that asks hands it the note, and it goes on with that."""
    _told(pair)
    row = pair.now()[label]
    _submits(row, NOTICE, "notice")
    _answers_it(pair, who, label)
    with _in_its_window(row):
        goes_on = hooks.turn_stopped(row.cwd, session_id=row.session_id, last_message=ASKS)
    assert goes_on is not None and "Yes, do." in goes_on.reason
    _ends_on(pair, label, "Dropped.")
    assert _look(pair.docs) == "wrapped up", _line(pair)


def test_a_note_it_had_read_as_it_asked_is_no_answer(pair: Pair) -> None:
    _told(pair)
    _answers_it(pair, "a person", "docs")
    _submits(pair.docs, NOTICE, "notice")
    _read_up(pair.docs, state="working")
    _ends_on(pair, "docs", ASKS)
    _submits(pair.docs, NOTICE, "notice")
    _ends_on(pair, "docs", "Noted.")
    assert _stays(pair) and _line(pair) == YOURS


def _ends_on(pair: Pair, label: str, last: str) -> None:
    """``label``'s turn ends on ``last``, and where it is an agent's, docs ends one after it."""
    row = pair.now()[label]
    _read_up(row, state="working")
    with _in_its_window(row):
        hooks.turn_stopped(row.cwd, session_id=row.session_id, last_message=last)
    pair.tmux.typed.clear()
    if label != "docs":
        _ends(pair, pair.docs, "Done.")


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
    return NOTICE


def _a_person_writes_it(pair: Pair) -> str:
    """By its session's id, in full."""
    code, said = _as(pair, "a person", "note", "Yes, do.", "--to", pair.writer.session_id or "")
    assert code == 0, said
    return NOTICE


@pytest.mark.parametrize(
    "answer", [_its_manager_tells_it, _a_person_types, _its_manager_writes_it, _a_person_writes_it]
)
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


# --- an answer that is a note, which wakes no agent ----------------------------------------------


def _answers_it(pair: Pair, who: str = "docs", to: str = "coder-2") -> None:
    code, said = _as(pair, who, "note", "Yes, do.", "--to", to)
    assert code == 0, said


@pytest.mark.parametrize("who", ["docs", "a person"])
@pytest.mark.parametrize("by", ["its name", "its session"])
def test_an_agent_is_woken_once_for_the_note_that_answers_it(by: str, who: str, pair: Pair) -> None:
    """Its manager waits for it, and it would never read the note. Until it has, the line says
    what is waited for now."""
    _told(pair)
    _agent_asks(pair)
    _ends(pair, pair.docs, "Done.")
    session = pair.writer.session_id or ""
    _answers_it(pair, who, "coder-2" if by == "its name" else session)
    assert pair.nudged() == ["coder-2"]
    assert _stays(pair) and _line(pair) == UNREAD
    assert pair.nudged() == ["coder-2"], "once"
    with _in_its_window(pair.writer):
        _submits(pair.writer, fleet_service.NUDGE_TEXT)
    with store_session() as store:
        me = store.get_session(session)
        assert me is not None and me.cursor >= store.latest_seq(pair.project.id), "it reads it"
    hooks.turn_stopped(pair.project.root, session_id=session, last_message="Fixed.")
    assert _look(pair.docs) == "wrapped up"


def test_a_note_that_comes_in_its_turn_is_read_after_it(pair: Pair) -> None:
    """A turn that ended before it read the note has not taken the answer."""
    _told(pair)
    _agent_asks(pair)
    _submits(pair.writer, NOTICE, "notice")
    _answers_it(pair)
    assert pair.nudged() == [], "it is not at its prompt"
    with pair.monkeypatch.context() as inside:  # it goes on after no news of its board
        inside.setattr(team_service, "deliver_notes_at_turn_end", lambda: False)
        hooks.turn_stopped(
            pair.project.root, session_id=pair.writer.session_id, last_message="Noted."
        )
    _ends(pair, pair.docs, "Done.")
    assert _line(pair) == UNREAD
    fleet_service.tend_managers()
    assert pair.nudged() == ["coder-2"]


def test_what_is_in_the_way_is_waited_out(pair: Pair) -> None:
    _told(pair)
    _agent_asks(pair)
    pair.tmux.screens[pair.writer.pane_id] = _box("I think that")
    _answers_it(pair)
    fleet_service.tend_managers()
    assert pair.nudged() == []
    pair.tmux.screens[pair.writer.pane_id] = _box()
    fleet_service.tend_managers()
    fleet_service.tend_managers()
    assert pair.nudged() == ["coder-2"]


def test_a_note_wakes_no_other_agent(pair: Pair) -> None:
    """Nor one whose manager is not wrapping up, one that asked nothing, or for a note that
    answers nothing: as ever."""
    _agent_asks(pair)
    _answers_it(pair)
    fleet_service.tend_managers()
    assert pair.nudged() == [], "docs is not wrapping up"
    _told(pair)
    _agent_asks(pair)
    fleet_service.carry_on(pair.project, "docs")
    pair.tmux.typed.clear()
    _answers_it(pair)
    fleet_service.tend_managers()
    assert pair.nudged() == [], "nor any more"
    _told(pair)
    _turn(pair, "coder-2", "Go on.", "Fixed.")
    _answers_it(pair)
    fleet_service.tend_managers()
    assert pair.nudged() == [], "it asked nothing"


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
