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

from aisquare.cli import accounts as accounts_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core.spawn import AGENT_TREE_ENV, LAUNCH_PID_ENV
from aisquare.core.store import store_session
from aisquare.models import TeamTask
from aisquare.services import store_broker, team
from tests.test_claude_accounts import _installed
from tests.test_store_broker import LAUNCH, MINE, THEIRS, work  # noqa: F401 - the fixture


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


# --- round 2 (the #113 reopen, #31665): rlx's MCP server, and the cases a knock-out survived --


def test_rlxs_mcp_server_for_an_agents_launch_names_only_its_own_boards_tasks(
    boards: tuple[str, TeamTask, TeamTask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1: the server bound a board only for an agent that sandboxes its tools, and an approved
    ``task_update`` on another board's task closed it. Bound for every agent rlx launched, its
    own board's task goes through, as its launch's own session (no tool takes another); a
    person's client, with no launch, reaches any as ever."""
    pytest.importorskip("mcp", reason="the [serve] extra is not installed")
    from mcp.server.mcpserver.exceptions import ToolError

    from aisquare.services import mcp_server

    _, own, foreign = boards
    for action in ("done", "review", "release", "drop"):
        with pytest.raises(ToolError, match=rf"^error: task {foreign.id} is on another board"):
            mcp_server.task_update(foreign.id, action)
    assert (_task(foreign.id).status, _task(foreign.id).claimed_by) == ("todo", None)
    mcp_server.task_update(str(own.number), "review", note="how to verify")
    assert _task(own.id).status == "review"
    mcp_server.note_add("on it")  # its tools take no session: each acts as its launch's own
    with store_session() as store:
        written = store.recent_events(own.project_id, limit=10)
    assert {e.session_id for e in written if e.kind not in ("activate", "task_added")} == {MINE}

    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    monkeypatch.delenv("AISQUARE_AGENT_TREE", raising=False)
    mcp_server.task_update(foreign.id, "done")
    assert _task(foreign.id).status == "done"


def test_team_and_brief_commands_of_an_agent_act_only_as_itself(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    """F2: ``team``, ``brief`` and ``standby`` are scoped too
    (``cli.app.LAUNCH_SCOPED_COMMANDS``)."""
    board, _, _ = boards
    before = _events(board)
    assert _error(_run("team", "focus", "the release", "--as", THEIRS)) == "not_your_session"
    for named in (("team", "standby"), ("standby",)):  # by its short name too (RX1)
        assert _error(_run(*named, "--as", THEIRS)) == "not_your_session", named
    refused = _run("brief", "create", "a brief", "--requirement", "it works", "--as", THEIRS)
    assert refused.exit_code != 0 and "not this agent's own session" in _said(
        "brief", "create", "a brief", "--requirement", "it works", "--as", THEIRS
    )
    assert _events(board) == before, "nothing stored"
    assert _error(_run("team", "focus", "the release", "--as", MINE)) is None


def test_an_agent_whose_board_is_not_known_yet_names_no_task(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    """F2: no session of its launch on a board and no fleet row: it names no task, its own
    board's included, and says why."""
    _, own, _ = boards
    with store_session() as store:
        store.delete_meta(f"launch-session:{LAUNCH}")
    verb = ("task", "done", own.id)
    assert _error(_run(*verb)) == "out_of_scope"
    assert f"task {own.id}: this agent's own board is not known yet" in _said(*verb)
    assert _task(own.id).status == "todo"


def test_a_launch_told_by_its_tree_alone_is_scoped(
    boards: tuple[str, TeamTask, TeamTask],
    monkeypatch: pytest.MonkeyPatch,
    work: Path,  # noqa: F811
) -> None:
    """F2: an environment that kept the launch's tree but lost its launch id is an agent's still
    (``store_broker.agent_tree``): it acts as no session, and names no task."""
    _, own, foreign = boards
    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    monkeypatch.setenv("AISQUARE_AGENT_TREE", str(work.resolve()))
    assert _error(_run("note", "as them", "--as", THEIRS)) == "not_your_session"
    assert _error(_run("note", "as me", "--as", MINE)) == "not_your_session", "no launch: none"
    for task in (own, foreign):
        assert _error(_run("task", "done", task.id)) == "out_of_scope"
    assert _task(own.id).status == _task(foreign.id).status == "todo"


# --- round 3 (#31670): the MCP server's two fail-closed branches, and its refusal's words ---


def _tool_error() -> type[Exception]:
    pytest.importorskip("mcp", reason="the [serve] extra is not installed")
    from mcp.server.mcpserver.exceptions import ToolError

    return ToolError


def test_rlxs_mcp_server_for_a_launch_whose_board_is_not_known_binds_its_own_directorys(
    boards: tuple[str, TeamTask, TeamTask],
) -> None:
    """KM2: no session of its launch on a board yet and no fleet row: the server binds the
    board of the directory it was started in, its agent's, which the agent cannot move. Another
    board's task is refused; this one's goes through."""
    tool_error = _tool_error()
    from aisquare.services import mcp_server

    _, own, foreign = boards
    with store_session() as store:
        store.delete_meta(f"launch-session:{LAUNCH}")
    assert team.launch_board() is None
    with pytest.raises(tool_error, match=rf"^error: task {foreign.id} is on another board"):
        mcp_server.task_update(foreign.id, "done")
    assert _task(foreign.id).status == "todo"
    mcp_server.task_update(str(own.number), "review", note="how to verify")
    assert _task(own.id).status == "review"


def test_rlxs_mcp_server_that_can_tell_no_board_names_no_task(
    boards: tuple[str, TeamTask, TeamTask], monkeypatch: pytest.MonkeyPatch
) -> None:
    """KM3: when the launch's board cannot be told (its store unreadable), the server binds
    none of them rather than leaving its tools unscoped: every task is another board's."""
    tool_error = _tool_error()
    from aisquare.services import mcp_server

    _, own, foreign = boards

    def unreadable() -> str | None:
        raise RuntimeError("the store cannot be read")

    monkeypatch.setattr(team, "launch_board", unreadable)
    for task in (foreign, own):
        with pytest.raises(tool_error, match=rf"^error: task {task.id} is on another board"):
            mcp_server.task_update(task.id, "done")
    assert _task(foreign.id).status == _task(own.id).status == "todo"


def test_rlxs_mcp_server_started_in_another_boards_checkout_writes_only_its_launchs_board(
    boards: tuple[str, TeamTask, TeamTask], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The server of an agent with no sandbox, started in another board's checkout: its note is
    refused in an agent's words, not a sandbox's (N7), and that board gets nothing."""
    tool_error = _tool_error()
    from aisquare.services import mcp_server

    _, _, foreign = boards
    before = _events(foreign.project_id)
    monkeypatch.chdir(tmp_path / "other")
    with pytest.raises(tool_error) as refused:
        mcp_server.note_add("from the other checkout")
    said = str(refused.value)
    assert "is on another board than this agent's launch: an agent's command writes only" in said
    assert "sandbox" not in said
    assert _events(foreign.project_id) == before, "nothing stored"


# --- #824's review (K1R, board seq 8621), MAJOR 1: `rlx accounts run` ----------------------

OPENED = "dddd4444-0000-0000-0000-000000000000"
"""The session Claude Code starts in a window ``accounts run`` opened."""


def test_an_accounts_run_session_claims_notes_and_finishes_its_task_as_itself(
    boards: tuple[str, TeamTask, TeamTask],
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    work: Path,  # noqa: F811
) -> None:
    """``rlx accounts run <slot>`` (the c1/c2 replacement) names its agent its tree, which scopes
    its board commands as a launch's (``team.scope_to_launch``), and gave it no launch id: its
    hooks bound no session, so every ``--as`` and every task it named was refused, for good
    (``test_a_launch_told_by_its_tree_alone_is_scoped``). It gets a launch id of its own, a new
    one each run, which its first hook binds: its session claims, notes and finishes its own
    board's task as itself, ``--as`` left out or named, and still acts as no other session and
    names no other board's task."""
    board, own, foreign = boards
    _installed(monkeypatch)
    core.create_account()
    # A person's shell, with no launch of its own: none is inherited, and a fleet pane's would
    # be stripped all the same (`claude_accounts.session_env`).
    monkeypatch.delenv("AISQUARE_LAUNCH_ID")
    monkeypatch.delenv(AGENT_TREE_ENV, raising=False)
    runs: list[dict[str, str]] = []
    monkeypatch.setattr(accounts_cli, "_exec", lambda binary, argv, env: runs.append(env))
    for _ in range(2):
        opened = CliRunner().invoke(app, ["accounts", "run", "2"])
        assert opened.exit_code == 0, opened.output
    first, second = runs
    assert first.get("AISQUARE_LAUNCH_ID"), "a launch id of its own"
    assert first["AISQUARE_LAUNCH_ID"] not in (LAUNCH, second.get("AISQUARE_LAUNCH_ID"))
    assert store_broker.agent_tree(first) == (work.resolve(),), "its tree stays"

    # The session it starts runs with what its launch gave it, and its own hook binds it.
    for name in ("AISQUARE_LAUNCH_ID", AGENT_TREE_ENV, LAUNCH_PID_ENV):
        monkeypatch.setenv(name, first[name])
    payload = {"cwd": str(work), "session_id": OPENED, "source": "startup"}
    started = CliRunner().invoke(app, ["hook", "session-start"], input=json.dumps(payload))
    assert started.exit_code == 0, started.output

    for verb in (
        ["note", "starting"],
        ["note", "on it", "--as", OPENED[:8]],
        ["task", "claim", str(own.number)],
        ["task", "review", str(own.number), "--note", "how to verify", "--as", OPENED],
        ["task", "done", own.id],
    ):
        result = _run(*verb)
        assert _error(result) is None, (verb, result.output)
    assert _task(own.id).status == "done"
    with store_session() as store:
        written = [e for e in store.recent_events(board, limit=50) if e.session_id is not None]
    kinds = {e.kind for e in written if e.session_id == OPENED}
    assert {"note", "task_claimed", "task_review", "task_done"} <= kinds, kinds
    assert {e.session_id for e in written if e.kind not in ("activate", "task_added")} == {
        OPENED
    }, "every write its own session's, the --as left out too"

    # SEC3 stands: no other session's name, no other board's task.
    assert _error(_run("note", "as them", "--as", THEIRS)) == "not_your_session"
    assert _error(_run("task", "done", foreign.id)) == "out_of_scope"
    assert _task(foreign.id).status == "todo"
