"""Who wrote a line, by the owner's pick: the INPUT side and the mark.

A line is the person's when its command reads from a terminal and carries no agent's mark,
whatever happens to its output (``pending.a_persons_line``). A write kept as an agent's only
because its command read from no terminal says so on the error stream. The acts that only the
person may do keep the strict test, a terminal both ways and no mark
(``pending.a_person_runs_this``), and refuse as before. Made-up people and words.

The test runner reads a terminal on the input side by default (tests/conftest.py), as a test
stands for the person typing; a test that means "no terminal" says so, as these do.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli import rr_write as rr_cli
from aisquare.cli.app import app as cli
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import TeamEvent, TeamSession
from aisquare.services import pending, rr_write

ASKER = "aaaa1111-0000-0000-0000-000000000000"
KEPT = "kept as an agent's line: the input of this command came from a pipe, a file or a script"

pytestmark = pytest.mark.usefixtures("project_capture")


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    pending.set_person("Dev A")
    project = team_project(work)
    with store_session() as store:
        store.onboard_project(project, explicit=True)
    return work


def _shell(monkeypatch: pytest.MonkeyPatch, *, reads: bool, writes: bool, mark: bool) -> None:
    """The command's terminal: on its input (``reads``), on its output (``writes``), and
    whether it carries an agent's mark."""
    monkeypatch.setattr(pending, "reads_a_terminal", lambda: reads, raising=False)
    monkeypatch.setattr(pending, "in_a_terminal", lambda: reads and writes)
    monkeypatch.setattr(pending, "in_agent_session", lambda: mark)


def _seat() -> None:
    project = team_project(Path.cwd())
    from datetime import UTC, datetime

    now = datetime.now(tz=UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=ASKER, project_id=project.id, started_at=now, last_seen_at=now)
        )


def _lines(kind: str) -> list[TeamEvent]:
    with store_session() as store:
        project_id = team_project(Path.cwd()).id
        return [e for e in store.filtered_events(project_id, limit=200) if e.kind == kind]


def _rr_app() -> typer.Typer:
    app = typer.Typer()
    group = typer.Typer()
    rr_cli.register(group)
    app.add_typer(group, name="rr")
    return app


# --- the kind of a line: the input side and the mark --------------------------------------


def test_a_persons_rr_write_with_its_output_in_a_pipe_is_the_persons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _shell(monkeypatch, reads=True, writes=False, mark=False)
    asked = rr_write.ask("team", "Which van goes first?", ends_with="answer", agent_may=True)
    answered = rr_write.answer(in_reply_to=asked.id, to_version=1, text="The red one.")
    noted = rr_write.note("The yard is swept.")
    result = rr_write.done("The red van is loaded.")
    assert [e.actor for e in (asked, answered, noted, result)] == [None, None, None, None]
    assert pending.ends_its_question(answered, asked), "the person's answer ends it"


def test_a_write_that_reads_no_terminal_is_an_agents_and_says_so(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell(monkeypatch, reads=False, writes=True, mark=False)
    asked = runner.invoke(_rr_app(), ["rr", "ask", "team", "Which van?", "--ends-with", "answer"])
    assert asked.exit_code == 0, asked.output
    assert KEPT in asked.stderr and KEPT not in asked.stdout
    noted = runner.invoke(cli, ["note", "Dev A, the van is loaded."])
    assert noted.exit_code == 0, noted.output
    assert KEPT in noted.stderr and KEPT not in noted.stdout
    assert [e.actor for e in _lines("question")] == ["agent"]
    assert [e.actor for e in _lines("note")] == ["agent"]


def test_an_agents_mark_wins_over_a_terminal(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell(monkeypatch, reads=True, writes=True, mark=True)
    noted = runner.invoke(cli, ["note", "Dev A, the van is loaded."])
    assert noted.exit_code == 0, noted.output
    assert [e.actor for e in _lines("note")] == ["agent"]
    assert KEPT not in noted.stderr, "the mark is the agent's own: nothing more to say"


def test_quiet_takes_the_line_away(runner: CliRunner, monkeypatch: pytest.MonkeyPatch) -> None:
    _shell(monkeypatch, reads=False, writes=True, mark=False)
    noted = runner.invoke(cli, ["--quiet", "note", "Dev A, the van is loaded."])
    assert noted.exit_code == 0, noted.output
    assert KEPT not in noted.stderr
    assert [e.actor for e in _lines("note")] == ["agent"], "still kept as an agent's"


def test_json_stays_one_object_with_the_kind_in_it(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell(monkeypatch, reads=False, writes=False, mark=False)
    noted = runner.invoke(cli, ["--json", "note", "Dev A, the van is loaded."])
    assert noted.exit_code == 0, noted.output
    assert json.loads(noted.stdout)["writer"] == "agent"
    asked = runner.invoke(
        _rr_app(), ["rr", "ask", "team", "Which van?", "--ends-with", "answer"], obj=None
    )
    assert asked.exit_code == 0, asked.output
    from aisquare.core.state import get_state

    get_state().json_output = True
    again = runner.invoke(_rr_app(), ["rr", "note", "The yard is swept."])
    assert again.exit_code == 0, again.output
    assert json.loads(again.stdout)["actor"] == "agent"
    assert KEPT in noted.stderr and KEPT in again.stderr


# --- the acts keep the strict test ----------------------------------------------------------


def test_an_answer_only_a_person_may_give_keeps_the_strict_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seat()
    asked = rr_write.ask("Dev A", "Use the second host?", ends_with="answer", session_ref=ASKER)
    _shell(monkeypatch, reads=True, writes=False, mark=False)
    with pytest.raises(rr_write.WriteRefused) as caught:
        rr_write.answer(in_reply_to=asked.id, to_version=1, text="Use it.")
    assert caught.value.code == "needs_the_person", "output in a pipe: no act"
    _shell(monkeypatch, reads=True, writes=True, mark=False)
    kept = rr_write.answer(in_reply_to=asked.id, to_version=1, text="Use it.")
    assert kept.actor is None and pending.ends_its_question(kept, asked)


def test_close_mine_and_iam_keep_the_strict_test(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli import pending as pending_cli

    monkeypatch.setattr(pending_cli, "_interactive", lambda: False)  # output in a pipe
    monkeypatch.setattr(pending_cli, "_in_agent_session", lambda: False)
    monkeypatch.setattr(pending, "reads_a_terminal", lambda: True, raising=False)
    for args in (["pending", "iam", "Dev B"], ["pending", "close", "1"], ["pending", "mine", "1"]):
        refused = runner.invoke(cli, args)
        assert refused.exit_code != 0, args
        assert "person's act" in refused.output, args
    assert pending.get_person() == "Dev A", "nothing written"


def test_the_same_words_piped_and_at_a_terminal_are_one_writers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _shell(monkeypatch, reads=True, writes=True, mark=False)
    first = rr_write.ask("team", "Which van goes first?", ends_with="answer")
    _shell(monkeypatch, reads=True, writes=False, mark=False)
    again = rr_write.ask("team", "Which van goes first?", ends_with="answer")
    assert again.id == first.id, "the person, both times: one question"


# --- the test runner's default, guarded -----------------------------------------------------


def test_the_runner_reads_a_terminal_on_the_input_side_only(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """tests/conftest.py gives the input side as a terminal by default, and nothing more: the
    strict test of an act has no default. With the default turned off, a plain note with no
    mark is an agent's: nobody removes or widens the default unseen."""
    assert pending.reads_a_terminal() is True
    assert pending.a_person_runs_this() is False, "the acts get no default"
    monkeypatch.setattr(pending, "in_agent_session", lambda: False)
    monkeypatch.setattr(pending, "reads_a_terminal", lambda: False)
    noted = runner.invoke(cli, ["note", "Dev A, the van is loaded."])
    assert noted.exit_code == 0, noted.output
    assert [e.actor for e in _lines("note")] == ["agent"]
