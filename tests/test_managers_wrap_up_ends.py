"""The end of a manager (MM1; MM0, 10): what its line says it waits for, a stop that its person
takes back, one that was cut off, and what the person and the others are told of it."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest

from aisquare.core import program
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks, managers, wrap_up
from aisquare.services import team as team_service
from tests.test_managers_add import _starts_at_once, _turn_of
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    _paused_and_resumed,
    _read_up,
    _restarted,
    _restarted_fresh,
    _resumed,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as
from tests.test_managers_when_it_was_read import _sends
from tests.test_managers_whose_words import NOTICE, _in_its_window, _news, _submits, _talk
from tests.test_managers_wrap_up import (
    _board,
    _events,
    _is_wrapping,
    _look,
    _told,
    tree,
    workers,
)
from tests.test_managers_wrap_up_answers import _keeps_its_talk_in, _writes
from tests.test_managers_wrap_up_waits import (
    _a_note,
    _during,
    _ends,
    _is_being_stopped,
    _line,
    _now,
    _prompted,
    _stays,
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


# --- what its line says --------------------------------------------------------------------------


def test_a_manager_its_person_interrupted_says_so(pair: Pair, tmp_path: Path) -> None:
    """An Esc ends no turn: "its turn to end" had its person wait for what does not come."""
    _writes(tmp_path / "docs.jsonl", said=None)
    _told(pair)
    _prompted(pair.docs)
    assert _line(pair) == "wrapping up, waits for its turn to end"
    _keeps_its_talk_in(pair.docs, tmp_path / "docs.jsonl")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for docs, interrupted"


def test_an_agent_is_named_with_what_it_is_waited_for(pair: Pair, tmp_path: Path) -> None:
    _told(pair)
    _prompted(pair.writer)
    _ends(pair, pair.docs, "Done.")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for coder-2's turn to end"
    _writes(tmp_path / "coder-2.jsonl", said=None)
    _keeps_its_talk_in(pair.writer, tmp_path / "coder-2.jsonl")
    assert _stays(pair) and _line(pair) == "wrapping up, waits for coder-2, interrupted"


# --- a stop now that its person takes back --------------------------------------------------------


def _stops_itself(pair: Pair) -> None:
    """Its person has docs stop now, and it has run the command: it ends after its turn."""
    _submits(pair.docs, "Stop now, please.")
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 0 and "docs stops next" in said, said


@pytest.mark.parametrize("again", [_restarted, _restarted_fresh, _resumed, _paused_and_resumed])
def test_a_manager_started_again_is_not_stopped_by_the_word_before(
    again: Callable[[Pair, str, Path], None],
    pair: Pair,
    tmp_path: Path,
    workers: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker was cut off, and its person started docs again within the five minutes."""
    _stops_itself(pair)
    again(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    workers.clear()
    start = _now()
    monkeypatch.setattr(wrap_up, "_now", lambda: start + timedelta(minutes=3))
    fleet_service.tend_managers()
    assert workers == []
    _look(docs)
    assert pair.now()["docs"].ended_at is None


def test_no_wait_takes_it_back(
    pair: Pair, workers: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _stops_itself(pair)
    _submits(pair.docs, "No, wait.")
    assert _look(pair.docs) == "it is not wrapping up"
    workers.clear()
    start = _now()
    monkeypatch.setattr(wrap_up, "_now", lambda: start + timedelta(minutes=3))
    fleet_service.tend_managers()
    assert workers == [] and pair.now()["docs"].ended_at is None


def test_no_wait_takes_it_back_while_the_worker_waits_for_the_turn(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    _stops_itself(pair)
    said: list[float] = []

    def they_write(seconds: float) -> None:
        said.append(seconds)
        if len(said) == 1:
            _submits(pair.docs, "No, wait.")

    monkeypatch.setattr(wrap_up, "_sleep", they_write)
    assert "taken back" in _look(pair.docs)
    assert len(said) == 1 and pair.now()["docs"].ended_at is None


def test_a_wake_does_not_take_it_back(pair: Pair) -> None:
    _stops_itself(pair)
    _submits(pair.docs, NOTICE, "notice")
    _read_up(pair.docs)
    pair.tmux.typed.clear()
    _submits(pair.docs, _news(pair))
    _submits(pair.docs, "Is the build green?", "schedule")
    assert _look(pair.docs) == "stopped"


def test_in_doubt_whether_they_wrote_it_is_not_stopped(pair: Pair) -> None:
    _stops_itself(pair)
    _submits(pair.docs, "No, wait.")
    _talk(pair.docs).unlink()
    assert _look(pair.docs) == "it is not wrapping up"
    assert pair.now()["docs"].ended_at is None


def _thanks(pair: Pair) -> None:
    _submits(pair.docs, "Thanks!")


def _thanks_in_a_note(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "Thanks!", "--to", "docs")
    assert code == 0, said


@pytest.mark.parametrize("writes", [_thanks, _thanks_in_a_note])
def test_both_are_told_that_it_was_not_stopped(writes: Callable[[Pair], None], pair: Pair) -> None:
    """Whatever they write takes it back, and they may not have meant to."""
    _stops_itself(pair)
    writes(pair)
    pair.monkeypatch.setattr(program, "_in_app", True)  # its tick may be the one that says it
    for _ in range(2):
        _look(pair.docs)
        fleet_service.tend_managers()
    [line] = [e for e in _events(pair, "note") if "was not stopped" in e.text]
    assert line.to_role == "docs", "docs reads it, and its person on its board"
    assert "its person wrote to it" in line.text
    assert "fleet stop" in line.text and "docs --now`" in line.text, "the way to do it after all"
    with _in_its_window(pair.docs):
        goes_on = hooks.turn_stopped(
            pair.project.root, session_id=pair.docs.session_id, last_message="Stopping now."
        )
    assert goes_on is not None and "was not stopped" in goes_on.reason, "it reads it at once"


def _types_it(pair: Pair) -> None:
    """It waits for docs' turn, which runs the command."""
    _sends(pair.docs, "No, wait.")


def _just_typed_it(pair: Pair) -> None:
    """Claude Code has not written it down yet."""
    _sends(pair.docs, "No, wait.", written=False)


def _notes_it(pair: Pair) -> None:
    code, said = _as(pair, "a person", "note", "No, wait.", "--to", "docs")
    assert code == 0, said


def _tells_it(pair: Pair) -> None:
    """docs is busy: rlx files the words."""
    pair.tmux.output_at[pair.docs.pane_id] = _now()
    code, said = _as(pair, "a person", "fleet", "tell", "docs", "No, wait.")
    assert code == 0 and "typed" not in said, said


THEY_WRITE = pytest.mark.parametrize("writes", [_types_it, _just_typed_it, _notes_it, _tells_it])


def _told_what_it_cost(pair: Pair, said: str, stopped: list[str]) -> None:
    """docs runs on, and it and its person are told so, once, and which agents did not."""
    now = pair.now()
    ended = {label for label, row in now.items() if row.manager == "docs" and row.ended_at}
    assert ended == set(stopped)
    assert _look(pair.docs) == "it is not wrapping up"
    [note] = [e for e in _events(pair, "note") if "was not stopped" in e.text]
    assert note.to_role == "docs"
    for text in (said, note.text):
        assert "docs was not stopped" in text and "docs --now`" in text, text
        assert ("stopped by then" in text) is bool(stopped)
        assert all(label in text for label in stopped)
        assert not stopped or f"{stopped[0]}` brings" in text, text


@THEY_WRITE
def test_no_wait_while_its_agents_are_stopped_keeps_the_rest(
    writes: Callable[[Pair], None], pair: Pair
) -> None:
    """They write while the second of four is being stopped: that one goes too."""
    rows = _agents(pair, 4)
    _submits(pair.docs, "Stop now, please.")
    first, second = _order_of_stops(pair, rows, lambda: writes(pair))
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 1 and "stops next" not in said, said
    _told_what_it_cost(pair, said, [first[0], second[0]])


@pytest.mark.parametrize("writes", [_types_it, _notes_it, _tells_it])
def test_no_wait_before_the_command_runs_costs_nothing(
    writes: Callable[[Pair], None], pair: Pair
) -> None:
    """docs has not read it as it runs the command."""
    _submits(pair.docs, "Stop now, please.")
    writes(pair)
    code, said = _as(pair, "docs", "--json", "fleet", "stop", "docs", "--now")
    told = json.loads(said)
    assert code == 1 and told["stopped"] == [] and told["stops_next"] is None, said
    _told_what_it_cost(pair, told["kept"], [])


@THEY_WRITE
def test_no_wait_as_the_last_agent_is_stopped_keeps_the_manager(
    writes: Callable[[Pair], None], pair: Pair
) -> None:
    _submits(pair.docs, "Stop now, please.")
    _during(pair, "coder-2", lambda: writes(pair), after=True)
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 1, said
    _told_what_it_cost(pair, said, ["coder-2"])


def test_no_wait_after_the_command_says_what_it_cost(pair: Pair) -> None:
    _stops_itself(pair)
    _types_it(pair)
    _look(pair.docs)
    [note] = [e for e in _events(pair, "note") if "was not stopped" in e.text]
    assert "coder-2 was stopped by then" in note.text
    _told_what_it_cost(pair, note.text, ["coder-2"])


def test_what_it_has_read_as_it_runs_the_command_lets_it(pair: Pair) -> None:
    """The newest of theirs that it has read is the one that the stop goes back to."""
    _submits(pair.docs, "Stop now, please.")
    _submits(pair.docs, "Yes, all of it.", joins=True)
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 0 and "docs stops next" in said, said
    assert _look(pair.docs) == "stopped"


def _its_schedule(pair: Pair) -> None:
    _submits(pair.docs, "Is the build green?", "schedule")


def _a_notice(pair: Pair) -> None:
    _submits(pair.docs, NOTICE, "notice", joins=True)


def _the_other_manager(pair: Pair) -> None:
    code, said = _as(pair, "manager", "note", "No, wait.", "--to", "docs")
    assert code == 0, said


@pytest.mark.parametrize("comes", [_its_schedule, _a_notice, _the_other_manager])
def test_what_no_person_wrote_does_not_take_a_stop_back(
    comes: Callable[[Pair], None], pair: Pair
) -> None:
    rows = _agents(pair, 3)
    _submits(pair.docs, "Stop now, please.")
    _order_of_stops(pair, rows, lambda: comes(pair))
    code, said = _as(pair, "docs", "fleet", "stop", "docs", "--now")
    assert code == 0 and "docs stops next" in said, said
    assert _look(pair.docs) == "stopped"
    assert all(pair.now()[row.label].ended_at is not None for row in rows)


def test_nothing_is_said_of_a_stop_that_a_start_ended(pair: Pair, tmp_path: Path) -> None:
    _stops_itself(pair)
    _restarted(pair, "docs", tmp_path)
    _look(_at_rest(pair.now()["docs"], pair.tmux))
    assert not [e for e in _events(pair, "note") if "was not stopped" in e.text]


@pytest.mark.parametrize("agents", [True, False], ids=["with an agent", "alone"])
def test_what_stopped_at_its_persons_word_names_no_other(agents: bool, pair: Pair) -> None:
    if not agents:
        fleet_service.stop(pair.project, "coder-2")
    _stops_itself(pair)
    assert _look(pair.docs) == "stopped"
    lines = dict(e.text.split(" ", 1) for e in _events(pair, "agent_exited"))
    assert lines["docs"] == "exited (0) — stopped by itself, at your word"
    assert not agents or lines["coder-2"] == "exited (0) — stopped by docs"


def test_an_agent_that_a_manager_stops_is_said_to_be_stopped_by_that_one(pair: Pair) -> None:
    """Each of them has the role manager, and one of them the name."""
    for name, label in (("docs", "coder-2"), ("manager", "coder-1")):
        code, said = _as(pair, name, "fleet", "stop", label)
        assert code == 0, said
        assert _events(pair, "agent_exited")[-1].text.endswith(f"stopped by {name}")


# --- an end that was cut off --------------------------------------------------------------------


def test_an_end_cut_off_is_finished_with_one_manager_left(pair: Pair) -> None:
    """docs' exit closed its board: the project is back to one manager, which the net left out."""
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    _during(pair, "docs", lambda: _a_note(pair))
    with pair.monkeypatch.context() as cut:
        cut.setattr(wrap_up, "_finish_the_end", lambda *a: False)
        _look(pair.docs)
    assert not managers.several(pair.project) and _events(pair, wrap_up.KIND) == []
    with store_session() as store:
        assert store.projects_to_tend() == [pair.project.id]
    for _ in range(3):
        with store_session() as store:
            fleet_service._tended_at = None
            if fleet_service.tend_due(store):
                fleet_service.tend_managers()
    assert len(_events(pair, wrap_up.KIND)) == 1
    assert any("One more thing." in e.text for e in _events(pair, "watch")), "its unread note"
    with store_session() as store:
        assert store.projects_to_tend() == [], "no end is left to finish"


def test_a_word_that_it_quits_goes_when_another_hand_ended_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    _told(pair)
    with store_session() as store:
        store.set_meta(wrap_up._QUITS + (pair.docs.session_id or ""), _now().isoformat())
    fleet_service.stop_manager(pair.project, "docs", said_by_a_person=True)
    start = _now()
    monkeypatch.setattr(wrap_up, "_now", lambda: start + timedelta(minutes=5))
    fleet_service.tend_managers()
    with store_session() as store:
        assert store.list_meta(wrap_up._QUITS) == {}
    assert _events(pair, wrap_up.KIND) == [], "it was stopped, and has not wrapped up"


@pytest.mark.parametrize("over", [False, True], ids=["killed", "it quit"])
@pytest.mark.parametrize("ago", [timedelta(0), timedelta(seconds=2)])
def test_a_stop_cut_off_just_now_holds_it_not_for_good(
    ago: timedelta,
    over: bool,
    pair: Pair,
    workers: list[list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No app and no service: only docs' own Stop starts a look, and coder-2's stop was cut off
    seconds before it. An agent that quits at its prompt says so by its own hook, and its session
    is over by then; one that was killed says nothing."""
    _told(pair)
    _is_being_stopped(pair.writer, ago=ago)
    if over:
        with _in_its_window(pair.writer):
            hooks.session_ended(
                pair.project.root, session_id=pair.writer.session_id, reason="prompt_input_exit"
            )
    pair.tmux.die(pair.writer.pane_id, 0)
    _ends(pair, pair.docs, "Done.")
    assert _line(pair) == "wrapping up, waits for coder-2's stop or restart"
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.docs.session_id]]
    clock = [_now()]
    monkeypatch.setattr(wrap_up, "_now", lambda: clock[0])
    monkeypatch.setattr(
        wrap_up, "_sleep", lambda s: clock.__setitem__(0, clock[0] + timedelta(seconds=s))
    )
    assert _look(pair.docs) == "wrapped up"


# --- carry on -------------------------------------------------------------------------------------


def _agents(pair: Pair, count: int) -> list[FleetAgent]:
    """docs has ``count`` agents at rest, coder-2 the first."""
    for _ in range(count - 1):
        pair.start("coder", spawned_by=pair.docs.session_id or "")
    return [row for row in pair.now().values() if row.manager == "docs" and not row.is_manager]


def test_carry_on_says_what_it_still_cost(pair: Pair) -> None:
    """Told while the second of four is being stopped: that one goes too."""
    rows = _agents(pair, 4)
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    said: list[str] = []

    def they_cancel() -> None:
        code, out = _as(pair, "a person", "fleet", "wrap-up", "docs", "--cancel")
        assert code == 0, out
        said.append(out)

    first, second = _order_of_stops(pair, rows, they_cancel)
    pair.tmux.typed.clear()
    assert _look(pair.docs) == "it is not wrapping up"
    now = pair.now()
    gone = {row.label for row in rows if now[row.label].ended_at is not None}
    assert gone == {first[0], second[0]} and now["docs"].ended_at is None
    assert "docs carries on" in said[0]
    [note] = [e for e in _events(pair, "note") if "carry on" in e.text]
    for text in (said[0], note.text):
        assert first[0] in text and second[0] in text and "fleet restart" in text, text
    assert note.to_role == "docs" and pair.nudged() == ["docs"]
    for exit_line in _events(pair, "agent_exited"):
        assert "has wrapped up" not in exit_line.text and "docs is wrapping up" in exit_line.text


@pytest.mark.parametrize("labels", [("w1",), ("w1", "w2")])
def test_the_app_and_the_manager_each_hear_a_way_back(labels: tuple[str, ...], pair: Pair) -> None:
    """The app names no command to type; docs types one, wherever its person pressed."""
    _told(pair)
    pair.monkeypatch.setattr(wrap_up, "stopped_so_far", lambda *_: list(labels))
    pair.monkeypatch.setattr(program, "_in_app", True)
    said = fleet_service.carry_on(pair.project, "docs").said or ""
    [note] = [e for e in _events(pair, "note") if "carry on" in e.text]
    them = "it" if len(labels) == 1 else "them"
    assert said.endswith(f"stopped by then; ask docs to bring {them} back") and "`" not in said
    assert "w1`" in note.text and "fleet restart" in note.text


def test_carry_on_just_before_an_agent_is_stopped_keeps_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Told after everything was asked again, and before the stop: a look at screens takes time."""
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    looks, said = wrap_up._seen_on_screens, []

    def they_cancel_meanwhile(row: FleetAgent, agents: list[FleetAgent]) -> object:
        seen = looks(row, agents)
        said.append(fleet_service.carry_on(pair.project, "docs"))
        return seen

    monkeypatch.setattr(wrap_up, "_seen_on_screens", they_cancel_meanwhile)
    assert _look(pair.docs) == "it is not wrapping up"
    assert [one[:3] for one in said] == [(True, (), None)], "it cost nothing"
    assert all(pair.now()[label].ended_at is None for label in ("docs", "coder-2"))


def _order_of_stops(
    pair: Pair, rows: list[FleetAgent], happens: Callable[[], object]
) -> tuple[list[str], list[str]]:
    """``happens`` as the second of the stops begins; the labels, filled as they are stopped."""
    first: list[str] = []
    second: list[str] = []
    real = fleet_service.stop

    def stop(project: object, name: str, **kw: object) -> object:
        if not first:
            first.append(name)
        elif not second:
            second.append(name)
            happens()
        return real(project, name, **kw)  # type: ignore[arg-type]

    pair.monkeypatch.setattr(fleet_service, "stop", stop)
    return first, second


def test_a_script_is_told_which_were_stopped(pair: Pair) -> None:
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    said: list[str] = []
    cancel = ("--json", "fleet", "wrap-up", "docs", "--cancel")
    _during(pair, "coder-2", lambda: said.append(_as(pair, "a person", *cancel)[1]), after=True)
    _look(pair.docs)
    assert json.loads(said[0]) == {
        "manager": "docs", "wrapping_up": False, "changed": True, "stopped": ["coder-2"],
    }  # fmt: skip


def test_carry_on_with_nothing_stopped_says_nothing_of_it(pair: Pair) -> None:
    _told(pair)
    code, said = _as(pair, "a person", "fleet", "wrap-up", "docs", "--cancel")
    assert code == 0 and said.strip() == "✓ docs carries on", said


# --- the last of several -------------------------------------------------------------------------


def _last_and_wrapping(pair: Pair) -> None:
    """Both were told to wrap up, and docs has: manager is the last, and its agent still works."""
    fleet_service.wrap_up(pair.project, "manager")
    _told(pair)
    _ends(pair, pair.docs, "Done.")
    assert _look(pair.docs) == "wrapped up"
    assert not managers.several(pair.project) and _is_wrapping(pair, "manager")


def test_the_last_one_is_stopped_with_its_agents_while_it_wraps_up(pair: Pair) -> None:
    team_service.add_task("the parser", session_ref=pair.manager.session_id)
    _last_and_wrapping(pair)
    leaves = fleet_service.leaves_agents(pair.project, "manager")
    assert leaves is not None and leaves[:3] == (("coder-1",), 1, True)
    _turn_of(pair.now()["coder-1"], "agent:nudge")
    code, said = _as(pair, "coder-1", "fleet", "stop", "manager", "--now")
    assert code != 0 and "a person's decision" in said, said
    code, said = _as(pair, "a person", "fleet", "stop", "manager", "--now")
    now = pair.now()
    assert code == 0 and now["manager"].ended_at is not None is not now["coder-1"].ended_at, said


@pytest.mark.parametrize("label", ["manager", "coder-1"])
def test_the_last_ones_question_is_answered_at_its_prompt(label: str, pair: Pair) -> None:
    """What a person types is kept for it as for one of several, and for its agents."""
    _last_and_wrapping(pair)
    row = pair.now()[label]
    for text, last in (("Go on.", "Shall I drop the index?"), ("Drop it.", "Dropped.")):
        _submits(row, text)
        _read_up(row, state="working")
        with _in_its_window(row):
            hooks.turn_stopped(row.cwd, session_id=row.session_id, last_message=last)
        if label != "manager":
            _ends(pair, pair.manager, "Done.")
        _look(pair.manager)
        assert (pair.now()["manager"].ended_at is not None) is (last == "Dropped."), last


def test_the_last_one_that_stops_itself_heeds_no_wait_too(pair: Pair) -> None:
    _last_and_wrapping(pair)
    _submits(pair.manager, "Stop now, please.")
    _sends(pair.manager, "No, wait.")
    code, said = _as(pair, "manager", "fleet", "stop", "manager", "--now")
    assert code == 1 and "manager was not stopped" in said, said
    assert pair.now()["coder-1"].ended_at is None


def test_one_alone_that_does_not_wrap_up_is_asked_nothing(pair: Pair) -> None:
    _last_and_wrapping(pair)
    assert fleet_service.carry_on(pair.project, "manager")
    assert fleet_service.leaves_agents(pair.project, "manager") is None
    assert fleet_service.agents_left(pair.project, "manager") is None


def test_the_net_goes_on_with_the_last_one(pair: Pair, workers: list[list[str]]) -> None:
    """No Stop of its follows: a person stopped the agent it waited for."""
    _last_and_wrapping(pair)
    _prompted(pair.coder)
    _ends(pair, pair.manager, "Done.")
    _read_up(pair.manager)
    fleet_service.stop(pair.project, "coder-1", nudge=False)
    workers.clear()
    with store_session() as store:
        fleet_service._tended_at = None
        assert fleet_service.tend_due(store)
    fleet_service.tend_managers()
    assert [argv[-2:] for argv in workers] == [["wrap-up", pair.manager.session_id]]
    assert _look(pair.manager) == "wrapped up"
    assert _board(pair, "manager") is not None, "the project keeps its board"
