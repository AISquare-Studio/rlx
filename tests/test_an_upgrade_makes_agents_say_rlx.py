"""An upgrade from 0.10.5 makes agents say ``rlx``, and touches nothing of the user's (RX1).

The owner asked whether agents ran ``aisquare …`` because an old install left old prompts that
upgrades never refreshed. No prompt is ever copied out: what an agent is told is composed, as it
is told, by the release that runs. What an install does leave in a home and a project is the
hooks, which name a program and an event and hold no text, and files that are the user's: their
own hooks, their persona copies, their rules and what their manager wrote. So after an upgrade
the hooks are this release's, the user's files are what they were, byte for byte, and every text
the hooks give an agent names its commands ``rlx …``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents as agent_core
from aisquare.core import paths
from aisquare.services import personas
from aisquare.services import team as team_service
from tests.test_every_board_command_runs_sandboxed import COMMAND, OLD_NAME
from tests.test_lifecycle_upgrade import (  # noqa: F401 - fixtures, by name
    Tool,
    _record,
    an_os_without_the_tray,
    tool,
)

ROLES = ("manager", "planner", "coder", "tester", "reviewer", "validator", "ui-tester")

USERS_STOP = {"type": "command", "command": "/usr/local/bin/mine stop"}
"""A hook of the user's own, beside rlx's on the same event."""

OLD_WORDS = "Run `aisquare task list` first, then `asq brief show B1`.\n"
"""What a person's file, or a manager's, still says in the old words: theirs to change."""


@pytest.fixture
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project the agents work in, and where each of their hooks runs."""
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    monkeypatch.chdir(work)
    return work


def _settings_of_0_10_5(program: Path) -> dict[str, Any]:
    """``settings.json`` as 0.10.5's ``agents connect claude-code`` leaves it (captured from that
    release, the program's path aside), around a hook and a setting of the user's own. Two of
    rlx's entries are not as it writes them: the user gave SessionStart longer, and SessionEnd
    has no timeout, as a release before 0.10.1 wrote it."""

    def ours(event: str, **more: int) -> dict[str, Any]:
        command = f"{program} hook {event}"
        return {"hooks": [{"type": "command", "command": command, **more}]}

    return {
        "hooks": {
            "Stop": [{"hooks": [USERS_STOP]}, ours("stop")],
            "SessionStart": [ours("session-start", timeout=300)],
            "UserPromptSubmit": [ours("user-prompt-submit", timeout=120)],
            "SessionEnd": [ours("session-end")],
            "Notification": [ours("notification")],
            "StopFailure": [ours("stop-failure")],
        },
        "model": "opus",
    }


def _users_files(project: Path, project_id: str) -> dict[Path, bytes]:
    """The user's own files an upgrade meets, each saying the old words: a persona they copied
    and changed, a rules file of their project, and their manager's state and rules."""
    manager = paths.manager_state_file(project_id).parent
    persona = personas.new("mine", layer="user", root=None) / "SKILL.md"
    persona.write_text(persona.read_text(encoding="utf-8") + OLD_WORDS, encoding="utf-8")
    files = [persona]
    for path in (
        team_service.rules_dir(project) / "testing.md",
        manager / "state.md",
        manager / "rules" / "train.md",
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# Ours\n{OLD_WORDS}", encoding="utf-8")
        files.append(path)
    return {path: path.read_bytes() for path in files}


def _hook(runner: CliRunner, event: str, payload: dict[str, str], role: str) -> str:
    done = runner.invoke(
        app, ["hook", event], input=json.dumps(payload), env={"AISQUARE_ROLE": role}
    )
    assert done.exit_code == 0, done.output
    return done.stdout


def test_an_upgrade_from_0_10_5_refreshes_rlxs_hooks_and_no_file_of_the_users(
    runner: CliRunner,
    work_dir: Path,
    tmp_path: Path,
    tool: Tool,  # noqa: F811
) -> None:
    """The refresh the upgrade and the installer run, on the home and project 0.10.5 leaves;
    then each role's session start, and an update line, as those hooks print them."""
    site = tmp_path / "claude"
    site.mkdir()
    settings = site / "settings.json"
    settings.write_text(json.dumps(_settings_of_0_10_5(tool.script), indent=2), encoding="utf-8")
    _record(site)
    project = team_service.activate(work_dir)
    theirs = _users_files(work_dir, project.id)

    done = runner.invoke(app, ["--json", "agents", "refresh-hooks", "--recorded"])
    assert done.exit_code == 0, done.output
    assert [row["ok"] for row in json.loads(done.stdout)["refreshed"]] == [True], done.stdout

    # rlx's hooks are this release's, the stale one with its timeout back...
    hooks = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    assert agent_core.hooks_installed("claude-code", site)
    assert agent_core.hook_timeout_shortfall("claude-code", site) == []
    assert not any(str(tool.script) in command for command in _ours(hooks)), hooks
    # ...and what the user set is as they left it: their hook, their longer timeout, their model.
    assert hooks["Stop"][0] == {"hooks": [USERS_STOP]}, hooks["Stop"]
    assert [h["timeout"] for group in hooks["SessionStart"] for h in group["hooks"]] == [300]
    assert json.loads(settings.read_text(encoding="utf-8"))["model"] == "opus"
    assert {path: path.read_bytes() for path in theirs} == theirs

    long = "PR 12 is ready\nand here is how to check it"
    for number, role in enumerate(ROLES):
        session = f"{number}aaa1111-0000-4000-8000-000000000000"
        payload = {"cwd": str(work_dir), "session_id": session}
        started = _hook(runner, "session-start", {**payload, "source": "startup"}, role)
        assert f"(role: {role})" in started, started
        told = [started.replace(OLD_WORDS.strip(), "")]  # a manager's state file, quoted to it
        team_service.add_note(long, project_id=project.id)
        told.append(_hook(runner, "user-prompt-submit", {**payload, "prompt": "go on"}, role))
        assert "team show" in told[1], told[1]
        for text in told:
            assert COMMAND.search(text), (role, text)
            assert OLD_NAME.findall(text) == [], (role, text)
    assert {path: path.read_bytes() for path in theirs} == theirs, "nor by a session's hooks"


def _ours(hooks: dict[str, Any]) -> list[str]:
    """Every command in ``hooks`` that is not the user's own."""
    return [
        handler["command"]
        for groups in hooks.values()
        for group in groups
        for handler in group["hooks"]
        if handler != USERS_STOP
    ]


@pytest.mark.parametrize("name", ["captain", "careful", "mentor", "minimalist", "skeptic"])
def test_a_bundled_persona_is_read_from_the_release_that_runs(name: str) -> None:
    """The one other text rlx ships for agents: never copied into a home, so an upgrade has none
    to refresh, and a copy a person made is theirs."""
    from aisquare.core import personas as core

    [bundled] = [path for layer, path in core.layer_dirs(None) if layer == "bundled"]
    text = (bundled / name / core.SKILL_FILE).read_text(encoding="utf-8")
    assert not bundled.is_relative_to(paths.aisquare_home())
    assert OLD_NAME.findall(text) == []
