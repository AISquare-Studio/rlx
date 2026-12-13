"""Fixed inputs for the five commands ``--schema-version 1`` versions (#7, handoff 0.11.0 3.1):
``accounts list``, ``board``, ``upgrade --check``, ``doctor`` and ``fleet ls``.

Each ``stub_*`` replaces the service calls one command's ``--json`` reads with real models
holding the same values every run, so the command prints the same bytes every run, on every
OS but for its paths (:func:`localised`). tests/test_cli_envelope.py holds each command's bare
``--json`` to the bytes it printed before the envelope existed (``tests/fixtures/cli_envelope/``,
captured on rc/0.11.0 57a091ed), and its envelope to its schema.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from aisquare.models import (
    AccountsOverview,
    CheckStatus,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeIdentity,
    ClaudeInstall,
    DoctorCheck,
    FleetAgent,
    FleetAgentStatus,
    ProjectInfo,
    TeamEvent,
    TeamSession,
    TeamTask,
)

GOLDEN = Path(__file__).parent / "fixtures" / "cli_envelope"
"""Each command's bare ``--json`` stdout on these inputs, as rc/0.11.0 57a091ed printed it."""

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

ROOT = "/home/me/work/api"
WORKTREE = "/home/me/work/api/.aisquare-worktrees/coder-auth"
CONFIG_1 = "/home/me/.claude"
CONFIG_2 = "/home/me/.rlx/accounts/claude/2"
SOCKET = "/tmp/tmux-501/asq"
PATHS = (ROOT, WORKTREE, CONFIG_1, CONFIG_2, SOCKET)
"""The fixtures' paths, as POSIX writes them: the goldens hold them so."""

PROJECT = ProjectInfo(
    id="prj_01envelope", root=Path(ROOT), codename="amber-otter", onboarded_at=NOW
)

MANAGER = "aaaa1111-0000-4000-8000-000000000001"
CODER = "bbbb2222-0000-4000-8000-000000000002"

COMMANDS: dict[str, tuple[str, ...]] = {
    "accounts-list": ("accounts", "list"),
    "board": ("board",),
    "upgrade-check": ("upgrade", "--check"),
    "doctor": ("doctor",),
    "fleet-ls": ("fleet", "ls"),
}
"""Each command's golden name (``cli-<name>.json`` is its schema) and its words."""


def localised(text: str) -> str:
    """``text``, a golden, with each fixture path as this OS writes it in JSON."""
    for posix in PATHS:
        text = text.replace(json.dumps(posix), json.dumps(str(Path(posix))))
    return text


def golden(name: str) -> str:
    """The bytes ``name``'s bare ``--json`` printed before the envelope, on this OS."""
    return localised((GOLDEN / f"{name}.json").read_text(encoding="utf-8"))


def _sessions() -> list[TeamSession]:
    return [
        TeamSession(
            id=MANAGER,
            agent="claude-code",
            project_id=PROJECT.id,
            role="manager",
            label="manager",
            focus="the 0.11.0 train",
            started_at=NOW,
            last_seen_at=NOW,
            model="claude-opus-5-5",
            effort="high",
            persona="Theo",
            limit_resets_at=NOW,
        ),
        TeamSession(
            id=CODER,
            project_id=PROJECT.id,
            role="coder",
            started_at=NOW,
            last_seen_at=NOW,
        ),
    ]


def _tasks() -> list[TeamTask]:
    return [
        TeamTask(
            id="tsk_01envelope",
            project_id=PROJECT.id,
            number=7,
            key="envelope",
            title="the --schema-version 1 envelope",
            detail="A1 and A2 of 3.1",
            status="doing",
            role="coder",
            claimed_by=CODER,
            claim_expires_at=NOW,
            created_by=MANAGER,
            created_at=NOW,
            updated_at=NOW,
        ),
        TeamTask(
            id="tsk_02later",
            project_id=PROJECT.id,
            key="later",
            title="a task with nothing set",
            created_at=NOW,
            updated_at=NOW,
        ),
    ]


def _events() -> list[TeamEvent]:
    return [
        TeamEvent(
            seq=41,
            id="evt_01note",
            project_id=PROJECT.id,
            session_id=MANAGER,
            kind="note",
            text="#7 is yours",
            to_role="coder",
            created_at=NOW,
            actor="manager",
        ),
        TeamEvent(
            seq=42,
            id="evt_02claim",
            project_id=PROJECT.id,
            session_id=CODER,
            kind="task.claimed",
            text="claimed #7",
            task_id="tsk_01envelope",
            created_at=NOW,
            meta={"number": 7},
        ),
    ]


def stub_board(monkeypatch: pytest.MonkeyPatch) -> None:
    """``board``: this project's sessions, tasks and recent updates."""
    from aisquare.cli import team as team_cli
    from aisquare.services import team as team_service

    data = (PROJECT, _sessions(), _tasks(), _events())
    monkeypatch.setattr(team_service, "board_data", lambda **_: data)
    monkeypatch.setattr(team_cli, "warn_board_scope", lambda _: None)


def _agents() -> list[FleetAgentStatus]:
    manager = FleetAgent(
        id="agt_manager",
        project_id=PROJECT.id,
        label="manager",
        role="manager",
        binary="claude",
        agent="claude-code",
        pane_id="%3",
        session_id=MANAGER,
        cwd=Path(ROOT),
        spawned_by="user",
        account_slot=2,
        socket_path=Path(SOCKET),
        branch="main",
        created_at=NOW,
        persona="Theo",
    )
    coder = FleetAgent(
        id="agt_coder",
        project_id=PROJECT.id,
        label="coder-auth",
        role="coder",
        binary="claude",
        pane_id="%7",
        cwd=Path(WORKTREE),
        worktree=True,
        task_id="tsk_01envelope",
        created_at=NOW,
        ended_at=NOW,
        exit_status=0,
        paused_at=NOW,
    )
    return [
        FleetAgentStatus(
            agent=manager,
            state="working",
            session=_sessions()[0],
            tmux_session="asq-amber-otter",
            socket_at=Path(SOCKET),
            held=True,
        ),
        FleetAgentStatus(agent=coder, state="exited", detail="exit 0"),
    ]


def stub_agents() -> list[FleetAgentStatus]:
    """``fleet ls``'s rows on these inputs: a running manager and a coder that has ended."""
    return _agents()


def stub_fleet_ls(monkeypatch: pytest.MonkeyPatch) -> None:
    """``fleet ls``: a running manager, and a coder that has ended (``--all``'s)."""
    from aisquare.cli import fleet as fleet_cli
    from aisquare.services import fleet as fleet_service

    agents = _agents()
    monkeypatch.setattr(fleet_cli, "_project", lambda _ref: PROJECT)
    monkeypatch.setattr(fleet_service, "list_agents", lambda *_a, **_k: agents)


CHECKS = [
    DoctorCheck(name="home", status=CheckStatus.ok, detail="~/.rlx is there"),
    DoctorCheck(
        name="claude",
        status=CheckStatus.warn,
        detail="Claude Code 2.1.0 is older than 2.1.300",
        fix="claude update",
        ui_fix="Update Claude Code from the Accounts page",
    ),
    DoctorCheck(
        name="statusline",
        status=CheckStatus.ok,
        detail="no status line",
        offer="rlx accounts statusline --install",
    ),
    DoctorCheck(
        name="tmux",
        status=CheckStatus.fail,
        detail="tmux is not installed",
        fix="brew install tmux",
    ),
]
"""``doctor``'s rows: one of each status, and a failing one (exit 1)."""

FIXES = ["created the rlx home at ~/.rlx", "wrote the hooks into ~/.claude/settings.json"]
"""What ``doctor --fix`` did."""


def stub_doctor(monkeypatch: pytest.MonkeyPatch) -> None:
    """``doctor`` (and ``doctor --fix``): :data:`CHECKS`, after :data:`FIXES`."""
    from aisquare.services import diagnostics as diagnostics_service

    monkeypatch.setattr(diagnostics_service, "doctor", lambda live=False: list(CHECKS))
    monkeypatch.setattr(diagnostics_service, "apply_fixes", lambda: list(FIXES))


def _overview() -> AccountsOverview:
    claude = ClaudeInstall(installed=True, binary="/usr/local/bin/claude", version="2.1.300")
    return AccountsOverview(
        claude=claude,
        accounts=[
            ClaudeAccountStatus(
                account=ClaudeAccount(slot=1, config_dir=Path(CONFIG_1)),
                label="default",
                identity=ClaudeIdentity(email="me@example.com", organization="me"),
                signed_in=True,
                token_state="ok",
                subscription="max",
                hooks_installed=True,
                detail="signed in",
            ),
            ClaudeAccountStatus(
                account=ClaudeAccount(
                    slot=2, config_dir=Path(CONFIG_2), managed=True, alias="work", position=1
                ),
                label="work",
                token_state="unreadable",
                detail="the login Keychain is locked",
            ),
        ],
        installs={"claude": claude},
    )


KEYCHAIN = {1: "ok", 2: "locked"}
"""Each slot's Keychain read, as ``core.keychain_code`` says it."""


def stub_accounts_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """``accounts list``: a signed-in default account and a managed one whose Keychain is
    locked."""
    from aisquare.core import claude_accounts as core
    from aisquare.services import claude_accounts as accounts_service

    monkeypatch.setattr(accounts_service, "overview", _overview)
    monkeypatch.setattr(core, "keychain_code", lambda account: KEYCHAIN[account.slot])


PLAN_JSON: dict[str, Any] = {
    "current": "0.11.0",
    "target": "latest",
    "latest": "0.11.1",
    "latest_error": None,
    "latest_cutoff": None,
    "latest_python": None,
    "update_available": True,
    "route": "uv-tool",
    "install": "a uv tool",
    "runnable": True,
    "reason": None,
    "pin_unmet": None,
    "command": "uv tool upgrade aisquare-cli",
    "argv": ["uv", "tool", "upgrade", "aisquare-cli"],
    "refresh_hooks": [str(Path(CONFIG_1))],
    "refresh": [{"config_dir": str(Path(CONFIG_1)), "agent": "claude-code"}],
    "hooks_off": [],
    "hooks_left": [],
    "live_agents": ["manager"],
    "fleet_error": None,
    "remote": None,
    "asqs": [],
    "launchers": [],
    "commands_taken": [],
    "env_files_dropped": [],
    "tools_regained": [],
    "config_defaults_lost": [],
    "home_move": None,
    "home_refusal": None,
    "home_busy": [],
    "home_blocked": None,
    "home_warning": None,
    "adds_tray": False,
}
"""``upgrade --check``'s plan, as ``cli.install._plan_json`` writes one: 7.8's keys among them.
Its paths are strings, as ``_plan_json`` writes ``str(path)``: this OS's."""


class _Plan:
    """The plan ``upgrade --check`` is handed: only what it reads past ``_plan_json``."""

    current = "0.11.0"


def stub_upgrade_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """``upgrade --check``: a newer release, an rlxd with one run in flight and one live PTY."""
    from aisquare.cli import install as install_cli
    from aisquare.services import lifecycle as lifecycle_service
    from aisquare.services import upgrade_daemons

    plan = _Plan()
    census = upgrade_daemons.Census(
        runs=({"run_id": "r1", "kind": "task", "state": "running"},),
        ptys=({"pty_id": "p1", "pid": 7, "argv": ["sh"], "exited": False},),
        rlxd_version="0.11.0",
    )
    monkeypatch.setattr(lifecycle_service, "upgrade_plan", lambda *_a, **_k: plan)
    monkeypatch.setattr(upgrade_daemons, "with_package", lambda p, *_a, **_k: (p, None))
    monkeypatch.setattr(install_cli, "_plan_json", lambda _plan: dict(PLAN_JSON))
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda **_k: None)
    monkeypatch.setattr(upgrade_daemons, "census", lambda _found: census)
    monkeypatch.setattr(upgrade_daemons, "rlxd_behind", lambda *_a: None)


STUBS = {
    "accounts-list": stub_accounts_list,
    "board": stub_board,
    "upgrade-check": stub_upgrade_check,
    "doctor": stub_doctor,
    "fleet-ls": stub_fleet_ls,
}
"""Each command's stub, by its golden name."""
