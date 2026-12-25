"""What a manager that wraps up waits for (MM1; MM0, 10): in any doubt rlx does not end it. It
ends on a turn that is over, with no question open, asked again at every step of the end; a
person can take it back until it is gone; and only a person stops it."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import PROJECT_BOARD, FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks, managers, transcript, wrap_up
from aisquare.services import team as team_service
from aisquare.services.captain.errors import Refused
from tests.test_managers_add import _run, _starts_at_once, _turn_of
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    _read_up,
    _resumable,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as
from tests.test_managers_wrap_up import (
    _board,
    _captain_stops,
    _events,
    _is_wrapping,
    _look,
    _told,
    tree,
    workers,
)

__all__ = [
    "_starts_at_once",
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


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _prompted(row: FleetAgent, origin: str = "agent:nudge") -> None:
    """A prompt starts a turn of ``row``, by ``origin``."""
    with store_session() as store:
        store.mark_prompted(row.session_id or "", _now())
    _turn_of(row, origin)
    _read_up(row, state="working")


def _ends(pair: Pair, row: FleetAgent, last: str | None, origin: str = "agent:nudge") -> None:
    """A whole turn of ``row``, started by ``origin``: it read its board and said ``last``."""
    _prompted(row, origin)
    _read_up(row)
    hooks.turn_stopped(pair.project.root, session_id=row.session_id, last_message=last)
    pair.tmux.typed.clear()


def _fails(pair: Pair, row: FleetAgent) -> None:
    """A turn of ``row`` starts, and ends on an API error."""
    _prompted(row)
    hooks.turn_failed(
        session_id=row.session_id, error="server_error", message="API Error: 500", hand_over=False
    )
    pair.tmux.typed.clear()


def _stays(pair: Pair) -> bool:
    """Whether nothing ends docs: neither the net nor a worker's look."""
    fleet_service.tend_managers()
    _look(pair.docs)
    now = pair.now()
    return now["docs"].ended_at is None and now["coder-2"].ended_at is None


def _line(pair: Pair, label: str = "docs") -> str:
    """What the manager's own line says of its wrap-up."""
    [status] = [s for s in fleet_service.list_agents(pair.project) if s.agent.label == label]
    return status.wrapping_line or ""


# --- a question to its person ----------------------------------------------------------------


@pytest.mark.parametrize(
    "last",
    [
        "Shall I drop chapter 4?",
        "Which one should it be?\n\n1. the first\n2. the second\n3. neither\n\nTell me which.",
        "**Shall I drop chapter 4?**",
        "Shall I drop chapter 4? (yes or no)",
        "Shall I drop chapter 4? I would keep it. Everything else is done.",
        "`chapter 4`: keep it?`",
        "Shall I drop chapter 4\uff1f",
        "",
        None,
    ],
)
def test_a_question_to_its_person_holds_it(last: str | None, pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, last)
    assert _stays(pair)
    assert _line(pair) == "wrapping up, waits for your answer"


@pytest.mark.parametrize(
    "last",
    [
        "All of it is done.",
        "Done. The guide is at https://docs.example/guide?page=2 for the others.",
        "Was it hard? No.\n" + "\n".join(f"{n}. chapter {n} is written" for n in range(30)),
    ],
)
def test_what_asks_nothing_does_not_hold_it(last: str, pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, last)
    assert _look(pair.docs) == "wrapped up"


def test_a_wake_between_answers_no_question(pair: Pair) -> None:
    """Its question stands however many wakes it reads after it: only a person answers it."""
    _told(pair)
    _ends(pair, pair.docs, "Shall I drop chapter 4?")
    _ends(pair, pair.docs, "Noted.")
    _ends(pair, pair.docs, "Nothing for me in that.", origin="agent:continuation")
    assert _stays(pair) and "waits for your answer" in _line(pair)
    _ends(pair, pair.docs, "Dropped.", origin="human:typed")
    assert _look(pair.docs) == "wrapped up"


def test_a_persons_note_answers_it_too(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Shall I drop chapter 4?")
    team_service.add_note("Keep it.", to_role="docs", board_id=pair.project.id)
    _ends(pair, pair.docs, "Kept.")
    assert _look(pair.docs) == "wrapped up"


def test_an_agents_note_does_not(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Shall I drop chapter 4?")
    team_service.add_note("Keep it.", to_role="docs", session_ref=pair.writer.session_id)
    _ends(pair, pair.docs, "Noted.")
    assert _stays(pair)


def test_a_question_the_board_kept_it_going_after_stands(pair: Pair) -> None:
    """News keeps its turn going past the question: the Stop that says so is not its last."""
    _told(pair)
    _prompted(pair.docs, "human:typed")
    team_service.add_note("Up.", to_role="docs", session_ref=pair.manager.session_id)
    pair.tmux.typed.clear()
    decision = hooks.turn_stopped(
        pair.project.root, session_id=pair.docs.session_id, last_message="Shall I drop it?"
    )
    assert decision is not None, "it goes on, for the note"
    _read_up(pair.docs)
    hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, last_message="Noted.")
    assert _stays(pair)


def _codex(path: Path, said: str) -> None:
    def item(role: str, kind: str, text: str) -> dict[str, Any]:
        payload = {"type": "message", "role": role, "content": [{"type": kind, "text": text}]}
        at = _now().isoformat().replace("+00:00", "Z")
        return {"timestamp": at, "type": "response_item", "payload": payload}

    lines = [item("user", "input_text", "go on"), item("assistant", "output_text", said)]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


def _kimi(path: Path, said: str) -> None:
    from tests.test_kimi_transcript import Journal

    journal = Journal(path)
    journal.time = int(_now().timestamp() * 1000) - 2_999  # its third record is written now
    journal.prompt("go on")
    journal.event("step.begin", stepUuid="s1")
    journal.event("content.part", stepUuid="s1", part={"type": "text", "text": said})


@pytest.mark.parametrize("timely", [True, False], ids=["written before", "written after"])
@pytest.mark.parametrize(("agent", "write"), [("codex", _codex), ("kimi", _kimi)])
def test_where_the_hook_names_no_message_the_transcript_does(
    agent: str, write: Callable[[Path, str], None], timely: bool, pair: Pair, tmp_path: Path
) -> None:
    """Codex's Stop and Kimi Code's hand on no last message: it is read where they write it,
    then, or by the worker where it was not written yet."""
    path = tmp_path / "session.jsonl"
    with store_session() as store:
        for table in ("fleet_agent", "team_session"):
            where = "id" if table == "team_session" else "session_id"
            store._conn.execute(  # type: ignore[attr-defined]
                f"UPDATE {table} SET agent = ? WHERE {where} = ?", (agent, pair.docs.session_id)
            )
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET transcript_path = ? WHERE id = ?",
            (str(path), pair.docs.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    _told(pair)
    with pair.monkeypatch.context() as patched:
        patched.setattr(wrap_up, "_seen_on_screens", lambda *a, **k: None)  # Claude Code's screens
        for said, over in (("Shall I drop chapter 4?", False), ("Dropped.", True)):
            _prompted(pair.docs, "human:typed")
            if timely:
                write(path, said)
            _read_up(pair.docs)
            hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, agent=agent)
            if not timely:
                write(path, said)
            tail = transcript.read_transcript_tail(path, agent=agent)
            assert tail is not None and tail.last_text == said
            assert (_look(pair.docs) == "wrapped up") is over, said


def test_a_message_not_read_at_its_stop_is_read_by_the_net(pair: Pair, tmp_path: Path) -> None:
    """Not written yet at the Stop, with a task still open: read a moment later, it is no
    question for good."""
    path = tmp_path / "rollout.jsonl"
    with store_session() as store:
        for sql in (
            "UPDATE fleet_agent SET agent = 'codex' WHERE session_id = ?",
            f"UPDATE team_session SET agent = 'codex', transcript_path = '{path}' WHERE id = ?",
        ):
            store._conn.execute(sql, (pair.docs.session_id,))  # type: ignore[attr-defined]
        store._conn.commit()  # type: ignore[attr-defined]
    task, _ = team_service.add_task("a", session_ref=pair.docs.session_id)
    _told(pair)
    _prompted(pair.docs)
    _read_up(pair.docs)
    hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, agent="codex")
    _codex(path, "One is left.")
    fleet_service.tend_managers()
    team_service.finish_task(task.id, session_ref=pair.docs.session_id)
    _prompted(pair.docs)
    _codex(path, "Done.")
    _read_up(pair.docs)
    hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, agent="codex")
    assert _line(pair) == "wrapping up", "nothing holds it, and no question is open"


def test_news_that_a_schedule_holds_back_is_waited_for(pair: Pair) -> None:
    """docs is woken for it later, by its schedule: it has not read it yet."""
    _run(pair.project, pair.monkeypatch, "fleet", "manager-policy", "manager_wake", "schedule")
    task, _ = team_service.add_task("chapter 1", session_ref=pair.docs.session_id)
    _told(pair)
    _ends(pair, pair.docs, "One is left.")
    team_service.finish_task(task.id, session_ref=pair.writer.session_id)
    _ends(pair, pair.writer, "Done.")
    with store_session() as store:
        session = store.get_session(pair.docs.session_id or "")
        assert session is not None
        waiting = team_service.pending_wake(store, session)
    assert waiting.now is None and waiting.held, "what the test is about"
    assert _look(pair.docs) == "kept: it waits for its next turn"
    _ends(pair, pair.docs, "Read.")
    assert _look(pair.docs) == "wrapped up"


@pytest.mark.parametrize("closed_by", ["the store", "an older rlx"])
def test_one_whose_board_opens_again_is_not_wrapping_up(closed_by: str, pair: Pair) -> None:
    """A person brings back one that ended on its way: it is not told to quit once more."""
    _told(pair)
    with store_session() as store:
        if closed_by == "the store":
            assert store.close_manager_board(pair.project.id, "docs", _now())
            shut = store.manager_boards(pair.project.id, open_only=False)
            assert [one.wrapping_since for one in shut if one.name == "docs"] == [None]
        else:
            store._conn.execute(  # type: ignore[attr-defined]
                "UPDATE manager_board SET closed_at = ? WHERE name = 'docs'", (_now().isoformat(),)
            )
            store._conn.commit()  # type: ignore[attr-defined]
    fleet_service._keep_its_board_open(pair.project, "docs")
    board = _board(pair)
    assert board is not None and board.closed_at is None and board.wrapping_since is None


# --- a turn that is not over -----------------------------------------------------------------


def test_a_failed_turn_of_its_own_is_not_over(pair: Pair) -> None:
    """The turn before it ended well, and this one was to write what the others need to know."""
    _told(pair)
    _ends(pair, pair.docs, "Closed the last task. Next I write it down.")
    _fails(pair, pair.docs)
    assert _stays(pair) and "waits for its failed turn" in _line(pair)
    _ends(pair, pair.docs, "Written down.")
    assert _look(pair.docs) == "wrapped up"


def test_a_turn_that_has_begun_is_not_over(pair: Pair) -> None:
    """Its state still reads the turn before: a prompt has come since."""
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    with store_session() as store:
        store.mark_prompted(pair.docs.session_id or "", _now() + timedelta(seconds=1))
    assert _stays(pair)


def test_an_agents_failed_turn_is_not_over(pair: Pair) -> None:
    _told(pair)
    _fails(pair, pair.writer)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and "waits for coder-2's failed turn" in _line(pair)


def test_an_agent_a_person_interrupted_has_not_finished(pair: Pair) -> None:
    """An Esc fires no Stop: its box is idle, and its session reads working still."""
    _told(pair)
    _prompted(pair.writer)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and "waits for coder-2" in _line(pair)


def test_an_agent_whose_transcript_ends_interrupted_has_not_finished(
    pair: Pair, tmp_path: Path
) -> None:
    path = tmp_path / "coder-2.jsonl"
    record = {
        "type": "user",
        "uuid": "u1",
        "timestamp": _now().isoformat(),
        "message": {
            "role": "user",
            "content": [{"type": "text", "text": "[Request interrupted by user]"}],
        },
    }
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET transcript_path = ? WHERE id = ?",
            (str(path), pair.writer.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and "waits for coder-2, interrupted" in _line(pair)


def test_an_agent_that_has_not_read_its_first_message_has_not_begun(pair: Pair) -> None:
    _told(pair)
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE fleet_agent SET first_prompt = 'pending' WHERE id = ?", (pair.writer.id,)
        )
        store._conn.commit()  # type: ignore[attr-defined]
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and "coder-2 to begin" in _line(pair)


@pytest.mark.parametrize("how", ["exited", "killed", "window gone", "a stop cut off"])
@pytest.mark.parametrize("last", ["working", "waiting"])
def test_an_agent_that_is_gone_holds_nothing(
    last: str, how: str, pair: Pair, workers: list[list[str]]
) -> None:
    """Its row still reads as running where nothing has looked since: no app, no service. An
    end that was no clean exit is news to its manager, as any look would have told it."""
    _told(pair)
    _read_up(pair.writer, state=last)
    if how == "window gone":
        pair.tmux.vanish(pair.writer.pane_id)
    else:
        pair.tmux.die(pair.writer.pane_id, 137 if how == "killed" else 0)
    if how == "a stop cut off":
        _is_being_stopped(pair.writer, ago=timedelta(minutes=1))
    _ends(pair, pair.docs, "Done.")
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]
    if how in ("killed", "window gone"):
        assert _look(pair.docs) == "kept: it waits for its next turn"
        assert pair.nudged() == ["docs"]
        _ends(pair, pair.docs, "It had finished.")
    assert _look(pair.docs) == "wrapped up"
    assert pair.now()["coder-2"].ended_at is not None and _board(pair) is None


def _is_being_stopped(row: FleetAgent, *, ago: timedelta) -> None:
    """The mark a stop or a restart leaves on ``row``'s session before it types its exit."""
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET state = ?, last_seen_at = ? WHERE id = ?",
            (team_service.HANDOVER_STATE, (_now() - ago).isoformat(), row.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]


def test_one_a_stop_or_a_restart_has_in_hand_is_left_to_it(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    pair.tmux.die(pair.writer.pane_id, 0)
    _is_being_stopped(pair.writer, ago=timedelta(seconds=2))
    assert _stays(pair) and _line(pair) == "wrapping up, waits for coder-2"


def test_an_end_that_was_cut_off_is_finished_by_the_net(pair: Pair) -> None:
    """The worker was killed once docs was stopped: what came as it quit still has a reader."""
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "docs", lambda: _a_task(pair))
    with pair.monkeypatch.context() as cut:
        cut.setattr(wrap_up, "_finish_the_end", lambda *a: False)
        _look(pair.docs)
    assert pair.now()["docs"].ended_at is not None and _events(pair, wrap_up.KIND) == []
    for _ in range(2):
        fleet_service.tend_managers()
    assert len(_events(pair, wrap_up.KIND)) == 1 and _board(pair) is None
    assert any("chapter 9" in e.text for e in _events(pair, "watch"))


def test_one_that_a_person_stopped_has_not_wrapped_up(pair: Pair) -> None:
    """The worker was killed as it began to quit docs, and its person stopped it then."""
    pair.start("manager", label="api", part=managers.part_of("the API"))
    _told(pair)
    with store_session() as store:
        store.set_meta(wrap_up._QUITS + (pair.docs.session_id or ""), _now().isoformat())
    fleet_service.stop_manager(pair.project, "docs")
    for _ in range(2):
        fleet_service.tend_managers()
    assert _events(pair, wrap_up.KIND) == [], "it was stopped: nobody says that it had finished"


def test_a_paused_managers_line_says_who_resumes_it(pair: Pair) -> None:
    _told(pair)
    fleet_service.pause_agent(pair.project, "docs", actor="user")
    fleet_service.tend_managers()
    assert _stored(pair) == "you to resume it"
    assert _line(pair) == "wrapping up, waits for you to resume it"


# --- a question to another manager -----------------------------------------------------------


@pytest.mark.parametrize("kind", ["question", "note"])
def test_a_question_to_another_manager_holds_it_until_that_one_answers(
    kind: str, pair: Pair
) -> None:
    _told(pair)
    team_service.add_note(
        "Who keeps the index?", kind=kind, to_role="manager", session_ref=pair.docs.session_id
    )
    _ends(pair, pair.docs, "Asked manager.")
    assert _stays(pair) and "waits for manager's answer" in _line(pair)
    team_service.add_note("Hm.", to_role="docs", session_ref=pair.coder.session_id)
    _ends(pair, pair.docs, "That is no answer.")
    assert _stays(pair), "an agent of the other's does not answer for it"
    team_service.add_note("I do.", to_role="docs", session_ref=pair.manager.session_id)
    _ends(pair, pair.docs, "Written down.")
    assert _look(pair.docs) == "wrapped up"


def test_a_question_it_takes_back_holds_it_no_more(pair: Pair) -> None:
    _told(pair)
    for text in ("Who keeps the index?", "Found it, no answer needed."):
        team_service.add_note(text, to_role="manager", session_ref=pair.docs.session_id)
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


def test_a_question_to_all_managers_is_answered_by_any(pair: Pair) -> None:
    _told(pair)
    team_service.add_note(
        "Who keeps the index?", to_role="managers", session_ref=pair.docs.session_id
    )
    _ends(pair, pair.docs, "Asked.")
    assert _stays(pair) and "waits for a manager's answer" in _line(pair)
    team_service.add_note("I do.", to_role="docs", session_ref=pair.manager.session_id)
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"


@pytest.mark.parametrize("to", ["all managers", "all-managers", "its id"])
def test_a_question_holds_it_however_the_other_is_named(to: str, pair: Pair) -> None:
    _told(pair)
    name = (pair.manager.session_id or "")[:8] if to == "its id" else to
    team_service.add_note("Who keeps it?", to_role=name, session_ref=pair.docs.session_id)
    _ends(pair, pair.docs, "Asked.")
    assert _stays(pair) and "manager's answer" in _line(pair)
    team_service.add_note("I do, all.", to_role="managers", session_ref=pair.manager.session_id)
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up", "an answer to all of them answers it"


# --- between the last look and the end -------------------------------------------------------


def _during(
    pair: Pair, label: str, happens: Callable[[], object], *, after: bool = False
) -> list[str]:
    """``happens``, once, as the stop of ``label`` begins (or ``after`` it): the stops asked."""
    stops: list[str] = []
    real = fleet_service.stop

    def stop(project: Any, name: str, **kw: Any) -> Any:
        first = name == label and name not in stops
        stops.append(name)
        if first and not after:
            happens()
        receipt = real(project, name, **kw)
        if first and after:
            happens()
        return receipt

    pair.monkeypatch.setattr(fleet_service, "stop", stop)
    return stops


def test_carry_on_works_until_the_manager_itself_is_gone(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    stops = _during(pair, "coder-2", lambda: fleet_service.carry_on(pair.project, "docs"))
    assert _look(pair.docs) == "it is not wrapping up"
    assert stops == ["coder-2"] and pair.now()["docs"].ended_at is None
    [note] = [e for e in _events(pair, "note") if "carry on" in e.text]
    assert note.to_role == "docs"


def test_it_is_told_which_agents_had_ended_by_then(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "coder-2", lambda: fleet_service.carry_on(pair.project, "docs"), after=True)
    _look(pair.docs)
    [note] = [e for e in _events(pair, "note") if "carry on" in e.text]
    assert "coder-2 had been stopped" in note.text


def _a_task(pair: Pair) -> None:
    team_service.add_task("chapter 9", cwd=pair.project.root, manager="docs")


def _a_note(pair: Pair) -> None:
    team_service.add_note("One more thing.", to_role="docs", session_ref=pair.manager.session_id)


def _a_prompt(pair: Pair) -> None:
    _prompted(pair.docs, "human:typed")


def _an_agent(pair: Pair) -> None:
    row = pair.start("coder", label="late", spawned_by=pair.docs.session_id)
    _prompted(row)


@pytest.mark.parametrize("comes", [_a_task, _a_note, _a_prompt, _an_agent])
def test_what_comes_while_its_agents_are_stopped_keeps_it(
    comes: Callable[[Pair], None], pair: Pair
) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "coder-2", lambda: comes(pair))
    assert _look(pair.docs).startswith("kept: ")
    assert pair.now()["docs"].ended_at is None and _is_wrapping(pair)


def test_no_agent_is_stopped_once_something_has_come(pair: Pair) -> None:
    second = pair.start("tester", spawned_by=pair.docs.session_id)
    _at_rest(second, pair.tmux)
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    stops = _during(pair, "coder-2", lambda: _a_task(pair))
    _look(pair.docs)
    assert len(stops) == 1 and pair.now()["docs"].ended_at is None


@pytest.mark.parametrize("after", [False, True], ids=["as it quits", "once it has"])
def test_carry_on_says_when_it_came_too_late(after: bool, pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    heard: list[str] = []

    def person() -> None:
        code, said = _run(pair.project, pair.monkeypatch, "fleet", "wrap-up", "docs", "--cancel")
        heard.append(f"{code} {said}")

    _during(pair, "docs", person, after=after)
    assert _look(pair.docs) == "wrapped up"
    with pytest.raises(fleet_service.TooLate):
        fleet_service.carry_on(pair.project, "docs")
    assert heard[0].startswith("1 ") and "too late" in heard[0], heard
    assert "fleet restart" in heard[0] and "carries on" not in heard[0], heard


def test_a_note_that_comes_as_it_quits_reaches_the_others(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "docs", lambda: _a_note(pair))
    assert _look(pair.docs) == "wrapped up"
    assert "manager" in pair.nudged()
    [line] = [e for e in _events(pair, "watch") if "did not read" in e.text]
    assert "One more thing." in line.text


def test_a_task_that_comes_as_it_quits_is_on_the_project_board(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "docs", lambda: _a_task(pair))
    assert _look(pair.docs) == "wrapped up"
    assert "manager" in pair.nudged()
    with store_session() as store:
        [task] = [t for t in store.team_tasks(pair.project.id) if t.title == "chapter 9"]
    assert (task.manager, task.status) == (PROJECT_BOARD, "todo")
    assert any("chapter 9" in e.text for e in _events(pair, "watch"))
    assert _board(pair) is None, "nothing is left on its board"


def test_an_agent_a_person_starts_as_it_quits_is_no_ones_and_runs_on(pair: Pair) -> None:
    """Its person has just started it: it is not stopped, and its news has a reader."""
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "docs", lambda: pair.start("coder", label="late", manager="docs"))
    assert _look(pair.docs) == "wrapped up"
    late = pair.now()["late"]
    assert (late.ended_at, late.manager) == (None, None) and _board(pair) is None
    assert any("late" in e.text for e in _events(pair, "watch"))
    pair.read_all()
    team_service.add_note("Up.", kind="result", session_ref=late.session_id)
    assert pair.nudged() == ["manager"]


def test_one_that_would_not_stop_can_still_be_told_to_carry_on(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    real = fleet_service.stop

    def stop(project: Any, name: str, **kw: Any) -> Any:
        if name == "docs":
            raise fleet_service.FleetError("its box holds a draft")
        return real(project, name, **kw)

    pair.monkeypatch.setattr(fleet_service, "stop", stop)
    assert _look(pair.docs).startswith("kept: docs was not stopped")
    assert fleet_service.carry_on(pair.project, "docs") is True


@pytest.mark.parametrize("who", ["docs", "coder-2"])
def test_rlxs_own_wake_line_in_a_box_is_sent_and_holds_nothing(who: str, pair: Pair) -> None:
    """Its Enter was dropped, and nothing new will send it: it is no draft of a person's."""
    from tests.test_first_prompt_delivery import _box

    _told(pair)
    _ends(pair, pair.docs, "Done.")
    row = pair.now()[who]
    pair.tmux.screens[row.pane_id] = _box(fleet_service.NUDGE_TEXT)
    said = _look(pair.docs)
    assert "draft" not in said and said.startswith("kept: it waits for "), said
    sent = [(kind, text) for pane, kind, text in pair.tmux.typed if pane == row.pane_id]
    assert sent and set(sent) == {("key", "Enter")}, "sent as it stands, and not typed again"
    pair.tmux.screens[row.pane_id] = _box()
    _ends(pair, row, "Nothing new.")
    assert _look(pair.docs) == "wrapped up"


def test_a_persons_words_beside_it_are_a_draft(pair: Pair) -> None:
    from tests.test_first_prompt_delivery import _box

    _told(pair)
    _ends(pair, pair.docs, "Done.")
    pair.tmux.screens[pair.docs.pane_id] = _box(f"{fleet_service.NUDGE_TEXT} and then")
    assert "a draft is in its input box" in _look(pair.docs)
    assert _stored(pair) == "docs: a draft is in its input box", "said at once, not by the net"
    assert pair.tmux.typed == [] and pair.now()["docs"].ended_at is None


# --- one worker at a time --------------------------------------------------------------------


def test_two_workers_never_end_one_manager_twice(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    second: list[str] = []
    stops = _during(pair, "coder-2", lambda: second.append(_look(pair.docs)))
    assert _look(pair.docs) == "wrapped up"
    assert second == ["another worker looks at it"]
    assert stops == ["coder-2", "docs"] and len(_events(pair, wrap_up.KIND)) == 1


def test_the_net_starts_no_second_while_one_looks(
    pair: Pair, workers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A look can last two minutes (a draft in its box), and the net asks every one."""
    from tests.test_first_prompt_delivery import _box

    _told(pair)
    _ends(pair, pair.docs, "Done.")
    workers.clear()
    pair.tmux.screens[pair.docs.pane_id] = _box("wait, one more")
    clock = [_now()]
    monkeypatch.setattr(wrap_up, "_now", lambda: clock[0])

    def sleep(seconds: float) -> None:
        clock[0] += timedelta(seconds=seconds)
        fleet_service.tend_managers()

    monkeypatch.setattr(wrap_up, "_sleep", sleep)
    assert "a draft is in its input box" in _look(pair.docs)
    assert workers == []
    clock[0] += timedelta(minutes=2)
    fleet_service.tend_managers()
    assert len(workers) == 1, "it ended without ending docs: the net goes on"


def test_a_worker_that_was_cut_off_holds_no_other_for_long(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")

    def dies(seconds: float) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as cut, pytest.raises(KeyboardInterrupt):
        cut.setattr(wrap_up, "_seen_on_screens", lambda *a, **k: dies(0))
        _look(pair.docs)
    later = _now() + timedelta(minutes=3)
    monkeypatch.setattr(wrap_up, "_now", lambda: later)
    assert _look(pair.docs) == "wrapped up"


# --- a restart keeps it ----------------------------------------------------------------------


@pytest.mark.parametrize("fresh", [False, True], ids=["resumed", "fresh"])
def test_a_restart_with_nothing_left_keeps_the_wrap_up_and_the_board(
    fresh: bool, pair: Pair
) -> None:
    """Between the old window's end and the new one's start its row reads as stopped."""
    fleet_service.stop(pair.project, "coder-2")
    _resumable(pair.now()["docs"], Path(pair.project.root))
    _told(pair)
    since = _board(pair)
    spawn = fleet_service.spawn
    gaps: list[bool] = []

    def in_the_gap(*a: Any, **kw: Any) -> Any:
        gaps.append(pair.now()["docs"].ended_at is not None)
        fleet_service.tend_managers()
        return spawn(*a, **kw)

    pair.monkeypatch.setattr(fleet_service, "spawn", in_the_gap)
    fleet_service.restart(pair.project, "docs", fresh=fresh)
    assert gaps == [True]
    board = _board(pair)
    assert board is not None and since is not None
    assert board.wrapping_since == since.wrapping_since is not None


def test_a_restart_that_fails_closes_no_board(pair: Pair) -> None:
    """Nobody stopped it: it is down until someone starts it again."""
    fleet_service.stop(pair.project, "coder-2")
    _told(pair)

    def fails(*a: Any, **kw: Any) -> Any:
        raise fleet_service.FleetError("no window")

    with pair.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "spawn", fails)
        with pytest.raises(fleet_service.FleetError):
            fleet_service.restart(pair.project, "docs", fresh=True)
    fleet_service.tend_managers()
    assert pair.now()["docs"].ended_at is not None and _is_wrapping(pair)


# --- Stop now is a person's ------------------------------------------------------------------


@pytest.mark.parametrize("words", [(), ("--now",), ("--force",), ("--now", "--force")], ids=str)
@pytest.mark.parametrize("who", ["docs", "coder-2", "nobody's"])
def test_only_a_person_stops_a_manager(who: str, words: tuple[str, ...], pair: Pair) -> None:
    if who == "nobody's":
        who = pair.start("coder").label
        assert pair.now()[who].manager is None
    _turn_of(pair.now()[who], "agent:nudge")
    code, said = _as(pair, who, "fleet", "stop", "docs", *words)
    assert code != 0 and "a person's decision" in said, said
    assert "--now" not in said and "wrap-up" not in said, "it names no way round"
    now = pair.now()
    assert now["docs"].ended_at is None and now["coder-2"].ended_at is None


def test_one_with_nothing_left_is_a_persons_to_stop_too(pair: Pair) -> None:
    fleet_service.stop(pair.project, "coder-2")
    _turn_of(pair.docs, "agent:nudge")
    code, said = _as(pair, "docs", "fleet", "stop", "docs")
    assert code != 0 and "a person's decision" in said, said
    with pytest.raises(fleet_service.FleetError, match="a person's decision"):
        fleet_service.stop_manager(pair.project, "docs", actor=pair.docs.session_id or "")
    assert pair.now()["docs"].ended_at is None


def test_the_one_manager_of_a_project_is_stopped_as_ever(pair: Pair) -> None:
    fleet_service.stop(pair.project, "coder-2")
    fleet_service.stop(pair.project, "docs")
    assert not managers.several(pair.project)
    code, said = _as(pair, "coder-1", "fleet", "stop", "manager")
    assert code == 0 and pair.now()["manager"].ended_at is not None, said


@pytest.mark.parametrize("agents", [True, False], ids=["with an agent", "alone"])
def test_it_stops_itself_last_when_its_person_asked_it(
    agents: bool, pair: Pair, workers: list[list[str]]
) -> None:
    """The command runs in the window it is to close: its agents end first, and what ends it is
    not in that window."""
    if not agents:
        fleet_service.stop(pair.project, "coder-2")
    _turn_of(pair.docs, "human:typed")
    wakes: list[object] = []
    pair.monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **kw: wakes.append(kw))
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 0 and "docs stops next" in said, said
    assert wakes == [], "no exit of its agents wakes it just before its own"
    now = pair.now()
    assert now["coder-2"].ended_at is not None and now["docs"].ended_at is None
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]
    assert _look(pair.docs) == "stopped"
    assert pair.now()["docs"].ended_by == "stopped" and _board(pair) is None
    assert _events(pair, wrap_up.KIND) == [], "it was stopped, and wrapped up nothing"


def test_its_own_stop_is_taken_up_by_the_net_or_forgotten(
    pair: Pair, workers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker that was to end it was cut off: the net starts another. Not hours later,
    when docs may have been told to go on."""
    _turn_of(pair.docs, "human:typed")
    fleet_service.stop_manager(pair.project, "docs", actor=pair.docs.session_id or "")
    workers.clear()
    fleet_service.tend_managers()
    assert workers == [], "the first has it in hand"
    start = _now()
    monkeypatch.setattr(wrap_up, "_now", lambda: start + timedelta(minutes=3))
    fleet_service.tend_managers()
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]
    monkeypatch.setattr(wrap_up, "_now", lambda: start + timedelta(hours=1))
    workers.clear()
    fleet_service.tend_managers()
    assert workers == [] and _look(pair.docs) == "it is not wrapping up"
    assert pair.now()["docs"].ended_at is None


@pytest.mark.parametrize("door", ["shell", "captain"])
def test_a_stop_now_that_was_cut_off_is_finished_by_the_next(door: str, pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    assert pair.now()["coder-2"].ended_at is None
    if door == "shell":
        code, said = _as(pair, "a person", "fleet", "stop", "docs")
        assert code != 0 and "docs has stopped, and has 1 agent running" in said, said
        assert "wrap-up" not in said and "--now" in said, said
        code, said = _as(pair, "a person", "fleet", "stop", "docs", "--now")
        assert code == 0 and "stopped coder-2" in said, said
        code, said = _as(pair, "a person", "fleet", "stop", "docs", "--now")
        assert code != 0, "nothing of its runs"
    else:
        with pytest.raises(Refused, match="docs has stopped"):
            _captain_stops(pair, "stop docs")
        _captain_stops(pair, "stop them now")
    assert pair.now()["coder-2"].ended_at is not None and _board(pair) is None


@pytest.mark.parametrize("who", ["docs", "coder-2"])
@pytest.mark.parametrize("box", ["/exit", "/exit now", "/exit, marked by nobody"])
def test_a_stop_now_cut_off_before_its_enter_is_finished(who: str, box: str, pair: Pair) -> None:
    """rlx's own exit command, typed and not sent. A letter more is a person's, and so is one
    that no stop had begun."""
    from tests.test_first_prompt_delivery import _box

    row = pair.now()[who]
    text, _, unmarked = box.partition(", ")
    pair.tmux.screens[row.pane_id] = _box(text)
    if not unmarked:
        with store_session() as store:
            assert store.mark_handover(row.session_id or "", held_after=_now())
    if box == "/exit":
        done = fleet_service.stop_manager(pair.project, "docs")
        assert {one.agent.label for one in done.receipts} == {"docs", "coder-2"}
        sent = [(kind, said) for pane, kind, said in pair.tmux.typed if pane == row.pane_id]
        assert sent == [("key", "Enter")], "sent as it stands, and not typed again"
        return
    if who == "docs":
        with pytest.raises(fleet_service.FleetError, match="unsent text"):
            fleet_service.stop_manager(pair.project, "docs")
    else:
        [(label, why)] = fleet_service.stop_manager(pair.project, "docs").failed
        assert label == "coder-2" and "unsent text" in why
    assert pair.now()[who].ended_at is None


@pytest.mark.parametrize("stops", ["docs", "coder-2"])
def test_an_agent_started_as_the_manager_stops_is_stopped_too(stops: str, pair: Pair) -> None:
    late: list[FleetAgent] = []
    _during(
        pair,
        stops,
        lambda: late.append(pair.start("coder", label="late", spawned_by=pair.docs.session_id)),
    )
    done = fleet_service.stop_manager(pair.project, "docs")
    assert late[0].manager == "docs"
    assert done.receipts[0].agent.label == "docs"
    assert {one.agent.label for one in done.receipts} == {"docs", "coder-2", "late"}
    assert pair.now()["late"].ended_at is not None


# --- the manager's line ----------------------------------------------------------------------


def test_its_line_says_what_it_waits_for(pair: Pair) -> None:
    assert "wrapping up" not in _line(pair)
    tasks = [
        team_service.add_task(title, session_ref=pair.docs.session_id)[0] for title in ("a", "b")
    ]
    _told(pair)
    assert _line(pair) == "wrapping up, waits for 2 open tasks"
    team_service.finish_task(tasks[0].id, session_ref=pair.docs.session_id)
    assert _line(pair) == f"wrapping up, waits for #{tasks[1].number}"
    team_service.finish_task(tasks[1].id, session_ref=pair.docs.session_id)
    pair.read_all()
    assert _line(pair) == "wrapping up, waits for its turn to end"
    fleet_service.pause_agent(pair.project, "coder-2", actor="user")
    assert _line(pair) == "wrapping up, waits for coder-2, paused"
    code, said = _run(pair.project, pair.monkeypatch, "fleet", "ls")
    assert code == 0 and "waits for coder-2, paused" in said, said
    assert "wrapping up" not in _line(pair, "manager")


def _stored(pair: Pair) -> str | None:
    """What a screen that reads the board alone shows of it, without asking anything else."""
    board = _board(pair)
    assert board is not None
    return board.wrapping_waits


def test_the_board_says_it_as_the_last_look_found_it(pair: Pair) -> None:
    task, _ = team_service.add_task("a", session_ref=pair.docs.session_id)
    _told(pair)
    assert _stored(pair) == f"#{task.number}", "at once"
    _ends(pair, pair.docs, "Shall I drop it?")
    assert _stored(pair) == "your answer", "a person's comes first: only they can give it"
    _ends(pair, pair.docs, "Kept.", origin="human:typed")
    assert _stored(pair) == f"#{task.number}"
    team_service.finish_task(task.id, session_ref=pair.docs.session_id)
    fleet_service.pause_agent(pair.project, "coder-2", actor="user")
    fleet_service.tend_managers()
    assert _stored(pair) == "coder-2, paused", "the net looks where no turn of its ends"
    fleet_service.carry_on(pair.project, "docs")
    assert _stored(pair) is None and _line(pair) == ""


def test_told_again_it_says_what_it_waits_for(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Shall I drop it?")
    code, said = _run(pair.project, pair.monkeypatch, "fleet", "wrap-up", "docs")
    assert code == 0 and "wrapping up already" in said and "it waits for your answer" in said
    code, said = _run(pair.project, pair.monkeypatch, "--json", "fleet", "wrap-up", "docs")
    assert code == 0 and json.loads(said)["waits_for"] == "your answer"


def test_one_that_crashed_waits_for_its_person(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    pair.tmux.die(pair.docs.pane_id, 137)
    assert _look(pair.docs) == "kept: it waits for you to start it again"
    assert _stored(pair) == "you to start it again"


def test_what_an_agent_asks_a_person_comes_first(pair: Pair) -> None:
    for title in ("a", "b"):
        team_service.add_task(title, session_ref=pair.docs.session_id)
    _told(pair)
    _read_up(pair.writer, state="attention")
    assert _line(pair) == "wrapping up, waits for your answer to coder-2"


def test_its_line_says_what_its_screen_holds_it_for(pair: Pair) -> None:
    from tests.test_first_prompt_delivery import _box

    _told(pair)
    _ends(pair, pair.docs, "Done.")
    pair.tmux.screens[pair.docs.pane_id] = _box("wait, one more")
    _look(pair.docs)
    assert "a draft is in its input box" in _line(pair)
    pair.tmux.screens[pair.docs.pane_id] = _box()
    _ends(pair, pair.docs, "Done.")
    assert "draft" not in _line(pair)
