"""Whose a task or an agent is, in the lists a person reads (MM1): said with several managers,
and with one, each list as it always was."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers_add import _run, _starts_at_once, one
from tests.test_managers_fleet import (
    Pair,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_heard import _close_docs

__all__ = [
    "_starts_at_once",
    "claude_box",
    "claude_on_path",
    "one",
    "pair",
    "project",
    "repo",
    "tmux",
]

pytestmark = pytest.mark.usefixtures("claude_box")


def _tasks(pair: Pair) -> None:
    team_service.add_task("the parser", session_ref=pair.manager.session_id)
    team_service.add_task("the guide", session_ref=pair.docs.session_id)
    team_service.add_task("the shared page", cwd=pair.project.root)


def _said(pair: Pair, *command: str, who: FleetAgent | None = None) -> str:
    with pair.monkeypatch.context() as inside:
        if who is not None:
            inside.setenv("AISQUARE_FLEET_AGENT", who.id)
        inside.chdir(pair.project.root)
        result = CliRunner().invoke(app, list(command), env={"COLUMNS": "240"})
    assert result.exit_code == 0, result.output
    return result.output


def _line(said: str, word: str) -> str:
    return next(line for line in said.splitlines() if word in line)


def test_the_task_list_says_whose_each_is(pair: Pair) -> None:
    _tasks(pair)
    said = _said(pair, "task", "list")
    assert "MANAGER" in said
    for title, whose in (
        ("the parser", "manager"),
        ("the guide", "docs"),
        ("the shared page", "project board"),
    ):
        assert f" {whose} " in _line(said, title), said


@pytest.mark.parametrize("who", ["a person", "manager"])
def test_the_board_says_whose_each_task_and_agent_is(who: str, pair: Pair) -> None:
    _tasks(pair)
    said = _said(pair, "board", "--manager", "all", who=None if who == "a person" else pair.manager)
    for title, whose in (
        ("the parser", "manager"),
        ("the guide", "docs"),
        ("the shared page", "project board"),
    ):
        assert whose in _line(said, title).replace(title, ""), said
    assert "manager docs" in _line(said, "coder-2"), said
    assert "manager manager" in _line(said, "coder-1"), said


def test_a_task_shown_alone_says_whose_it_is(pair: Pair) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    said = _said(pair, "task", "show", task.id)
    assert _line(said, "manager").split() == ["manager", "docs"], said


@pytest.mark.parametrize("command", ["ls", "status"])
def test_the_fleets_list_says_whose_each_agent_is(command: str, pair: Pair) -> None:
    pair.start("coder", label="helper")
    said = _said(pair, "fleet", command)
    assert "for docs" in _line(said, "coder-2") and "for manager" in _line(said, "coder-1"), said
    assert "for no manager" in _line(said, "helper"), said
    own = [_line(said, "  manager "), _line(said, "  docs ")]
    assert not any(" for " in line for line in own), said


def _lists(project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, ref: str) -> str:
    commands = (("task", "list"), ("task", "show", ref), ("fleet", "ls"), ("board",))
    said = [_run(project, monkeypatch, *command) for command in commands]
    assert all(code == 0 for code, _ in said), said
    return "\n".join(text for _, text in said)


def _words_of_whose(said: str) -> list[str]:
    """What of ``said`` says whose something is."""
    board = " ".join(said.split("rlx board")[-1].split())
    found = [word for word in ("MANAGER", "for manager", "project board") if word in said]
    return found + ["manager manager"] * ("manager manager" in board)


def test_with_one_manager_no_list_says_it(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.spawn(project, "coder", worktree=False)
    task, _ = team_service.add_task("the parser", session_ref=one.session_id)
    said = _lists(project, monkeypatch, task.id)
    assert _words_of_whose(said) == [], said


def test_back_to_one_manager_the_lists_say_it_no_more(pair: Pair) -> None:
    task, _ = team_service.add_task("the parser", session_ref=pair.manager.session_id)
    _close_docs(pair)
    said = _lists(pair.project, pair.monkeypatch, task.id)
    assert _words_of_whose(said) == [], said
