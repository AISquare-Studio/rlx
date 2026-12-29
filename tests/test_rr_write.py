"""The writer's side of rr on the local team store."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli import rr_write as rr_cli
from aisquare.core.orchestrator import team_project
from aisquare.core.state import get_state
from aisquare.core.store import store_session
from aisquare.models import TeamEvent, TeamSession
from aisquare.services import pending, rr_write
from aisquare.services import project as project_service
from aisquare.services.rr_source import Need

ASKER = "aaaa1111-0000-0000-0000-000000000000"
ANSWERER = "bbbb2222-0000-0000-0000-000000000000"

pytestmark = pytest.mark.usefixtures("project_capture")


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    pending.set_person("Dev A")
    return work


def _agent(ref: str = ASKER) -> None:
    project = team_project(Path.cwd())
    now = datetime.now(tz=UTC)
    with store_session() as store:
        store.ensure_project(project)
        store.upsert_session(
            TeamSession(id=ref, project_id=project.id, started_at=now, last_seen_at=now)
        )


def _events() -> list[TeamEvent]:
    with store_session() as store:
        return store.filtered_events(team_project(Path.cwd()).id, limit=100)


def _question(**kwargs: object) -> TeamEvent:
    _agent()
    return rr_write.ask(
        "Dev A",
        "Use the second host?",
        ends_with="answer",
        session_ref=ASKER,
        **kwargs,  # type: ignore[arg-type]
    )


def test_ask_requires_a_named_person_or_team() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask("", "Use the second host?", ends_with="answer", session_ref=ASKER)
    assert caught.value.code == "who"
    assert "Name a person or `team`" in caught.value.repair
    assert _events() == []


def test_short_question_needs_no_summary_and_choices_survive() -> None:
    question = _question(choices=["second host", "wait"])
    assert question.kind == "question"
    assert question.to_role == "Dev A"
    assert question.meta is not None
    assert question.meta["summary"] == "Use the second host?"
    assert question.meta["choices"] == ["second host", "wait"]
    assert question.meta["version"] == 1
    assert "agent_may" not in question.meta
    assert "only_you" not in question.meta


def test_summary_must_be_the_short_question_itself() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask(
            "Dev A",
            "Use the second host?",
            ends_with="answer",
            summary="Host choice",
            session_ref=ASKER,
        )
    assert caught.value.code == "short_line"
    with pytest.raises(rr_write.WriteRefused):
        rr_write.ask("Dev A", "x" * 81, ends_with="answer", session_ref=ASKER)


def test_an_agent_may_not_answer_without_explicit_consent() -> None:
    question = _question()
    _agent(ANSWERER)
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(
            in_reply_to=question.id,
            to_version=1,
            text="Use the second host.",
            session_ref=ANSWERER,
        )
    assert caught.value.code == "needs_the_person"
    assert "--agent-may" in caught.value.repair
    assert _events() == [question]


def test_agent_may_is_team_only_and_absent_without_consent() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask(
            "Dev A",
            "Use the second host?",
            ends_with="answer",
            agent_may=True,
            session_ref=ASKER,
        )
    assert caught.value.code == "usage"
    assert "`team` only" in caught.value.repair
    assert _events() == []
    question = rr_write.ask("team", "Why is the retry red?", ends_with="answer", session_ref=ASKER)
    assert question.meta is not None and "agent_may" not in question.meta


def test_an_agent_may_answer_a_consenting_team_question() -> None:
    _agent()
    question = rr_write.ask(
        "team", "Why is the retry red?", ends_with="answer", agent_may=True, session_ref=ASKER
    )
    _agent(ANSWERER)
    answer = rr_write.answer(
        in_reply_to=question.id,
        to_version=1,
        text="The old cache is stale.",
        session_ref=ANSWERER,
    )
    assert answer.kind == "answer"
    assert answer.meta is not None
    assert answer.meta["reply_to"] == question.id
    assert answer.meta["to_version"] == 1
    assert answer.to_role == ASKER


def test_agent_consent_never_overrides_only_you() -> None:
    _agent()
    question = rr_write.ask(
        "team",
        "Please merge draft 12: it is green.",
        ends_with="answer",
        agent_may=True,
        session_ref=ASKER,
    )
    assert question.meta is not None and question.meta["only_you"] is True
    _agent(ANSWERER)
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(
            in_reply_to=question.id,
            to_version=1,
            text="Merge it.",
            session_ref=ANSWERER,
        )
    assert caught.value.code == "needs_the_person"


def test_an_only_you_answer_from_no_terminal_needs_the_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _agent()
    question = rr_write.ask(
        "team",
        "Please merge draft 12: it is green.",
        ends_with="answer",
        agent_may=True,
        session_ref=ASKER,
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(in_reply_to=question.id, to_version=1, text="Merge it.")
    assert caught.value.code == "needs_the_person"
    assert _events() == [question]


def test_an_only_you_answer_with_an_agent_mark_needs_the_person(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _agent()
    question = rr_write.ask(
        "team",
        "Please merge draft 12: it is green.",
        ends_with="answer",
        agent_may=True,
        session_ref=ASKER,
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(in_reply_to=question.id, to_version=1, text="Merge it.")
    assert caught.value.code == "needs_the_person"
    assert _events() == [question]


def test_a_consenting_agents_answer_is_marked_as_the_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: True)
    _agent()
    question = rr_write.ask(
        "team", "Why is the retry red?", ends_with="answer", agent_may=True, session_ref=ASKER
    )
    answer = rr_write.answer(in_reply_to=question.id, to_version=1, text="The old cache is stale.")
    assert answer.session_id is None
    assert answer.actor == "agent"


def _team_question_agents_may_answer() -> TeamEvent:
    _agent()
    return rr_write.ask(
        "team", "Which size?", ends_with="answer", agent_may=True, session_ref=ASKER
    )


def _answer_as(
    monkeypatch: pytest.MonkeyPatch, question: TeamEvent, *, person: bool, text: str
) -> TeamEvent:
    """Answer with no rlx session, as the person in a terminal or as an agent with its mark."""
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: not person)
    return rr_write.answer(in_reply_to=question.id, to_version=1, text=text)


def _stored_answers() -> list[TeamEvent]:
    return sorted((event for event in _events() if event.kind == "answer"), key=lambda e: e.seq)


def test_the_persons_answer_is_not_swallowed_by_an_agents_with_the_same_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    question = _team_question_agents_may_answer()
    agents = _answer_as(monkeypatch, question, person=False, text="Large")
    persons = _answer_as(monkeypatch, question, person=True, text="Large")
    assert persons.id != agents.id
    assert persons.session_id is None
    assert persons.actor is None
    assert agents.actor == "agent"
    assert len(_stored_answers()) == 2


def test_the_persons_same_words_twice_stay_one_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    question = _team_question_agents_may_answer()
    _answer_as(monkeypatch, question, person=False, text="Large")
    first = _answer_as(monkeypatch, question, person=True, text="Large")
    again = _answer_as(monkeypatch, question, person=True, text="Large")
    assert again.id == first.id
    assert first.actor is None
    assert first.meta is not None and first.meta["status"] == "already"
    assert [event.actor for event in _stored_answers()] == ["agent", None]


def test_the_same_agents_words_twice_stay_one_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    question = _team_question_agents_may_answer()
    first = _answer_as(monkeypatch, question, person=False, text="Large")
    again = _answer_as(monkeypatch, question, person=False, text="Large")
    assert again.id == first.id
    assert [event.actor for event in _stored_answers()] == ["agent"]


def _rail_need(question: TeamEvent) -> Need | None:
    from aisquare.services.rr_local import LocalRailSource

    return next((n for n in LocalRailSource().needs() if n.seq == question.seq), None)


@pytest.mark.parametrize("asker", ["an agent", "the person"])
@pytest.mark.parametrize("door", ["shell", "f3"])
def test_the_rails_words_say_what_rr_answer_does(
    monkeypatch: pytest.MonkeyPatch, door: str, asker: str
) -> None:
    """The rail says which answer ends a question, and the writer's commands do what it says: a
    note to the asker leaves it waiting; an answer kept with rr answer ends it; close N too."""
    from aisquare.cli.rr import shell_ways
    from aisquare.cli.ui.rr import PLACES
    from aisquare.services import team as team_service

    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    _agent()
    with store_session() as store:  # the rail shows the projects that the person added
        store.onboard_project(team_project(Path.cwd()), explicit=True)
    if asker == "an agent":
        question = _question()
    else:
        question = rr_write.ask("team", "Why is the retry red?", ends_with="answer")
    need = _rail_need(question)
    assert need is not None
    ways = shell_ways() if door == "shell" else PLACES
    said = " ".join((*ways.ends(need), *ways.help_close))
    assert "Your answer does not close" not in said
    if door == "shell":
        assert "A note does not close it" in said
        assert "rlx rr answer" in said
        assert f"rlx pending show {need.seq} prints it whole." in said
        assert f"rlx pending close {need.seq}" in said
        from aisquare.cli import pending as pending_cli
        from aisquare.cli.app import app as cli

        monkeypatch.setattr(
            pending_cli, "_live_pane_sources", lambda: pending.PendingSources(dialogs=lambda n: [])
        )
        get_state().json_output = False
        shown = CliRunner().invoke(cli, ["pending", "show", str(need.seq)])
        assert shown.exit_code == 0, shown.output
        assert f"rlx rr answer --in-reply-to {question.id} --to-version 1 " in shown.stdout
    else:
        assert "A reply in a pane does not close it." in said
        assert f"Close {need.seq} from a shell." in said
        assert "You close it from a shell, by its number." in said
        assert "An answer kept under it" not in said, "no way to keep one at F3 in this draft"

    team_service.add_note("Use the second host.", kind="note", to_role="design-coder")
    assert _rail_need(question) is not None, "a note leaves the question waiting"
    rr_write.answer(in_reply_to=question.id, to_version=1, text="Use the second host.")
    assert _rail_need(question) is None, "an answer kept with rr answer ends it"


def test_pending_show_prints_the_whole_answer_line_that_ends_the_question(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sentence that names a command is true only when its reader can run it: ``pending show
    N`` prints the whole ``rr answer`` line, the question's id and version in it, and that line,
    copied with words in place of '…', ends the question."""
    import shlex

    from aisquare.cli import pending as pending_cli
    from aisquare.cli.app import app as cli
    from aisquare.core import program as prog

    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    monkeypatch.setattr(
        pending_cli, "_live_pane_sources", lambda: pending.PendingSources(dialogs=lambda now: [])
    )
    get_state().json_output = False
    question = _question()
    with store_session() as store:  # its words were changed once: the answer names version 2
        assert question.meta is not None
        assert store.fold_team_event(
            question.seq,
            text=question.text,
            created_at=question.created_at,
            meta={**question.meta, "version": 2},
        )

    shown = runner.invoke(cli, ["pending", "show", str(question.seq)], env={"COLUMNS": "80"})
    assert shown.exit_code == 0, shown.output
    line = next(row for row in shown.stdout.splitlines() if " rr answer " in row)
    command = line.split(": ", 1)[1]
    assert command == (f'{prog.word()} rr answer --in-reply-to {question.id} --to-version 2 "…"'), (
        "whole on one line, so it is copied whole"
    )

    argv = shlex.split(command.replace("…", "Use the second host."))
    answered = runner.invoke(cli, argv[1:])
    assert answered.exit_code == 0, answered.output
    assert "it waits no more" in answered.output
    again = runner.invoke(cli, ["pending", "show", str(question.seq)])
    assert again.exit_code != 0, "the question waits no more"


def test_a_person_answers_without_agent_consent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    question = _question()
    answer = rr_write.answer(in_reply_to=question.id, to_version=1, text="Use the second host.")
    assert answer.session_id is None
    assert answer.meta is not None and answer.meta["reply_to"] == question.id


def test_an_answer_is_linked_and_a_duplicate_is_stored_once() -> None:
    _agent()
    question = rr_write.ask(
        "team", "Use the second host?", ends_with="answer", agent_may=True, session_ref=ASKER
    )
    _agent(ANSWERER)
    first = rr_write.answer(
        in_reply_to=question.id,
        to_version=1,
        text="Use the second host.",
        session_ref=ANSWERER,
    )
    again = rr_write.answer(
        in_reply_to=question.id,
        to_version=1,
        text="Use the second host.",
        session_ref=ANSWERER,
    )
    assert again.id == first.id
    assert len(_events()) == 2


def test_a_stale_answer_keeps_its_words_without_closing_the_question() -> None:
    _agent()
    question = rr_write.ask(
        "team", "Use the second host?", ends_with="answer", agent_may=True, session_ref=ASKER
    )
    _agent(ANSWERER)
    with store_session() as store:
        assert question.meta is not None
        assert store.fold_team_event(
            question.seq,
            text=question.text,
            created_at=question.created_at,
            meta={**question.meta, "version": 2},
        )
    answer = rr_write.answer(
        in_reply_to=question.id,
        to_version=1,
        text="Use the second host.",
        session_ref=ANSWERER,
    )
    assert answer.meta is not None
    assert answer.meta["status"] == "question_changed"
    assert answer.text == "Use the second host."
    stored_question = next(event for event in _events() if event.id == question.id)
    assert stored_question.meta is not None and "answered_by" not in stored_question.meta


def test_the_same_open_question_is_stored_once() -> None:
    first = _question()
    second = rr_write.ask("Dev A", "Use the second host?", ends_with="answer", session_ref=ASKER)
    assert second.id == first.id
    assert _events() == [first]


@pytest.mark.parametrize("ended_by", ["a replacement", "a close by number", "an answer"])
def test_a_question_that_waits_no_more_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """The same asker's same words are one question only while the first still waits, by rlx
    pending's one rule: a question that a replacement, a close or an answer ended is no
    duplicate, and asking it again asks it again."""
    first = _question()
    if ended_by == "a replacement":
        rr_write.ask(
            "Dev A", "Use the third host?", ends_with="answer", replaces=first.id, session_ref=ASKER
        )
    else:
        _as(monkeypatch, person=True)
        if ended_by == "a close by number":
            pending.close_waiting(str(first.seq))
        else:
            rr_write.answer(in_reply_to=first.id, to_version=1, text="Use it.")
    assert not _waits(first)
    _as(monkeypatch, person=False)  # the same asker, of the same kind, asks the same words
    again = rr_write.ask("Dev A", "Use the second host?", ends_with="answer", session_ref=ASKER)
    assert again.id != first.id, "asked again, not handed back as a duplicate"
    assert _waits(again)


def test_ask_requires_an_end() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask("Dev A", "Use the second host?", ends_with=None, session_ref=ASKER)
    assert caught.value.code == "ends_with"
    assert "--ends-with" in caught.value.repair
    assert _events() == []


@pytest.mark.parametrize(
    "text",
    [
        "Mira must tell the bank by noon.",
        "Mira Okafor must tell the bank by noon.",
        "The owner must tell the bank by noon.",
        "the user should tell the bank by noon.",
    ],
)
def test_the_name_rule_sees_real_name_shapes(text: str) -> None:
    assert pending.names_a_person(text, "Mira, Mira Okafor", ("the user",))


@pytest.mark.parametrize(
    "text",
    [
        "Mira must tell the bank by noon.",
        "Please note: Mira must tell the bank.",
        "This must be fixed before the release.",
        "It should work now.",
        "We will wait for the checks.",
        "Tests should pass on the branch.",
        "Docker must run for this check.",
        "Step B must run first.",
        "Version B should win.",
    ],
)
def test_the_name_rule_does_not_guess_unknown_names(text: str) -> None:
    assert pending.names_a_person(text) is None


@pytest.mark.parametrize(
    "text",
    ["Plan B is ready.", "Phase A passed its checks.", "Option B needs a second look."],
)
def test_the_name_rule_ignores_plan_phase_and_option_labels(text: str) -> None:
    assert pending.names_a_person(text) is None


@pytest.mark.parametrize(
    "text", ["/tmp/Mira/report", "@Mira must act", "Mira@example.test must act"]
)
def test_the_name_rule_ignores_paths_handles_and_mail(text: str) -> None:
    assert pending.names_a_person(text, "Mira") is None


def test_an_unknown_seat_is_refused_for_ask_but_is_no_person_in_a_note() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask("pay-coder", "Is this fence decided?", ends_with="answer", session_ref=ASKER)
    assert caught.value.code == "unknown_person"
    event = rr_write.note("pay-coder decided the fence.", session_ref=ASKER)
    assert event.kind == "note"


def test_a_note_about_a_role_is_not_a_person() -> None:
    _agent()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.ask("manager", "Is this fence decided?", ends_with="answer", session_ref=ASKER)
    assert caught.value.code == "unknown_person"
    event = rr_write.note("The manager decided the fence.", session_ref=ASKER)
    assert event.kind == "note"


def test_a_note_naming_a_person_needs_fyi() -> None:
    question = _question()
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.note("Dev A may like the new guide.", session_ref=ASKER)
    assert caught.value.code == "names_a_person"
    assert "--fyi" in caught.value.repair
    assert _events() == [question]
    event = rr_write.note("Dev A may like the new guide.", fyi=True, session_ref=ASKER)
    assert event.kind == "note"
    assert event.meta is not None and event.meta["fyi"] is True


def test_done_appends_a_new_current_result_and_preserves_the_old_row() -> None:
    _agent()
    first = rr_write.done("The retry page passes its checks.", session_ref=ASKER)
    with store_session() as store:
        original = store.get_event(first.id)
    second = rr_write.done("The old guide is live.", session_ref=ASKER)
    assert second.id != first.id
    assert second.seq > first.seq
    assert second.text == "The old guide is live."
    assert second.meta is not None
    assert second.meta["run_id"] == ASKER
    assert second.meta["rr_done"] is True
    assert second.meta["replaces"] == first.id
    with store_session() as store:
        later = store.events_since(team_project(Path.cwd()).id, first.seq, limit=10)
        assert [event.id for event in later] == [second.id]
        assert store.get_event(first.id) == original
    assert [event for event in _events() if event.kind == "result"] == [first, second]


def test_a_persons_done_does_not_replace_an_agents_result() -> None:
    _agent()
    agent_result = rr_write.done("The agent finished.", session_ref=ASKER)
    person_result = rr_write.done("The person finished.")
    assert person_result.id != agent_result.id
    assert person_result.session_id is None


def test_cli_not_added_is_one_repair_and_leaves_with_one_as_rlx_note_does(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal of the writer's own leaves with 1, as rlx note and rlx pending do; 2 is
    click's own, for a command line that its parser refused (the whole-tree sweep reads it so)."""
    monkeypatch.setattr(project_service, "capture_on", lambda: False)
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")
    result = runner.invoke(app, ["rr", "done", "The guide is live."])
    assert result.exit_code == 1
    assert "project onboard" in result.output
    assert "Traceback" not in result.output


def test_cli_parses_ask_answer_and_done(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    _agent()
    get_state().json_output = True
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")
    answer_help = runner.invoke(app, ["rr", "answer", "--help"])
    assert answer_help.exit_code == 0
    assert "outside an agent's session" in answer_help.output
    assert "terminal of its own" in answer_help.output
    asked = runner.invoke(
        app,
        [
            "rr",
            "ask",
            "Dev A",
            "Old guide or new?",
            "--ends-with",
            "answer",
            "--choice",
            "old guide",
            "--choice",
            "new guide",
            "--as",
            ASKER,
        ],
    )
    assert asked.exit_code == 0, asked.output
    question = next(event for event in _events() if event.kind == "question")
    assert question.meta is not None and question.meta["choices"] == ["old guide", "new guide"]
    answered = runner.invoke(
        app,
        [
            "rr",
            "answer",
            "--in-reply-to",
            question.id,
            "--to-version",
            "1",
            "Use the new guide.",
        ],
    )
    assert answered.exit_code == 0, answered.output
    done = runner.invoke(app, ["rr", "done", "The guide is live.", "--as", ASKER])
    assert done.exit_code == 0, done.output
    payload = json.loads(done.output)
    assert payload["kind"] == "result"
    assert payload["text"] == "The guide is live."
    noted = runner.invoke(app, ["rr", "note", "Dev A may like the new guide.", "--fyi"])
    assert noted.exit_code == 0, noted.output
    assert json.loads(noted.output)["meta"]["fyi"] is True


def _words_then_id(said: str, words: str, event_id: str) -> None:
    """One line: what happened in words, the first words of the line it names, the id after."""
    assert said.count("\n") == 1, said
    assert said.startswith(f"✓ {words}"), said
    assert said.index(words) < said.index(event_id), said


def test_a_persons_screens_say_what_happened_in_words_first(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    _agent()
    get_state().json_output = False
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")

    asked = runner.invoke(
        app, ["rr", "ask", "Dev A", "Use the second host?", "--ends-with", "answer", "--as", ASKER]
    )
    assert asked.exit_code == 0, asked.output
    question = next(event for event in _events() if event.kind == "question")
    _words_then_id(asked.output, "question kept for Dev A: Use the second host?", question.id)
    assert "version 1" in asked.output

    answer_words = ["rr", "answer", "--in-reply-to", question.id, "--to-version", "1"]
    answered = runner.invoke(app, [*answer_words, "Use the second host."])
    assert answered.exit_code == 0, answered.output
    first = next(event for event in _events() if event.kind == "answer")
    _words_then_id(answered.output, "answer kept under: Use the second host?", first.id)
    assert "it waits no more" in answered.output

    again = runner.invoke(app, [*answer_words, "Use the first host."])
    assert again.exit_code == 0, again.output
    assert "it had an answer already" in again.output
    assert "it waits no more" not in again.output

    done = runner.invoke(app, ["rr", "done", "The second host passed its checks.", "--as", ASKER])
    assert done.exit_code == 0, done.output
    result = next(event for event in _events() if event.kind == "result")
    _words_then_id(done.output, "done kept: The second host passed its checks.", result.id)

    noted = runner.invoke(app, ["rr", "note", "Dev A may like the new guide.", "--fyi"])
    assert noted.exit_code == 0, noted.output
    note = next(event for event in _events() if (event.meta or {}).get("fyi"))
    _words_then_id(noted.output, "note kept: Dev A may like the new guide.", note.id)


def _a_person_at_the_shell(monkeypatch: pytest.MonkeyPatch) -> typer.Typer:
    """The whole app, run by a person in a terminal, with no pane to read."""
    from aisquare.cli import pending as pending_cli
    from aisquare.cli.app import app as cli

    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    monkeypatch.setattr(
        pending_cli, "_live_pane_sources", lambda: pending.PendingSources(dialogs=lambda n: [])
    )
    get_state().json_output = False
    return cli


def _waits(question: TeamEvent) -> bool:
    try:
        pending.find_waiting(str(question.seq))
    except pending.NotWaiting:
        return False
    return True


def test_an_answer_to_a_replaced_question_says_the_newer_one_still_waits(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import program as prog

    cli = _a_person_at_the_shell(monkeypatch)
    old = _question()
    new = rr_write.ask(
        "Dev A", "Use the third host?", ends_with="answer", replaces=old.id, session_ref=ASKER
    )
    to_old = ["rr", "answer", "--in-reply-to", old.id, "--to-version", "1", "Use it."]
    answered = runner.invoke(cli, to_old)
    assert answered.exit_code == 0, answered.output
    assert "it waits no more" not in answered.output
    assert (
        "answer kept under: Use the second host? · a newer question replaced it, and that one "
        f"still waits: Use the third host? · {prog.word()} pending show {new.seq} · "
    ) in answered.output
    stored = next(event for event in _events() if event.kind == "answer")
    assert stored.meta is not None and stored.meta["status"] == "question_changed"
    assert _waits(new), "the newer question still waits"

    to_new = ["rr", "answer", "--in-reply-to", new.id, "--to-version", "1", "Use the third."]
    answered = runner.invoke(cli, to_new)
    assert answered.exit_code == 0, answered.output
    assert "it waits no more" in answered.output
    assert not _waits(new)


def test_an_answer_to_a_question_that_nothing_replaced_ends_it(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _a_person_at_the_shell(monkeypatch)
    question = _question()
    to_it = ["rr", "answer", "--in-reply-to", question.id, "--to-version", "1", "Use it."]
    answered = runner.invoke(cli, to_it)
    assert answered.exit_code == 0, answered.output
    assert "answer kept under: Use the second host? · it waits no more · " in answered.output
    assert "replaced" not in answered.output
    assert not _waits(question)


def test_pending_show_of_a_replaced_question_points_at_the_newer_one(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import program as prog

    cli = _a_person_at_the_shell(monkeypatch)
    old = _question()
    middle = rr_write.ask(
        "Dev A", "Use the third host?", ends_with="answer", replaces=old.id, session_ref=ASKER
    )
    new = rr_write.ask(
        "Dev A", "Use the fourth host?", ends_with="answer", replaces=middle.id, session_ref=ASKER
    )
    shown = runner.invoke(cli, ["pending", "show", str(old.seq)])
    assert shown.exit_code != 0
    assert f"--in-reply-to {old.id}" not in shown.output, "no way to a question that is gone"
    assert f"{prog.word()} pending show {new.seq}" in shown.output, "the newest one, not the middle"
    assert f"pending show {middle.seq}" not in shown.output


def _as(monkeypatch: pytest.MonkeyPatch, *, person: bool) -> None:
    """A terminal both ways: the person's, or an agent's (its mark) with no rlx session."""
    monkeypatch.setattr(pending, "in_a_terminal", lambda: True)
    monkeypatch.setattr(pending, "in_agent_session", lambda: not person)


def test_every_rr_write_with_an_agents_mark_and_no_session_is_the_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rule for every write: 'me posting shows up as me, my agent posting shows up as the
    agent'. The rail and rlx pending say an agent asked, never 'you'."""
    _agent()
    with store_session() as store:
        store.onboard_project(team_project(Path.cwd()), explicit=True)
    _as(monkeypatch, person=False)
    asked = rr_write.ask("team", "Why is the retry red?", ends_with="answer")
    result = rr_write.done("The retry host is back.")
    noted = rr_write.note("The old cache is gone.")
    assert [asked.actor, result.actor, noted.actor] == ["agent", "agent", "agent"]
    assert [asked.session_id, result.session_id, noted.session_id] == [None, None, None]
    assert pending.find_waiting(str(asked.seq)).asker == pending.NO_NAME
    need = _rail_need(asked)
    assert need is not None and need.by == pending.NO_NAME


def test_an_agents_lines_with_no_session_are_never_the_persons_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _agent()
    _as(monkeypatch, person=True)
    theirs = rr_write.ask("team", "Why is the retry red?", ends_with="answer")
    their_result = rr_write.done("The retry host is back.")
    assert theirs.actor is None and their_result.actor is None

    _as(monkeypatch, person=False)
    same_words = rr_write.ask("team", "Why is the retry red?", ends_with="answer")
    assert same_words.id != theirs.id, "the agent's question is its own, not the person's"
    rr_write.ask("team", "Why is the build red?", ends_with="answer", replaces=theirs.id)
    assert _waits(theirs), "an agent's line does not replace the person's question"
    agents_result = rr_write.done("The retry host is down again.")
    assert (agents_result.meta or {}).get("replaces") != their_result.id


def test_an_agent_with_a_seat_keeps_its_name_with_its_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    project = team_project(Path.cwd())
    now = datetime.now(tz=UTC)
    with store_session() as store:
        store.onboard_project(project, explicit=True)
        store.upsert_session(
            TeamSession(
                id=ASKER,
                project_id=project.id,
                label="design-coder",
                started_at=now,
                last_seen_at=now,
            )
        )
    _as(monkeypatch, person=False)
    asked = rr_write.ask("Dev A", "Use the second host?", ends_with="answer", session_ref=ASKER)
    assert asked.actor == "agent" and asked.session_id == ASKER
    assert pending.find_waiting(str(asked.seq)).asker == "design-coder"
    need = _rail_need(asked)
    assert need is not None and need.by == "design-coder" and need.to == "design-coder"


def test_pending_show_names_an_agents_terminal_only_where_an_agent_asked(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = _a_person_at_the_shell(monkeypatch)
    _agent()
    own = rr_write.ask("team", "Why is the retry red?", ends_with="answer")
    shown = runner.invoke(cli, ["pending", "show", str(own.seq)])
    assert shown.exit_code == 0, shown.output
    assert "agent's terminal" not in shown.stdout, "no agent is behind the person's own question"
    assert "To answer and end it: " in shown.stdout

    _as(monkeypatch, person=False)
    agents = rr_write.ask("team", "Why is the build red?", ends_with="answer")
    _as(monkeypatch, person=True)
    shown = runner.invoke(cli, ["pending", "show", str(agents.seq)])
    assert shown.exit_code == 0, shown.output
    assert "To answer: in its agent's terminal" in shown.stdout


_REFUSED_INPUT = {
    "ask": ["rr", "ask", "Nobody Known", "Use the second host?", "--ends-with", "answer"],
    "answer": ["rr", "answer", " ", "--in-reply-to", "evt_none", "--to-version", "1"],
    "note": ["rr", "note", "Dev A may like the new guide."],
    "done": ["rr", "done", "One line that is longer than eighty letters " + "and longer " * 5],
}
"""The writer's own refusal of each command, before any board is read."""

_IN_A_FOLDER_NOT_ADDED = {
    "ask": ["rr", "ask", "team", "Use the second host?", "--ends-with", "answer"],
    "answer": ["rr", "answer", "Use it.", "--in-reply-to", "evt_none", "--to-version", "1"],
    "note": ["rr", "note", "The yard is swept."],
    "done": ["rr", "done", "The guide is live."],
}
"""A write that is right, in a folder that rlx has not added."""


@pytest.mark.parametrize("command", ["ask", "answer", "note", "done"])
@pytest.mark.parametrize("refused", ["input", "folder"])
def test_every_refusal_of_the_writer_leaves_with_one(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch, command: str, refused: str
) -> None:
    """Each of the eight places where the writer refuses leaves with 1, as rlx note and rlx
    pending do; 2 is the parser's alone, and the whole-tree sweep reads it so."""
    argv = list((_REFUSED_INPUT if refused == "input" else _IN_A_FOLDER_NOT_ADDED)[command])
    if command == "answer" and refused == "folder":  # an answer reaches the write only for a
        _agent()  # real question that it may answer; the folder is refused at the write
        asked = rr_write.ask(
            "team", "Use the second host?", ends_with="answer", agent_may=True, session_ref=ASKER
        )
        argv[argv.index("evt_none")] = asked.id
    before = _events()
    monkeypatch.setattr(project_service, "capture_on", lambda: False)
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")
    result = runner.invoke(app, argv)
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    if refused == "folder":
        assert "project onboard" in result.output
    assert _events() == before, "nothing is written"


def test_cli_refusals_write_nothing(runner: CliRunner) -> None:
    question = _question()
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")
    missing_who = runner.invoke(app, ["rr", "ask", "May #42 go out?", "--ends-with", "answer"])
    assert missing_who.exit_code == 1, "the writer's refusal, as rlx note's"
    assert "Name a person or `team`" in missing_who.output
    missing_end = runner.invoke(app, ["rr", "ask", "Dev A", "May #42 go out?"])
    assert missing_end.exit_code == 1
    assert "--ends-with" in missing_end.output
    named = runner.invoke(app, ["rr", "note", "Dev A may like the new guide."])
    assert named.exit_code == 1
    assert "--fyi" in named.output
    unparsed = runner.invoke(app, ["rr", "answer", "Use it.", "--in-reply-to", question.id])
    assert unparsed.exit_code == 2, "click's own: its parser refused the line"
    assert _events() == [question]


def test_the_agent_start_pack_has_twelve_current_rules() -> None:
    assert len(rr_write.agent_start_lines()) == 12
    pack = "\n".join(rr_write.agent_start_lines())
    assert "--agent-may" in pack
    assert "--choice" in pack
    assert "Answer under the question" in pack
    assert "--in-reply-to q7 --to-version 1" in pack
    assert "needs_the_person means stop" in pack
    assert "the id and version stand in the question that reached you" in pack
    assert "belong to the person alone" in pack
    assert "Please merge draft 12: it is green." in pack
    assert "rlx adds a new line that names your earlier one" in pack
    assert "After ask, go on with other work" in pack
    assert "the person kept by rlx pending iam" in pack
    assert "Never answer without --agent-may" not in pack
    assert "what was decided and where" in pack
    assert len(rr_write.SIDEKICK_START_LINES) == 6
    assert "Never answer for the person" in rr_write.SIDEKICK_START_LINES[2]


def _a_question_on_the_rail() -> TeamEvent:
    """A seated agent asks the kept person, on the project of this folder, which the person
    added: one question that waits on the rail."""
    _agent()
    with store_session() as store:
        store.onboard_project(team_project(Path.cwd()), explicit=True)
    return rr_write.ask("Dev A", "Use the second host?", ends_with="answer", session_ref=ASKER)


def _end_from_outside(monkeypatch: pytest.MonkeyPatch, question: TeamEvent, how: str) -> None:
    """The person ends the question in another terminal: an allowed answer, or a close by its
    number. Nothing else is written."""
    _as(monkeypatch, person=True)
    if how == "answer":
        rr_write.answer(in_reply_to=question.id, to_version=1, text="Use the second host.")
    else:
        pending.close_waiting(str(question.seq))


@pytest.mark.parametrize("how", ["answer", "close"])
@pytest.mark.parametrize("door", ["f3", "shell"])
def test_the_rails_bar_says_at_its_next_read_that_a_question_ended(
    monkeypatch: pytest.MonkeyPatch, door: str, how: str
) -> None:
    """An open rail, in rlx (F3) or at the shell (rlx rr): a question waits; the person ends it
    from another terminal. At the next read the numbers change at once and the bar says that
    something came; the list waits for n, as the rail's rule is; after n the question is gone
    and the bar is quiet."""
    from typing import Any

    from aisquare.cli.rr import shell_ways
    from aisquare.cli.ui.rr import RailApp, RailScreen
    from aisquare.core import experimental
    from tests.test_ui_rr import _cols, _plain, _read, _run, _until
    from tests.test_ui_rr_f3 import _fleet

    question = _a_question_on_the_rail()
    monkeypatch.setenv(experimental.RR_ENV, "1")

    async def look(pilot: Any) -> None:
        if door == "f3":
            await pilot.press("f3")
            await _until(pilot, lambda: isinstance(pilot.app.screen, RailScreen))
            await _until(pilot, lambda: pilot.app.screen.model.read_at is not None)
        await pilot.pause()
        before = _plain(pilot.app)
        assert "◆1 for you" in before[0]
        assert any("Use the second host?" in row for row in _cols(before, 1))
        _end_from_outside(monkeypatch, question, how)
        await _read(pilot)
        rows = _plain(pilot.app)
        assert "◆0 for you" in rows[0], "the numbers at once"
        bar = " 1 ended  n " if how == "answer" else " 1 new · 1 ended  n "
        assert bar in _cols(rows, 1)[2], "the bar says what came and what ended"
        assert any("Use the second host?" in row for row in _cols(rows, 1)), "it waits for n"
        await pilot.press("n")
        await pilot.pause()
        rows = _plain(pilot.app)
        assert not any("Use the second host?" in row for row in _cols(rows, 1)[:6])
        assert any("Nothing waits for you here." in row for row in _cols(rows, 1))
        assert "new" not in _cols(rows, 1)[2] and "ended" not in _cols(rows, 1)[2], "quiet"

    if door == "f3":
        _run((100, 30), look, _fleet)
    else:
        _run((100, 30), look, lambda: RailApp(ways=shell_ways()))


def test_a_close_by_number_is_news_by_the_rule_not_by_its_note_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.cli.ui.rr import read_frame
    from aisquare.services.rr_local import LocalRailSource

    question = _a_question_on_the_rail()
    source = LocalRailSource()
    studio = source.studios()[0].id
    whole = source.changes(studio, None)
    _end_from_outside(monkeypatch, question, "close")
    news = source.changes(studio, (whole.store, whole.seq))
    assert question.id in news.removed
    frame = read_frame(source, studio, whole.seq)
    assert (frame.new, frame.ended) == (news.lines, 1), "what ended is counted by the rule"


def test_the_bar_is_quiet_after_n_when_another_studio_moved_in_the_same_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What ended is news for its own studio up to that studio's position, not up to the
    newest line of any studio: else the bar would say '1 new' after n, for ever."""
    from aisquare.cli.ui.rr import RailModel, read_frame
    from aisquare.services.rr_local import LocalRailSource
    from tests.rr_scenes import line, project

    question = _a_question_on_the_rail()
    billing = project("billing")
    source = LocalRailSource()
    model = RailModel()
    model.take(read_frame(source, None, None, folder=str(Path.cwd())))
    shop = model.open_id
    assert shop == question.project_id
    _end_from_outside(monkeypatch, question, "answer")
    line(billing, "A line in billing")
    model.take(read_frame(source, model.open_id, model.since))
    assert (model.new, model.ended) == (0, 1), "the bar says that one ended"
    model.let_in()
    model.take(read_frame(source, model.open_id, model.since))
    assert (model.new, model.ended) == (0, 0), "after n the bar is quiet"


def test_an_answer_the_rule_does_not_allow_ends_nothing_on_the_rail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent's answer to the person's question: the writer refuses it, and a line of that
    kind stored any other way ends nothing: the rail counts no 'ended', the question waits."""
    from aisquare.cli.ui.rr import RailModel, read_frame
    from aisquare.services.rr_local import LocalRailSource
    from tests.rr_scenes import line

    question = _a_question_on_the_rail()
    source = LocalRailSource()
    model = RailModel()
    model.take(read_frame(source, None, None, folder=str(Path.cwd())))
    _agent(ANSWERER)
    _as(monkeypatch, person=False)
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(in_reply_to=question.id, to_version=1, text="Use it.", session_ref=ANSWERER)
    assert caught.value.code == "needs_the_person"
    meta = {"rr": 1, "reply_to": question.id, "to_version": 1, "status": "ok"}
    line(question.project_id, "Use it.", kind="answer", by=ANSWERER, meta=meta, actor="agent")
    model.take(read_frame(source, model.open_id, model.since))
    assert (model.new, model.ended) == (0, 0), "nothing ended, and an answer is no line"
    assert any(need.seq == question.seq for need in model.needs), "the question still waits"
    assert _waits(question)
