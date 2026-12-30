"""A switch to the one model for every agent (UM1) changes an agent's model and effort and nothing
else. Its permission comes back whole, as its spawn recorded it: a read-only agent came back able
to write (review of #1068), as the switch passed the mode it ran in and not what it may not use."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.config import FleetRoleSettings, load_config, save_config
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, OPUS, SONNET, Fleet, fleet_of
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import FakeTmux, _command, _flag
from tests.test_kimi_cli_accounts import kimi_on_path  # noqa: F401 - fixture, by name
from tests.test_one_model_cut_off import _killed_in
from tests.test_one_model_own_records import Due

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

DENIED = "--disallowedTools=Edit Write NotebookEdit"
READ_ONLY = {"read_only:auto": "auto", "read_only:ask": "manual", "read_only:never": "dontAsk"}


@pytest.fixture
def fleet(
    tmux: FakeTmux,
    claude_on_path: Path,
    codex_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


def _is_switched(fleet: Fleet, label: str) -> str:
    assert fleet.work() == 1
    return "opus"


def _is_put_back(fleet: Fleet, label: str) -> str:
    fleet.work()
    fleet.turn(label, SONNET)
    assert fleet.work() == 1
    return "sonnet"


def _is_brought_back(fleet: Fleet, label: str) -> str:
    """Its switch was cut off between its stop and its start."""
    _killed_in(fleet, "_respawn")
    fleet.work()
    return "opus"


MOVES: list[Callable[[Fleet, str], str]] = [_is_switched, _is_put_back, _is_brought_back]


@pytest.mark.parametrize("move", MOVES)
@pytest.mark.parametrize("given", ["for the one agent", "for its role"])
@pytest.mark.parametrize("permission", READ_ONLY)
def test_a_read_only_agent_stays_read_only(
    fleet: Fleet, permission: str, given: str, move: Callable[[Fleet, str], str]
) -> None:
    if given == "for its role":
        config = load_config()
        config.fleet.roles["coder"] = FleetRoleSettings(permission=permission)
        save_config(config)
    asked = {"permission_mode": permission} if given == "for the one agent" else {}
    label = fleet.spawn(model="sonnet", effort="low", **asked).label
    before = fleet.row(label)
    assert DENIED in _command(fleet.tmux)
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    started_on = move(fleet, label)
    after, command = fleet.row(label), _command(fleet.tmux)
    assert after.id != before.id and _flag(command, "--model") == started_on
    assert DENIED in command, command
    assert _flag(command, "--permission-mode") == READ_ONLY[permission]
    assert before.launch_spec is not None and after.launch_spec is not None
    assert after.launch_spec.permission_mode == before.launch_spec.permission_mode


# --- every kind of agent -------------------------------------------------------------------------


def _start(fleet: Fleet, agent: str) -> tuple[list[str], Mapping[str, str]]:
    """The last window's whole command and what it is given in its environment, but for the
    model, the effort and the agent's id."""
    spawned = fleet.tmux.spawned[-1]
    words = [re.sub(r"agt_[0-9a-z]+", "agt", word) for word in _command(fleet.tmux)]
    kept: list[str] = []
    skips = False
    for word, after in zip(words, [*words[1:], ""], strict=True):
        if skips:
            skips = False
        elif word in (*get_adapter(agent).model_flags, "--effort") or (
            word == "-c" and after.startswith("model_reasoning_effort=")
        ):
            skips = True
        else:
            kept.append(word)
    env = spawned["env"]
    assert isinstance(env, Mapping)
    return kept, {key: re.sub(r"agt_[0-9a-z]+", "agt", value) for key, value in env.items()}


def _a_claude(fleet: Fleet, permission: str) -> tuple[FleetAgent, Callable[[], None]]:
    row = fleet.spawn(model="sonnet", effort="low", permission_mode=permission)
    fleet.turn(row.label, SONNET)

    def due() -> None:
        fleet.turn(row.label, SONNET)
        fleet.tick("opus", "high")
        fleet.later()

    return row, due


def _another(fleet: Fleet, permission: str, agent: str) -> tuple[FleetAgent, Callable[[], None]]:
    patch = fleet.monkeypatch  # its panes draw Claude Code's box
    patch.setattr(fleet_service, "quiet_prompt_refusal", lambda *args, **kwargs: None)
    patch.setattr(fleet_service, "loses_its_mode", lambda *args, **kwargs: None)
    due = Due(fleet, agent)
    fleet.untick(agent)
    label = due.turns.spawn(
        account=str(due.account.slot), model=due.had, permission_mode=permission
    )
    row = due.turns.turn(label, due.had)

    def ready() -> None:
        due.turns.turn(label, due.had)
        effort = "high" if agent == "codex" else None
        fleet.tick(due.choice, effort, agent=agent)
        for one in (due.label, due.second):
            fleet_service.stop(fleet.project, one, force=True)
        due.line()
        fleet.later()

    return row, ready


@pytest.mark.parametrize("permission", [*READ_ONLY, "workspace:auto", "full:never"])
@pytest.mark.parametrize("agent", [CLAUDE, "codex", "kimi"])
def test_a_switch_starts_an_agent_as_a_plain_restart_does(
    fleet: Fleet, agent: str, permission: str
) -> None:
    row, due = (
        _a_claude(fleet, permission) if agent == CLAUDE else _another(fleet, permission, agent)
    )
    fleet_service.restart(fleet.project, row.label)
    plain, count = _start(fleet, agent), len(fleet.tmux.spawned)
    due()
    assert fleet.work() == 1 and len(fleet.tmux.spawned) == count + 1
    assert fleet.row(row.label).spawned_by == "one-model"
    assert _start(fleet, agent) == plain
    assert plain[0][-1] and OPUS not in plain[0]


def test_a_switch_asks_for_a_restart_and_for_nothing_of_its_own(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So the permission is a restart's to bring back, for an agent rlx learns of later too."""
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    asked: list[set[str]] = []
    restart = fleet_service.restart

    def reads(*args: Any, **kwargs: Any) -> Any:
        asked.append(set(kwargs))
        return restart(*args, **kwargs)

    monkeypatch.setattr(fleet_service, "restart", reads)
    assert fleet.work() == 1
    assert asked == [{"agent_id", "spawned_by", "before_stop", "after_mark", "first_line"}]
