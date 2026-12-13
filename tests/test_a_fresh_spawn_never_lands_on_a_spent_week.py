"""SL-2b: a fresh spawn that names no model never lands on an account whose week is spent for
a model it may run, and the Spawn dialog's label names the account it takes.

A per-family week (``seven_day_opus``) and a family's limit mark count for a launch's pick only
through the family of the model it runs (``fleet.spawn_runs``). A spawn that names no model,
of a role that names none, runs the account's own default, which may be Opus; its family was
weighed as none, so the pick took the account with the most room by the shared windows even
with its Opus week spent, and the agent's first request was refused there (the hand-over then
moved it: one wasted start). The Spawn dialog's label (``fleet.launch_default``) and the agent
rung (``fleet.ladder_family``) weighed it the same way. It counts now as a session whose model
is not on record does for the hand-over (SL-2, ``claude_accounts.session_family``):
``UNKNOWN_FAMILY``, every family's week and limit mark counting, the fullest week the one
that blocks. A spawn that names a model, or whose role does, still weighs that family alone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot

from aisquare.cli.ui.spawn import SpawnDialog
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.config import (
    AccountsSettings,
    AgentModelDefault,
    AgentModelSettings,
    FleetRoleSettings,
    load_config,
    save_config,
)
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from tests.test_claude_accounts import _sign_in as _claude_sign_in
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    project,
    repo,
    tmux,
)
from tests.test_the_spawn_dialogs_account_is_the_one_its_spawn_runs_on import (
    RESETS,
    _reading,
    _scripted,
)
from tests.test_ui_spawn import Host, account_field, drive

SONNET = "claude-sonnet-4-5"


def _opus_spent_on_work(monkeypatch: pytest.MonkeyPatch, how: str) -> dict[str, ClaudeAccount]:
    """Two Claude Code slots, work (first in the order) and spare, picked by headroom. Work has
    the most room by every window a model shares (10 % of its week against spare's 40 %), and
    its Opus week is spent: ``read`` by its usage, or ``refused``, a limit mark its last
    refusal left (its reading then shows no family week)."""
    made: dict[str, ClaudeAccount] = {}
    for name in ("work", "spare"):
        account = accounts_core.create_account()
        _claude_sign_in(account, f"{name}@example.com")
        accounts_service.set_alias(str(account.slot), name)
        made[name] = account
    config = load_config()
    config.accounts = AccountsSettings(pick="headroom")
    config.fleet.roles["coder"] = FleetRoleSettings(worktree=False)
    save_config(config)
    _scripted(
        monkeypatch,
        {
            made["work"].slot: _reading(("opus",) if how == "read" else ()),
            made["spare"].slot: _reading(week=40.0),
        },
    )
    if how == "refused":
        accounts_service.remember_limit(made["work"].slot, "opus", RESETS)
    return made


@pytest.mark.parametrize("how", ["read", "refused"])
def test_a_spawn_that_names_no_model_never_lands_on_a_spent_opus_week(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """Neither the spawn nor its role names a model, so it runs the account's default, which
    may be Opus: work is no account for it, and it takes spare. Weighed as no family at all,
    it took work, the most room by the shared windows, and was refused on its first
    request. The agent rung weighs it the same way."""
    home = _opus_spent_on_work(monkeypatch, how)

    receipt = fleet_service.spawn(project, "coder")

    assert receipt.agent.account_slot == home["spare"].slot, (
        f"ran on slot {receipt.agent.account_slot}, whose Opus week is spent"
    )
    assert fleet_service.ladder_family("coder") == accounts_service.UNKNOWN_FAMILY


@pytest.mark.parametrize("how", ["read", "refused"])
@pytest.mark.parametrize(
    ("named", "runs_on"),
    [
        ({"model": "sonnet"}, "work"),
        ({"agent_args": ["--model", SONNET]}, "work"),
        ({}, "work"),  # the role names Sonnet ([agents.models.claude-code] coder = sonnet)
        ({"model": "opus"}, "spare"),  # the family it names is weighed, and it is spent
    ],
    ids=["model", "extra-args", "role", "opus"],
)
def test_a_spawn_that_names_a_model_weighs_that_family_alone(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    named: dict[str, Any],
    runs_on: str,
) -> None:
    """A Sonnet spawn is never refused for an Opus week, so work, the most room, is still its
    pick; an Opus spawn's is spare. Named on the spawn, in its extra arguments or by its role,
    the model's family is the one weighed, and no other family's week."""
    home = _opus_spent_on_work(monkeypatch, how)
    if not named:
        config = load_config()
        config.agents.models["claude-code"] = AgentModelSettings(
            roles={"coder": AgentModelDefault(model="sonnet")}
        )
        save_config(config)

    receipt = fleet_service.spawn(project, "coder", **named)

    assert receipt.agent.account_slot == home[runs_on].slot, (
        f"ran on slot {receipt.agent.account_slot}"
    )


@pytest.mark.parametrize("how", ["read", "refused"])
def test_the_spawn_dialogs_label_names_the_account_a_spawn_of_no_model_takes(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    """The dialog left as it opens sends no account and no model; its Account field's label
    names spare, and the spawn it sends runs there. Weighed as no family, the label named
    work, and so did the spawn."""
    home = _opus_spent_on_work(monkeypatch, how)

    async def scenario(pilot: Pilot[None], host: Host, dialog: SpawnDialog) -> Any:
        return account_field(dialog)[0], dialog.spawn_kwargs()

    label, sent = drive(project, scenario)
    receipt = fleet_service.spawn(project, "coder", **sent)

    assert sent["account"] is None and not sent["model"], "the dialog's default path"
    assert label == "(default: headroom · spare)", "the label names where it runs"
    assert receipt.agent.account_slot == home["spare"].slot, (
        f"ran on slot {receipt.agent.account_slot}"
    )
