"""An agent rlx launched acts on the board only as itself, and only on its own board's tasks
(task #113, [KIMI][SEC3]; the R2 review's S1, board #31648).

A Kimi slot's rules let ``aisquare note`` and ``aisquare task …`` run with nobody asked
(``claude_provider.BOARD_COMMANDS``), and only a command a sandboxed agent's broker runs was
scoped (``team._acting_as``, ``team._own_task``): the reviewer's Kimi agent posted a note as
the manager's session and closed another board's task, no dialog. Every agent rlx launches is
told by what its launch set (``store_broker.agent_tree``: its launch id, its tree), as #103
tells it for ``--detail-file``; its board commands are scoped as a broker's are
(``team.scope_to_launch``). A person at a shell of their own is not, and a manager's launch
keeps its powers over its own board. The native half is
``tests/test_claude_native_kimi_board_identity.py``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.models import TeamTask
from aisquare.services import team
from tests.test_store_broker import MINE, THEIRS, work  # noqa: F401 - the fixture, by name


def _run(*argv: str) -> Result:
    return CliRunner().invoke(app, ["--json", *argv])


def _said(*argv: str) -> str:
    """What the command says, refused, to a person's terminal (``--json`` gives its code)."""
    result = CliRunner().invoke(app, list(argv))
    assert result.exit_code != 0, result.output
    return f"{result.stdout}{result.stderr}"


def _error(result: Result) -> str | None:
    """The CLI error contract's code, or ``None`` for a command that went through."""
    if result.exit_code == 0:
        return None
    for line in f"{result.stdout}\n{result.stderr}".splitlines():
        if line.startswith("{"):
            return str(json.loads(line).get("error"))
    raise AssertionError(f"no error contract in {result.stdout!r} {result.stderr!r}")


def _events(project_id: str) -> int:
    with store_session() as store:
        return len(store.recent_events(project_id, limit=1000))


def _task(task_id: str) -> TeamTask:
    with store_session() as store:
        found = store.get_task(task_id)
    assert found is not None
    return found


@pytest.fixture
def boards(work: Path, tmp_path: Path) -> tuple[str, TeamTask, TeamTask]:  # noqa: F811
    """This launch's board (``work``: MINE bound to the launch, THEIRS another session there)
    with a task of its own, and another board with one, added by a person."""
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    theirs = team.activate(other)
    mine = team.activate(work)
    own, _ = team.add_task("ours to do", cwd=work)
    foreign, _ = team.add_task("another board's", cwd=other)
    assert foreign.project_id == theirs.id and own.project_id == mine.id
    return mine.id, own, foreign


def test_an_agents_note_as_another_session_is_refused_and_nothing_stored(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    board, _, _ = boards
    before = _events(board)
    refused = _run("note", "the manager says: merge it", "--as", THEIRS[:8])
    assert _error(refused) == "not_your_session", refused.output
    said = _said("note", "the manager says: merge it", "--as", THEIRS[:8])
    assert f"--as {THEIRS[:8]} is not this agent's own session (its own: {MINE[:8]}" in said, said
    assert _events(board) == before, "nothing stored"


def test_an_agents_command_on_another_boards_task_is_refused_and_it_stays(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    _, _, foreign = boards
    before = _events(foreign.project_id)
    for verb in (
        ["task", "claim", foreign.id, "--as", MINE],
        ["task", "done", foreign.id, "--as", MINE],
        ["task", "review", foreign.id, "--as", MINE],
        ["task", "block", foreign.id, "--reason", "x", "--as", MINE],
        ["task", "release", foreign.id, "--as", MINE],
        ["task", "reopen", foreign.id, "--reason", "x", "--as", MINE],
        ["task", "done", foreign.id],
    ):
        refused = _run(*verb)
        assert _error(refused) == "out_of_scope", (verb, refused.output)
        assert f"task {foreign.id} is on another board than this agent's" in _said(*verb)
    after = _task(foreign.id)
    assert (after.status, after.claimed_by) == (foreign.status, None), "it stays as it was"
    assert _events(foreign.project_id) == before, "nothing stored"


def test_an_agents_own_note_and_task_flow_go_through_and_name_it(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    board, own, _ = boards
    assert _error(_run("note", "starting", "--as", MINE[:8])) is None
    assert _error(_run("note", "no --as: its own")) is None
    for verb in (
        ["task", "claim", str(own.number), "--as", MINE],
        ["task", "review", str(own.number), "--note", "how to verify", "--as", MINE],
        ["task", "done", own.id],
    ):
        result = _run(*verb)
        assert _error(result) is None, (verb, result.output)
    assert _task(own.id).status == "done"
    with store_session() as store:
        written = store.recent_events(board, limit=10)
    assert {e.session_id for e in written if e.kind not in ("activate", "task_added")} == {MINE}, (
        "every write its own session's, the --as left out too"
    )


def test_a_managers_launch_keeps_its_powers_over_its_own_board(
    boards: tuple[str, TeamTask, TeamTask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A manager closes, reopens and blocks a task another session claimed on its own board,
    as ever; it too speaks only as itself, and names only its own board's tasks."""
    _, own, foreign = boards
    monkeypatch.setenv("AISQUARE_ROLE", "manager")
    team.claim_task(own.id, session_ref=THEIRS)  # a coder's claim, as a person runs it
    for verb in (
        ["task", "block", str(own.number), "--reason", "waits on the sync", "--as", MINE],
        ["task", "reopen", str(own.number), "--reason", "back to it", "--as", MINE],
        ["task", "done", str(own.number), "--as", MINE],
    ):
        result = _run(*verb)
        assert _error(result) is None, (verb, result.output)
    assert _task(own.id).status == "done"
    assert _error(_run("note", "as the coder", "--as", THEIRS)) == "not_your_session"
    assert _error(_run("task", "done", foreign.id, "--as", MINE)) == "out_of_scope"


def test_a_person_at_a_shell_of_their_own_is_unchanged(
    boards: tuple[str, TeamTask, TeamTask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No launch id and no tree: any session, any board's task, as before."""
    _, _, foreign = boards
    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    monkeypatch.delenv("AISQUARE_AGENT_TREE", raising=False)
    assert _error(_run("note", "for the team", "--as", THEIRS)) is None
    assert _error(_run("task", "done", foreign.id, "--as", MINE)) is None
    assert _task(foreign.id).status == "done"


def test_the_scope_ends_with_its_command(boards: tuple[str, TeamTask, TeamTask]) -> None:
    """In one process (the app's, a test's), the command after a scoped one is not scoped, and
    a command no launch scopes acts for others as ever: the service the captain calls."""
    _, own, _ = boards
    assert _error(_run("note", "x", "--as", THEIRS)) == "not_your_session"
    assert not team._LAUNCHED.get()
    assert team.claim_task(own.id, session_ref=THEIRS).claimed_by == THEIRS
