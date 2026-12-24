"""SL1: an agent idle for a day still acts on the board as itself (0.10.6).

A launch's link to its session (``launch-session:<launch id>``, written by
``core.agent_sessions.bind_launch_session``) is dropped once it is a day old and its session
has not been seen for a day (``store.expire_native_launches``, run at any agent's session
start). Codex's and Kimi Code's hooks bound it again at their next hook; Claude Code's only
at a session start, so a Claude Code agent woken by a prompt after a day idle was refused its
own ``--as`` ("none yet: its first hook has not run"). reviewer-fu5 found it after the team
sat idle 36 hours (board 14362).

Now every agent's next hook from the launch's own process binds it again: for Claude Code,
the process whose pid the launch ran as (``agent_sessions.own_process``). A hook from any
other process, an agent one of its tools started, binds nothing, as before, so one agent
still cannot act as another's session. Each agent's hooks are its recorded payloads
(``tests/fixtures/agent_events``), through ``agent_events.handle`` as ``rlx hook`` runs them.

The second shape (reviewer-gs1, board 14452): after ``fleet restart`` an agent was refused its
own ``--as`` until a hook of the new launch had bound it. While none has, a fleet agent's own
session is the one its launch record names (``team._recorded_sessions``, ``core.launch_seal``):
the one its restart resumed, never the one a fresh hand-over takes over from. Only while its
row is live: what is left running of an agent that ended or was replaced acts as none.
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import launch_seal
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.orchestrator import team_project
from aisquare.core.spawn import LAUNCH_PID_ENV
from aisquare.core.store import SqliteStore, store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo, TeamSession, TeamTask
from aisquare.services import agent_events, store_broker
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_codex_account_switch as switch_suite
from tests import test_codex_fleet_parity as codex_suite
from tests import test_fleet_service as fleet_suite
from tests.test_an_agent_acts_on_the_board_only_as_itself import _error, _run, _said
from tests.test_codex_fleet_parity import THREAD_ONE, Codex, _rollout
from tests.test_fleet_service import FakeTmux, _board_session, _coder, _with_transcript
from tests.test_store_broker import LAUNCH, MINE, THEIRS, work  # noqa: F401 - the fixture

# The fleet suites' fixtures, bound here so pytest finds them for this module's tests.
tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
codex_on_path = switch_suite.codex_on_path
codex_agent = codex_suite.codex_agent

FIXTURES = Path(__file__).parent / "fixtures" / "agent_events"
AGENTS = ("claude-code", "codex", "kimi")
OWN = "cccc3333-0000-0000-0000-000000000000"
"""The native id of the launch's own session."""
NESTED = "dddd4444-0000-0000-0000-000000000000"
"""The native id of a session an agent one of the launch's tools started runs."""
SECOND = "eeee5555-0000-0000-0000-000000000000"
"""The native id of a second session in the launch's own process."""
LAUNCH_PID = "4242"
"""The pid the launch ran as (``LAUNCH_PID_ENV``), which Claude Code hands its own hooks."""
NESTED_MARK = {
    "claude-code": ("CLAUDE_PID", "5151"),
    "codex": ("CODEX_THREAD_ID", "a-tools-thread"),
    "kimi": ("KIMI_CODE_SESSION_ID", "a-tools-session"),
}
"""What tells a nested agent's hook from the launch's own: Claude Code's pid not the launch's,
Codex's and Kimi Code's tool-shell variable set (``capabilities.pid_env``, ``tool_shell_env``)."""

_TURNS = count(1)


def _payload(agent: str, event: str, cwd: Path, native: str, **changes: Any) -> dict[str, Any]:
    events = json.loads((FIXTURES / f"{agent}.json").read_text(encoding="utf-8"))["events"]
    payload: dict[str, Any] = copy.deepcopy(events[event]["payload"])
    payload.update(cwd=str(cwd), session_id=native, **changes)
    if "turn_id" in payload:
        payload["turn_id"] = str(next(_TURNS))  # each prompt its own turn
    return payload


def _hook(agent: str, event: str, cwd: Path, home: Path, native: str, **changes: Any) -> str:
    """``event`` of ``agent``'s session ``native``, as its hook runs it; the board's id for it."""
    adapter = get_adapter(agent)
    agent_events.handle(adapter, _payload(agent, event, cwd, native, **changes), home)
    return agent_events.session_key(adapter, home, native)


def _from_the_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hooks from the launch's own process: Claude Code's own pid the launch's, no tool shell."""
    monkeypatch.setenv(LAUNCH_PID_ENV, LAUNCH_PID)
    monkeypatch.setenv("CLAUDE_PID", LAUNCH_PID)
    for variable, _ in NESTED_MARK.values():
        if variable != "CLAUDE_PID":
            monkeypatch.delenv(variable, raising=False)


def _from_a_tool(monkeypatch: pytest.MonkeyPatch, agent: str) -> None:
    """Hooks from an agent one of the launch's tools started."""
    _from_the_launch(monkeypatch)
    variable, value = NESTED_MARK[agent]
    monkeypatch.setenv(variable, value)


def _started(agent: str, work: Path, home: Path) -> str:  # noqa: F811
    """The launch's agent at work: its session start and a prompt; its own --as goes through."""
    key = _hook(agent, "SessionStart", work, home, OWN)
    _hook(agent, "UserPromptSubmit", work, home, OWN, prompt="start")
    assert _link() == key
    assert _error(_run("note", "at work", "--as", key)) is None
    return key


def _link() -> str | None:
    with store_session() as store:
        return store.get_meta(f"launch-session:{LAUNCH}")


def _a_day_idle(key: str) -> None:
    """The session unseen and its link untouched for two days, then the day-old links
    dropped, as the next session start of any agent drops them."""
    now = datetime.now(UTC)
    old = now - timedelta(days=2)
    with store_session() as store:
        assert isinstance(store, SqliteStore)
        session = store.get_session(key)
        assert session is not None
        store.upsert_session(session.model_copy(update={"last_seen_at": old}))
        store._conn.execute(
            "UPDATE team_meta SET updated_at = ? WHERE key GLOB 'launch-*'", (int(old.timestamp()),)
        )
        store._conn.commit()
        store.expire_native_launches((now - timedelta(days=1)).timestamp())
    assert _link() is None, "a day idle drops the link"


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_woken_after_a_day_idle_acts_as_itself_again(
    agent: str,
    work: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its link dropped after a day idle, the agent is refused its own --as, as reviewer-fu5
    was. Its next prompt from the launch's own process binds it again: its own --as goes
    through, and another session's is still refused."""
    home = tmp_path / "home"
    _from_the_launch(monkeypatch)
    key = _started(agent, work, home)
    _a_day_idle(key)
    assert _error(_run("note", "back", "--as", key)) == "not_your_session"

    _hook(agent, "UserPromptSubmit", work, home, OWN, prompt="you there?")

    assert _link() == key
    assert _error(_run("note", "back", "--as", key)) is None
    assert _error(_run("note", "as the other", "--as", THEIRS)) == "not_your_session"


@pytest.mark.parametrize("agent", AGENTS)
def test_a_nested_agents_hook_after_a_day_idle_binds_nothing(
    agent: str,
    work: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """While the link is gone, a prompt hook from an agent one of the launch's tools started
    binds nothing: its session is not the launch's. The launch's own next prompt binds the
    launch's own session, and the nested one is still refused."""
    home = tmp_path / "home"
    _from_the_launch(monkeypatch)
    key = _started(agent, work, home)
    _a_day_idle(key)

    _from_a_tool(monkeypatch, agent)
    nested = _hook(agent, "UserPromptSubmit", work, home, NESTED, prompt="a tool's agent")
    assert _link() is None, "a nested agent's hook binds nothing"
    assert _error(_run("note", "as the nested one", "--as", nested)) == "not_your_session"

    _from_the_launch(monkeypatch)
    _hook(agent, "UserPromptSubmit", work, home, OWN, prompt="you there?")
    assert _link() == key
    assert _error(_run("note", "as the nested one", "--as", nested)) == "not_your_session"


@pytest.mark.parametrize("agent", AGENTS)
def test_a_turns_end_after_a_day_idle_puts_the_link_back(
    agent: str,
    work: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not a prompt alone: an agent whose turn ran past the expiry has its link back by the
    turn's end."""
    home = tmp_path / "home"
    _from_the_launch(monkeypatch)
    key = _started(agent, work, home)
    _a_day_idle(key)

    _hook(agent, "Stop", work, home, OWN)

    assert _link() == key
    assert _error(_run("note", "done", "--as", key)) is None
    assert _error(_run("note", "as the other", "--as", THEIRS)) == "not_your_session"


def test_a_claude_code_sessions_end_after_a_day_idle_puts_no_link_back(
    work: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A session that is over is not the launch's to act as again."""
    home = tmp_path / "home"
    _from_the_launch(monkeypatch)
    key = _started("claude-code", work, home)
    _a_day_idle(key)

    _hook("claude-code", "SessionEnd", work, home, OWN)

    assert _link() is None
    assert _error(_run("note", "after the end", "--as", key)) == "not_your_session"


@pytest.mark.parametrize("agent", AGENTS)
def test_a_prompt_leaves_a_link_that_is_there_alone(
    agent: str,
    work: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A prompt puts back a missing link and moves none: a second session's, from the launch's
    own process, leaves the launch acting as the session it is linked to, not as the second."""
    home = tmp_path / "home"
    _from_the_launch(monkeypatch)
    key = _started(agent, work, home)

    second = _hook(agent, "UserPromptSubmit", work, home, SECOND, prompt="a second session")

    assert second != key and _link() == key
    assert _error(_run("note", "still at work", "--as", key)) is None
    assert _error(_run("note", "as the second", "--as", second)) == "not_your_session"


# --- a restarted agent whose first hook has not run (reviewer-gs1, board 14452) ----------------

ROW = "agt_the_restarted_one"
"""The fleet row the launch runs as (``AISQUARE_FLEET_AGENT``)."""


def _row(agent: str, work: Path, *, ended: bool = False) -> None:  # noqa: F811
    """The fleet row ``ROW``, live or ``ended``."""
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id=ROW,
                project_id=team_project(work).id,
                label="coder-1",
                role="coder",
                binary=agent,
                agent=agent,
                pane_id="%1",
                cwd=work,
                created_at=now,
                ended_at=now if ended else None,
                ended_by="stopped" if ended else None,
            )
        )


def _recorded(agent: str, work: Path, session: str | None) -> None:  # noqa: F811
    """``ROW``'s launch record, as its spawn writes it before the window opens: ``session`` the
    one it resumed, ``None`` for one whose id the agent's first hook brings."""
    facts = launch_seal.SessionFacts(id=session, agent=agent) if session is not None else None
    record = launch_seal.LaunchRecord(
        id=ROW,
        project_id=team_project(work).id,
        project_root=str(work),
        role="coder",
        agent=agent,
        binary=agent,
        cwd=str(work),
        spec=LaunchSpec(binary=agent),
        session=facts,
    )
    assert launch_seal.write(record) is None


def _unbound() -> None:
    """No hook of this launch has run: neither of its tokens is bound to a session."""
    with store_session() as store:
        store.delete_meta(f"launch-session:{LAUNCH}")
        assert store.get_meta(f"fleet-session:{ROW}") is None


@pytest.mark.parametrize("brokered", [False, True], ids=["its-shell", "its-broker"])
@pytest.mark.parametrize("agent", AGENTS)
def test_a_restarted_agent_acts_as_the_session_it_resumed_before_its_first_hook(
    agent: str,
    brokered: bool,
    work: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its launch record names the session it resumed: its own --as goes through, from its own
    shell and through a sandboxed agent's broker. Another session's is refused, and the refusal
    says which is its own."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", ROW)
    if brokered:
        monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    _row(agent, work)
    _recorded(agent, work, MINE)
    _unbound()

    assert _error(_run("note", "back", "--as", MINE[:8])) is None
    with store_session() as store:
        [note] = store.recent_events(team_project(work).id, limit=1)
    assert (note.text, note.session_id) == ("back", MINE)
    assert _error(_run("note", "as the other", "--as", THEIRS)) == "not_your_session"
    assert f"its own: {MINE[:8]}" in _said("note", "as the other", "--as", THEIRS)


def test_with_no_session_on_record_a_launch_before_its_first_hook_acts_as_none(
    work: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No row, a row with no record, and a record that names no session yet (a fresh Codex or
    Kimi Code agent's): nothing says whose the launch is, so it acts as no session."""
    _unbound()
    assert _error(_run("note", "hand launch", "--as", MINE)) == "not_your_session"
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", ROW)
    assert _error(_run("note", "no row", "--as", MINE)) == "not_your_session"
    _row("codex", work)
    assert _error(_run("note", "no record", "--as", MINE)) == "not_your_session"
    _recorded("codex", work, None)
    assert _error(_run("note", "no session yet", "--as", MINE)) == "not_your_session"


@pytest.mark.parametrize("brokered", [False, True], ids=["its-shell", "its-broker"])
@pytest.mark.parametrize("agent", AGENTS)
def test_a_record_speaks_only_while_its_row_is_live(
    agent: str,
    brokered: bool,
    work: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record outlives the row. With no row, and once the row has ended, it names nobody's
    session: what is left running of that launch acts as none. While the row is live it does."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", ROW)
    if brokered:
        monkeypatch.setenv(store_broker.CALLER_ENV, "1")
    _recorded(agent, work, MINE)
    _unbound()
    assert _error(_run("note", "no row", "--as", MINE)) == "not_your_session"
    _row(agent, work)
    assert _error(_run("note", "live", "--as", MINE)) is None
    _row(agent, work, ended=True)
    assert _error(_run("note", "ended", "--as", MINE)) == "not_your_session"


def test_a_session_a_hook_bound_wins_over_the_one_on_record(
    work: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record is asked only while nothing is bound: the launch acts as the session its own
    hook bound (a /clear's), and no longer as the one it was started on."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", ROW)
    _row("claude-code", work)
    _recorded("claude-code", work, THEIRS)
    assert _error(_run("note", "the bound one", "--as", MINE)) is None
    assert _error(_run("note", "the one on record", "--as", THEIRS)) == "not_your_session"


def _in_the_window_of(agent: FleetAgent, monkeypatch: pytest.MonkeyPatch) -> None:
    """Commands from the tools of the agent in ``agent``'s new window, before any hook of it:
    its row's id and a launch id of its own, as ``rlx launch`` gives it."""
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", agent.id)
    monkeypatch.setenv("AISQUARE_LAUNCH_ID", f"launch-of-{agent.id}")
    monkeypatch.chdir(agent.cwd)


def _recorded_session(agent: FleetAgent) -> str | None:
    record = launch_seal.read(agent.id)
    assert isinstance(record, launch_seal.LaunchRecord), record
    return record.session.id if record.session is not None else None


def _its_links_lapse(agent: FleetAgent) -> None:
    """``agent``'s own links to its session gone, as a day idle drops them."""
    with store_session() as store:
        store.delete_meta(f"fleet-session:{agent.id}")
        store.delete_meta(f"launch-session:launch-of-{agent.id}")


def _still_acts_as(agent: FleetAgent, session: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """While its row is live, a command from ``agent``'s window acts as ``session`` by its
    record alone: what a refusal after the hand-over is told apart from."""
    with monkeypatch.context() as window:
        _in_the_window_of(agent, window)
        assert _error(_run("note", "still at work", "--as", session)) is None


def _other_session(where: ProjectInfo) -> str:
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(id=THEIRS, project_id=where.id, started_at=now, last_seen_at=now)
        )
    return THEIRS


def _claim(task_id: str) -> tuple[str, str | None]:
    with store_session() as store:
        task = store.get_task(task_id)
    assert task is not None
    return task.status, task.claimed_by


def test_a_restarted_claude_code_agent_works_the_board_before_its_first_hook(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through ``fleet restart``, as reviewer-gs1 was: it resumes its session, and posts and
    claims as it before any hook of the new launch; still not as another."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    agent = _coder(project)
    _board_session(agent, "waiting")
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    other = _other_session(project)
    task, _ = team_service.add_task("after the restart", cwd=project.root)

    receipt = fleet_service.restart(project, agent.label)

    assert receipt.resumed and agent.session_id is not None
    _in_the_window_of(receipt.started, monkeypatch)
    assert _error(_run("note", "back", "--as", agent.session_id)) is None
    assert _error(_run("task", "claim", task.id, "--as", agent.session_id)) is None
    assert _claim(task.id) == ("doing", agent.session_id)
    assert _error(_run("note", "as the other", "--as", other)) == "not_your_session"

    _hook("claude-code", "SessionStart", agent.cwd, tmp_path, agent.session_id, source="resume")
    assert _claim(task.id) == ("doing", agent.session_id), "its first hook keeps the claim"
    assert _error(_run("note", "at work", "--as", agent.session_id)) is None


def test_a_restarted_codex_agent_posts_before_its_first_hook(
    codex_agent: tuple[Codex, TeamTask],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Codex's session, resumed by its thread's own id, is on the new row's record too."""
    codex, _ = codex_agent
    _rollout(codex, THREAD_ONE)
    codex.start(THREAD_ONE)
    own = codex.board_id(THREAD_ONE)
    other = _other_session(codex.project)

    receipt = fleet_service.restart(codex.project, codex.agent.label)

    assert receipt.resumed
    _in_the_window_of(receipt.started, monkeypatch)
    assert _error(_run("note", "back", "--as", own)) is None
    assert _error(_run("note", "as the other", "--as", other)) == "not_your_session"


def test_a_fresh_hand_over_never_acts_as_the_session_it_takes_over_from(
    codex_agent: tuple[Codex, TeamTask],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A replacement that starts new has its predecessor's session in its row's column until
    its own first hook (its claims move with it), but that session is another agent process's:
    its record names none, so it acts as none. Nor does what is left of the one it replaced."""
    codex, _ = codex_agent
    codex.start(THREAD_ONE)
    before = codex.board_id(THREAD_ONE)
    _its_links_lapse(codex.agent)
    _still_acts_as(codex.agent, before, monkeypatch)

    receipt = fleet_service.restart(codex.project, codex.agent.label, fresh=True)

    assert not receipt.resumed and receipt.started.session_id == before, "the row's column"
    _in_the_window_of(receipt.started, monkeypatch)
    assert _error(_run("note", "as the one before", "--as", before)) == "not_your_session"
    _in_the_window_of(codex.agent, monkeypatch)
    assert _recorded_session(codex.agent) == before, "its record outlives its row"
    assert _error(_run("note", "left over", "--as", before)) == "not_your_session"


def test_a_fresh_claude_code_hand_over_acts_as_its_own_new_session_only(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """rlx gives a fresh Claude Code agent its session id, so its record names one from the
    start: the new one, never its predecessor's. It takes over the claim, and what is left
    running of the agent it replaced acts as neither."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    agent = _coder(project)
    _board_session(agent, "waiting")
    before = agent.session_id
    assert before is not None
    task, _ = team_service.add_task("across the hand-over", cwd=project.root)
    team_service.claim_task(task.id, session_ref=before)
    _its_links_lapse(agent)
    _still_acts_as(agent, before, monkeypatch)

    receipt = fleet_service.restart(project, agent.label, fresh=True)

    new = receipt.started.session_id
    assert not receipt.resumed and new is not None and new != before
    assert _recorded_session(receipt.started) == new
    assert _claim(task.id) == ("doing", new)
    _in_the_window_of(receipt.started, monkeypatch)
    assert _error(_run("note", "as the one before", "--as", before)) == "not_your_session"
    assert f"its own: {new[:8]}" in _said("note", "as the one before", "--as", before)
    _hook("claude-code", "SessionStart", agent.cwd, tmp_path, new)
    assert _error(_run("note", "as itself", "--as", new)) is None

    _in_the_window_of(agent, monkeypatch)
    assert _recorded_session(agent) == before, "its record outlives its row"
    assert _error(_run("note", "left over", "--as", before)) == "not_your_session"
    assert _error(_run("task", "release", task.id, "--as", new)) == "not_your_session"
    assert _claim(task.id) == ("doing", new)
