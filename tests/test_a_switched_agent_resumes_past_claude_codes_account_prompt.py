"""AW1: an agent rlx moves to another account resumes its session without stopping at Claude
Code's account prompt.

Claude Code records who began a session in its transcript (``{"type": "session-owner",
"accountUuid", "organizationUuid", "sessionId"}``, from the config dir's ``oauthAccount``).
From 2.1.339 a resume under another login stops at "This session belongs to another account"
(``Started as`` / ``Logged in as``), whose highlighted answer is Exit Claude Code, until a
person picks one: every ``fleet switch``, usage-limit hand-over and restart onto another slot
sat there. Its own ``CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1`` turns the prompt off and the
session goes on as itself, so every fleet window carries it (``account_move_env``), and the
replacement still resumes the same transcript under the same session id: the row, the board
session and the next restart name what they named before.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from tests.test_account_defaults import _by_order, handover, work  # noqa: F401 - fixtures
from tests.test_claude_accounts import _sign_in
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _command,
    _flag,
    _two_slots_with_usage,
    _with_transcript,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

ACCOUNT_PROMPT_OFF = ("CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG", "1")
"""Claude Code's own switch for its account prompt, measured on 2.1.341."""
SWITCH, ON = ACCOUNT_PROMPT_OFF


def _window_env(tmux: FakeTmux, index: int = -1) -> dict[str, str]:  # noqa: F811
    env = tmux.spawned[index]["env"]
    assert isinstance(env, dict)
    return env


def _on_slot_two_with_a_transcript(project: ProjectInfo, tmp_path: Path) -> tuple[FleetAgent, Path]:  # noqa: F811
    agent = fleet_service.spawn(project, "coder", worktree=False, account="2").agent
    transcript = tmp_path / f"{agent.session_id}.jsonl"
    transcript.write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, transcript)
    return agent, transcript


def _transcript_on_record(session_id: str | None) -> str | None:
    with store_session() as store:
        session = store.get_session(session_id or "")
    return session.transcript_path if session is not None else None


def test_claude_codes_switch_is_its_account_prompt_off_and_codex_has_none() -> None:
    assert dict(get_adapter("claude-code").account_move_env()) == dict([ACCOUNT_PROMPT_OFF])
    assert dict(get_adapter("codex").account_move_env()) == {}


@pytest.mark.parametrize(
    ("automatic", "spawned_by"),
    [(False, "user"), (True, hooks_service.HANDOVER_SPAWNER)],
    ids=["fleet-switch", "usage-limit-hand-over"],
)
def test_a_switch_onto_another_account_resumes_the_same_session_with_the_prompt_off(
    automatic: bool,
    spawned_by: str,
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``fleet switch`` and the hook's automatic hand-over (``switch(automatic=True)``) start
    the replacement on the account with room, resuming the transcript the session began on
    the other one: its window carries the switch, and the row, the board session and a later
    restart all go on naming that session and that transcript."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent, transcript = _on_slot_two_with_a_transcript(project, tmp_path)
    assert ACCOUNT_PROMPT_OFF in _window_env(tmux, 0).items(), "a first start carries it too"
    with store_session() as store:
        store.mark_limited(agent.session_id or "", datetime.now(tz=UTC) + timedelta(hours=2))

    receipt = fleet_service.switch(
        project, agent.label, reason="session limit", automatic=automatic, spawned_by=spawned_by
    )

    assert (receipt.from_slot, receipt.to_slot, receipt.resumed) == (2, 3, True), receipt.notes
    command = _command(tmux)
    assert _flag(command, "--account") == "3"
    assert _flag(command, "--resume") == str(transcript)
    assert ACCOUNT_PROMPT_OFF in _window_env(tmux).items(), "no stop at 'Exit Claude Code'"
    # The session goes on as itself: no id minted, the same row session, the same transcript.
    assert "--session-id" not in command and "--fork-session" not in command
    assert receipt.started.session_id == agent.session_id
    assert receipt.started.account_slot == 3
    assert _transcript_on_record(agent.session_id) == str(transcript)

    # A restart on the slot it moved to resumes it again, where Claude Code asks again (that
    # slot never records itself as the session's owner): the switch is on that window too.
    again = fleet_service.restart(project, agent.label)

    assert again.resumed, again.notes
    assert _flag(_command(tmux), "--resume") == str(transcript)
    assert _flag(_command(tmux), "--account") == "3"
    assert ACCOUNT_PROMPT_OFF in _window_env(tmux).items()
    assert again.started.session_id == agent.session_id


def test_a_restart_onto_another_account_resumes_the_same_session_with_the_prompt_off(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """``fleet restart --account``, a take-over onto another slot of the same agent: the
    resume of the other account's session carries the switch, and keeps its id."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    agent, transcript = _on_slot_two_with_a_transcript(project, tmp_path)

    receipt = fleet_service.restart(project, agent.label, account="3")

    assert receipt.resumed, receipt.notes
    command = _command(tmux)
    assert _flag(command, "--account") == "3"
    assert _flag(command, "--resume") == str(transcript)
    assert ACCOUNT_PROMPT_OFF in _window_env(tmux).items()
    assert receipt.started.session_id == agent.session_id
    assert _transcript_on_record(agent.session_id) == str(transcript)


# --- the windows rlx opens by hand on an account ---------------------------------------------


def test_a_launch_on_an_account_carries_the_switch_and_keeps_the_shells_own(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    handover: dict[str, Any],  # noqa: F811
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx launch --account`` (every fleet window's launcher, and one typed by hand with a
    ``--resume`` of a session a switch moved): on an account, the switch is in the agent's
    environment; a value the shell set is the shell's; with no account chosen, nothing is
    added (the launch stays as it was)."""
    _by_order()
    plain = runner.invoke(app, ["launch", "coder"])
    assert plain.exit_code == 0, plain.output
    assert SWITCH not in handover["env"], "no account chosen: the launch is untouched"

    second = accounts_core.create_account()
    _sign_in(second, "two@example.com")
    handover.clear()
    on_two = runner.invoke(app, ["launch", "coder", "--account", str(second.slot)])
    assert on_two.exit_code == 0, on_two.output
    assert handover["env"][accounts_core.CONFIG_DIR_VAR] == str(second.config_dir)
    assert handover["env"][SWITCH] == ON

    monkeypatch.setenv(SWITCH, "0")  # the operator wants the prompt: theirs
    handover.clear()
    kept = runner.invoke(app, ["launch", "coder", "--account", str(second.slot)])
    assert kept.exit_code == 0, kept.output
    assert handover["env"][SWITCH] == "0"


def test_a_session_on_an_account_carries_the_switch_and_keeps_the_shells_own(
    fake_home: Path,
) -> None:
    """``session_env`` (``accounts run <slot>`` and the Accounts page's windows): the switch is
    in, unless the environment it starts from set it."""
    account = accounts_core.create_account()

    assert accounts_service.session_env(account, {"PATH": "/bin"})[SWITCH] == ON
    assert accounts_service.session_env(account, {"PATH": "/bin", SWITCH: "0"})[SWITCH] == "0"
    plain = accounts_service.session_env(accounts_core.default_account(), {"PATH": "/bin"})
    assert plain[SWITCH] == ON, "the plain slot's session too: a move may land there"
