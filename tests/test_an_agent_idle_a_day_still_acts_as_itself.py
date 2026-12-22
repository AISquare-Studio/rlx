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
"""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.spawn import LAUNCH_PID_ENV
from aisquare.core.store import SqliteStore, store_session
from aisquare.services import agent_events
from tests.test_an_agent_acts_on_the_board_only_as_itself import _error, _run
from tests.test_store_broker import LAUNCH, THEIRS, work  # noqa: F401 - the fixture

FIXTURES = Path(__file__).parent / "fixtures" / "agent_events"
AGENTS = ("claude-code", "codex", "kimi")
OWN = "cccc3333-0000-0000-0000-000000000000"
"""The native id of the launch's own session."""
NESTED = "dddd4444-0000-0000-0000-000000000000"
"""The native id of a session an agent one of the launch's tools started runs."""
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
