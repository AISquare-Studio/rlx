"""Your week's agent keeps its agent: no hand-over, switch, restart, take-over or fork moves it
onto another agent type, by hand or automatically (``services.fleet``).

The page starts it on Claude Code held to two commands and one file by its launch's own
arguments, which are that agent's (``AgentAdapter.confined_args``), so it stays on that agent,
as the captain does: each way across is refused before anything is stopped. A restart on its
own agent keeps them.

Started here as the page starts it (``maker.start``), on the fleet's fake tmux, its account full
so the automatic hand-over looks across, onto Codex and onto Kimi Code (an account of each with
room, Kimi Code's enabled by the owner).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import launch_seal, paths
from aisquare.core.agent_adapters import get_adapter
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services.share import maker
from aisquare.services.share.card import CardChoices
from tests.share_weeks import week
from tests.test_adapter_contract import _moments, _written
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_hand_off_across_agents import _codex_slot, _ran, _ready_as
from tests.test_kimi_accounts_usage import _usages
from tests.test_kimi_cli_accounts import _enable, _Kimi, _route, kimi_on_path  # noqa: F401
from tests.test_kimi_cli_accounts import _slot as _kimi_cli_slot
from tests.test_usage_aware_accounts import _payload
from tests.test_usage_aware_accounts import _slot as _claude_account

REAL_START = maker._start

#: Each way an agent is moved onto another agent type, given where it is, its label, the agent
#: to move it onto and that agent's account.
ROUTES: dict[str, Callable[[ProjectInfo, str, str, int], object]] = {
    "the automatic hand-over": lambda where, label, _onto, _slot: fleet_service.switch(
        where, label, reason="5h limit", automatic=True
    ),
    "switch --agent": lambda where, label, onto, _slot: fleet_service.switch(
        where, label, to_agent=onto
    ),
    "switch --to its account": lambda where, label, _onto, slot: fleet_service.switch(
        where, label, to=str(slot)
    ),
    "a restart onto it": lambda where, label, onto, _slot: fleet_service.restart(
        where, label, fresh=True, to_agent=onto
    ),
    "a take-over": lambda where, label, onto, _slot: fleet_service.hand_off(
        where, label, mode="take_over", fresh=True, to_agent=onto
    ),
    "a fork": lambda where, label, onto, _slot: fleet_service.hand_off(
        where, label, mode="fork", fresh=True, to_agent=onto
    ),
}


@pytest.fixture
def held(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> FleetAgent:
    """Your week's agent as the page starts it, on a Claude Code account over the line, with a
    session its hooks recorded."""
    _claude_account("full@example.com", "tok-full", expires_in=timedelta(days=3650))
    monkeypatch.setattr(maker, "_start", REAL_START)
    agent = maker.start(week(), CardChoices()).agent
    assert agent.agent == "claude-code" and paths.in_your_week(Path(agent.cwd))
    _ran(agent, _written(_moments(get_adapter("claude-code"))["asked"], tmp_path / "t.jsonl"))
    return agent


def _another_agents_account(onto: str, request: pytest.FixtureRequest) -> int:
    """An account of ``onto`` with room, on its binary, the hand-over free to take it."""
    request.getfixturevalue(f"{onto}_on_path")
    monkeypatch: pytest.MonkeyPatch = request.getfixturevalue("monkeypatch")
    if onto == "codex":
        _route(monkeypatch, {"tok-full": _payload(97)}, _Kimi())
        return _codex_slot(10).slot
    account = _kimi_cli_slot("roomy")
    _enable(account)
    _route(
        monkeypatch,
        {"tok-full": _payload(97)},
        _Kimi({"kimi-test-access-roomy": _usages(0.1, month=0.2)}),
    )
    return account.slot


@pytest.mark.parametrize("onto", ["codex", "kimi"])
@pytest.mark.parametrize("route", list(ROUTES.values()), ids=list(ROUTES))
def test_no_way_across_moves_it_and_nothing_is_stopped(
    held: FleetAgent,
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    route: Callable[[ProjectInfo, str, str, int], object],
    onto: str,
) -> None:
    slot = _another_agents_account(onto, request)
    _ready_as(tmux, monkeypatch, onto)
    before = launch_seal.read(held.id)
    where = maker.project()

    with pytest.raises(fleet_service.FleetError, match="Your week's agent keeps its agent"):
        route(where, held.label, onto, slot)

    assert held.pane_id not in tmux.killed and len(tmux.spawned) == 1  # nothing stopped or new
    assert launch_seal.read(held.id) == before
    still = maker.at_work()
    assert still is not None and still.id == held.id and still.agent == "claude-code"


def _limits(command: list[str]) -> dict[str, Any]:
    """What holds it, as its launch command carries it."""
    return {
        "allowed": command[command.index("--allowedTools") + 1],
        "mode": command[command.index("--permission-mode") + 1],
        "mcp": "--strict-mcp-config" in command,
        "settings": command[command.index("--settings") + 1],
    }


def test_a_restart_on_claude_code_still_works_and_keeps_its_limits(
    held: FleetAgent,
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
) -> None:
    started = _limits(_command(tmux))
    assert started["mode"] == "dontAsk" and started["mcp"] and "hook held" in started["settings"]
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there

    receipt = fleet_service.restart(maker.project(), held.label, fresh=True)

    assert receipt.started.agent == "claude-code" and not receipt.crossed
    assert held.pane_id in tmux.killed and len(tmux.spawned) == 2
    assert _limits(_command(tmux)) == started
