"""Who wrote a plain ``rlx note`` and a ``rlx fleet tell`` filed as a board note.

The rr writes already keep their writer's kind (``services.rr_write``). These two commands
are the board's released ones, and a line that no session wrote was read as the person's: an
agent's plain note, or its tell to a busy seat, stood on the rail as ``you: …``. The rule here
is the mark's half of rr's one rule, read only at the command that the writer typed
(``pending.in_agent_session``): with an agent's mark and no session, the line is the agent's.
A seated line, and the person's own, stay as they were. Made-up people and words.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import pending
from aisquare.services.rr_local import LocalRailSource
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_service import FakeTmux, _board_session

# The fleet suite's fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

TOLD = "Rebase onto main before you push."
SAID = "Dev A, the van is loaded."


@pytest.fixture(autouse=True)
def kept_person() -> None:
    pending.set_person("Dev A")


def _lines(project_id: str, kind: str = "note") -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.filtered_events(project_id, limit=100) if e.kind == kind]


def _rail_says(project_id: str) -> str:
    """The rail's newest line in no post, ``by: words``, as a person sees it."""
    source = LocalRailSource()
    return source.posts(project_id).last_unplaced


def _busy_coder(project: ProjectInfo) -> FleetAgent:
    """A coder at work: a tell to it is filed as a board note, never typed."""
    agent = fleet_service.spawn(project, "coder", worktree=False).agent
    _board_session(agent, "working")
    return agent


def _seat_of(agent: FleetAgent) -> str:
    assert agent.session_id is not None
    return agent.session_id


# --- the plain note -----------------------------------------------------------------------


def _note(runner: CliRunner, root: Path, *args: str) -> dict[str, object]:
    result = runner.invoke(app, ["--json", "note", SAID, *args], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    data: dict[str, object] = json.loads(result.stdout)
    return data


def test_an_agents_plain_note_with_no_session_is_the_agents(
    runner: CliRunner, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(project.root)
    monkeypatch.setenv("CLAUDECODE", "1")
    said = _note(runner, project.root)
    (line,) = _lines(project.id)
    assert (line.session_id, line.actor) == (None, "agent")
    assert said["writer"] == "agent", "--json names the kind of writer"
    assert _rail_says(project.id) == f"{pending.NO_NAME}: {SAID}", "never 'you'"
    assert pending.find_waiting(str(line.seq)).asker == pending.NO_NAME


def test_a_seated_agents_plain_note_keeps_its_seats_name(
    runner: CliRunner,
    project: ProjectInfo,
    tmux: FakeTmux,
    claude_on_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coder = _busy_coder(project)
    monkeypatch.chdir(project.root)
    monkeypatch.setenv("CLAUDECODE", "1")
    said = _note(runner, project.root, "--as", _seat_of(coder))
    (line,) = _lines(project.id)
    assert (line.session_id, line.actor) == (coder.session_id, None), "stored as today"
    assert said["writer"] == "agent"
    assert _rail_says(project.id) == f"{coder.label}: {SAID}"


@pytest.mark.parametrize("piped", [False, True])
def test_the_persons_own_plain_note_stays_the_persons(
    runner: CliRunner, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, piped: bool
) -> None:
    """No agent's mark: the person's, at a terminal or with its output in a pipe (CliRunner's
    output is no terminal), as today: no terminal test is added to the plain note."""
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(pending, "in_a_terminal", lambda: not piped)
    said = _note(runner, project.root)
    (line,) = _lines(project.id)
    assert (line.session_id, line.actor) == (None, None)
    assert said["writer"] == "person"
    assert _rail_says(project.id) == f"you: {SAID}"


# --- the fleet tell, filed as a board note --------------------------------------------------


def _tell(runner: CliRunner, project: ProjectInfo, *args: str) -> None:
    result = runner.invoke(
        app, ["fleet", "tell", "-P", project.id, "coder-1", TOLD, *args], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    assert "filed as board note" in " ".join(result.stdout.split()), result.output


def test_an_agents_tell_with_no_session_is_filed_as_the_agents(
    runner: CliRunner,
    project: ProjectInfo,
    tmux: FakeTmux,
    claude_on_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _busy_coder(project)
    monkeypatch.setenv("CLAUDECODE", "1")
    _tell(runner, project)
    (filed,) = [line for line in _lines(project.id) if line.text == TOLD]
    assert (filed.session_id, filed.actor) == (None, "agent")
    assert _rail_says(project.id) == f"{pending.NO_NAME}: {TOLD}", "never 'you'"


def test_a_seated_agents_tell_keeps_its_seats_name(
    runner: CliRunner,
    project: ProjectInfo,
    tmux: FakeTmux,
    claude_on_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _busy_coder(project)
    manager = fleet_service.spawn(project, "manager").agent
    _board_session(manager, "working")
    monkeypatch.setenv("CLAUDECODE", "1")
    _tell(runner, project, "--as", _seat_of(manager))
    (filed,) = [line for line in _lines(project.id) if line.text == TOLD]
    assert (filed.session_id, filed.actor) == (manager.session_id, None), "stored as today"
    assert _rail_says(project.id) == f"{manager.label}: {TOLD}"


def test_the_persons_own_tell_stays_the_persons(
    runner: CliRunner, project: ProjectInfo, tmux: FakeTmux, claude_on_path: Path
) -> None:
    _busy_coder(project)
    _tell(runner, project)
    (filed,) = [line for line in _lines(project.id) if line.text == TOLD]
    assert (filed.session_id, filed.actor) == (None, None)
    assert _rail_says(project.id) == f"you: {TOLD}"


def test_a_phone_tell_from_a_marked_server_process_stays_the_persons(
    project: ProjectInfo, tmux: FakeTmux, claude_on_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone's server calls ``fleet.tell`` as the person (``remote_actions``: sender
    None). A server started in an agent's shell carries that agent's mark; the person's tell
    must not turn into an agent's: the mark is read only at the command the writer typed."""
    _busy_coder(project)
    monkeypatch.setenv("CLAUDECODE", "1")
    told = fleet_service.tell(project, "coder-1", TOLD, sender=None)
    assert not told.delivered and "filed as board note" in told.how
    (filed,) = [line for line in _lines(project.id) if line.text == TOLD]
    assert (filed.session_id, filed.actor) == (None, None)
    assert _rail_says(project.id) == f"you: {TOLD}"
