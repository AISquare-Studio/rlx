"""An opencode older than the oldest rlx drives starts nothing: not a spawn, a restart, a launch
or a sign-in. Each says the version found, the oldest that works and how to upgrade, as the
doctor does. Its version 1 is another program under the same name."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.accounts import account_kinds
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core import program as prog
from aisquare.core.agent_adapters import get_adapter
from aisquare.models import CheckStatus, ClaudeAccount, ProjectInfo
from aisquare.services import agent_launch, diagnostics, fleet
from aisquare.services import claude_accounts as accounts_service
from tests.opencode_account import key, sign_in
from tests.test_fleet_service import (  # noqa: F401 — fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

AGENT = "opencode"
NPM = "npm install -g @opencode/cli"
OLD = "opencode 1.19.6 is too old — rlx drives 2.7.0 or newer"
REAL_VERSION = agent_core.hook_binary_version

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")


def installed(at: Path, version: str, package: str | None = None) -> Path:
    """An opencode at ``at`` that says ``version``, from npm's ``package`` where one is named."""
    at.parent.mkdir(parents=True, exist_ok=True)
    at.write_text(f"#!/bin/sh\necho {version}\necho asked >> {at}.asked\n", encoding="utf-8")
    at.chmod(0o755)
    if package is not None:
        (at.parent.parent / "package.json").write_text(json.dumps({"name": package}), "utf-8")
    return at


@pytest.fixture
def binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    monkeypatch.setattr(agent_core, "hook_binary_version", REAL_VERSION)
    found = installed(tmp_path / "bin" / AGENT, "1.19.6")
    monkeypatch.setenv("PATH", f"{found.parent}{os.pathsep}{os.environ['PATH']}")
    return found


def _account() -> ClaudeAccount:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "openai", key())
    return slot


def _said(result: Any) -> str:
    return " ".join(result.output.split())


def test_a_spawn_is_refused_before_a_window_opens(
    binary: Path,
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    asked: dict[str, Any] = {
        "agent": AGENT,
        "account": f"{AGENT}:{_account().slot}",
        "worktree": False,
    }
    with pytest.raises(fleet.FleetError) as refused:
        fleet.spawn(project, "coder", **asked)
    assert str(refused.value).startswith(f"{OLD}. Upgrade it: ")
    assert not tmux.spawned and not fleet.list_agents(project)

    installed(binary, "2.7.0")
    row = fleet.spawn(project, "coder", **asked).agent
    installed(binary, "1.19.6")
    with pytest.raises(fleet.FleetError, match=r"is too old .* — nothing was stopped"):
        fleet.restart(project, row.label)
    assert [each.agent.ended_at for each in fleet.list_agents(project)] == [None]


@pytest.mark.usefixtures("claude_on_path")
def test_an_agent_that_is_moved_onto_it_is_not_stopped_for_that(
    binary: Path,
    tmux: FakeTmux,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    to = f"{AGENT}:{_account().slot}"
    row = fleet.spawn(project, "coder", agent="claude-code", worktree=False).agent
    started = len(tmux.spawned)
    for move in (
        lambda: fleet.switch(project, row.label, to=to),
        lambda: fleet.restart(project, row.label, to_agent=AGENT, account=to),
    ):
        with pytest.raises(fleet.FleetError, match=r"is too old .* nothing was stopped"):
            move()
    assert [each.agent.ended_at for each in fleet.list_agents(project)] == [None]
    assert len(tmux.spawned) == started and tmux.killed == []


def test_a_launch_is_refused(binary: Path, tmp_path: Path) -> None:
    slot = _account()
    before = sorted(slot.config_dir.rglob("*"))
    result = CliRunner().invoke(app, ["launch", "coder", "--account", f"{AGENT}:{slot.slot}"])
    assert result.exit_code != 0 and OLD in _said(result)
    selected = agent_launch.resolve("coder", agent=AGENT, binary=None, cwd=tmp_path)
    with pytest.raises(ValueError, match=r"1\.19\.6 is too old"):
        agent_launch.launch_line(selected, dict(os.environ), [AGENT])
    assert sorted(slot.config_dir.rglob("*")) == before


def test_no_sign_in_opens_and_no_account_is_made(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(accounts_service.AgentTooOld, match=r"1\.19\.6 is too old"):
        accounts_service.begin_sign_in(None, agent=AGENT)
    assert core.managed_accounts(AGENT) == []
    slot = _account()
    result = CliRunner().invoke(app, ["accounts", "run", f"{AGENT}:{slot.slot}", "models"])
    assert result.exit_code != 0 and OLD in _said(result)
    assert "not installed" not in _said(result)


def test_the_page_says_so_in_place_of_adding_one(binary: Path) -> None:
    def entry() -> Any:
        kinds = account_kinds(accounts_service.overview())
        return next(kind for kind in kinds if kind.kind == AGENT)

    _account()
    assert not entry().installed
    assert entry().detail == "1.19.6 is too old, rlx drives 2.7.0 · https://opencode.ai"
    asked = Path(f"{binary}.asked")
    assert asked.read_text(encoding="utf-8").count("asked") == 1, "once, whatever the tick"
    installed(binary, "2.7.0 ")
    assert entry().installed, "upgraded under a page that stays open"


def test_the_app_names_a_page_and_no_command(binary: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prog, "in_app", lambda: True)
    assert agent_core.too_old(AGENT, str(binary)) == (
        f"{OLD}. Upgrade it as https://opencode.ai says"
    )


@pytest.mark.parametrize(
    ("at", "package", "way"),
    [
        (
            "lib/node_modules/opencode-ai/bin",
            "opencode-ai",
            f"npm uninstall -g opencode-ai && {NPM}",
        ),
        ("lib/node_modules/@opencode/cli/bin", "@opencode/cli", NPM),
        (".opencode/bin", None, "curl -fsSL https://opencode.ai/v2/install | bash"),
        (
            "Cellar/opencode/2.5.1/bin",
            None,
            "brew uninstall opencode && brew install anomalyco/tap/opencode-v2",
        ),
        ("Cellar/opencode-v2/2.6.0/bin", None, "brew upgrade opencode-v2"),
        ("lib/node_modules/odd/bin", "x; rm y", "https://opencode.ai/docs/migrate-v1"),
        ("somewhere", None, "https://opencode.ai/docs/migrate-v1"),
    ],
)
def test_the_way_up_fits_how_it_was_installed(
    at: str, package: str | None, way: str, binary: Path, tmp_path: Path
) -> None:
    """npm puts no package's command over another's, so opencode 1's has to go first."""
    binary.unlink()
    binary.symlink_to(installed(tmp_path / "of" / at / AGENT, "1.19.6", package))
    assert agent_core.too_old(AGENT, str(binary)) == f"{OLD}. Upgrade it: {way}"
    row = diagnostics._least_version_check(get_adapter(AGENT))
    assert row is not None and row.status is CheckStatus.warn
    assert row.detail == f"{OLD}; rlx starts no agent on it" and row.fix == f"Upgrade it: {way}"


def test_only_what_is_known_to_be_old_is_refused(binary: Path, tmp_path: Path) -> None:
    other = installed(tmp_path / "bin" / "my-opencode", "1.0.0")
    assert agent_core.too_old(AGENT, str(other)) is None, "a wrapper's version is its own"
    installed(binary, "nothing that reads as a version")
    assert agent_core.too_old(AGENT, str(binary)) is None
    kimi = installed(tmp_path / "bin" / get_adapter("kimi").binary, "1.0.0")
    assert agent_core.too_old("kimi", str(kimi)) is None, "warned about, as before"
