"""A Kimi slot as tonight's first Kimi builds made it runs its board commands unasked on the real
Claude Code after the upgrade (task #108, [KIMI][RR]).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_upgrade.py``; every Claude leg
of CI runs it (``tests/run_claude_native.py``). Kimi Code's endpoint is the native suite's
loopback stub, from ``tests/test_claude_native_kimi_fleet.py``'s kit.

The kit's slot is rewritten, file by file, into the slot rlx at that commit made
(``tests/test_kimi_upgrade_path.py``'s fixtures and :func:`~tests.test_kimi_upgrade_path.old_slot`).
Its base URL is the stub's, as ``claude_provider.REGIONS`` gave it, and rlx's hooks run this rlx.
Two things every native config dir needs are put back, though no generation is about them:
Claude Code's side traffic off (``QUIET_ENV``) and the workspace trusted.

The release then launches the slot as a user would, with ``fleet spawn``:

- the first message, a board command, runs with nobody answering;
- the slot then allows exactly the board rules;
- a claim told after it runs too.

With the launch-time rewrite (``account_provider.allow_board``) knocked out, the agent waits at
a permission dialog, which fails the test.
"""

from __future__ import annotations

from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.store import store_session
from aisquare.services import fleet, team
from tests.test_claude_native import AGENT, QUIET_ENV
from tests.test_claude_native import pytestmark as native_mark
from tests.test_claude_native_kimi_fleet import (
    BOARD_TOLD,
    FAKE_KEY,
    KimiStub,
    _allow,
    _merge,
    _ran_unasked,
    _told_board,
    fleet_kit,
    kimi,
)
from tests.test_kimi_upgrade_path import WHOLE_GROUPS, WIDE, old_slot

pytestmark = native_mark
__all__ = ["kimi"]  # the fixture, by name


@pytest.mark.parametrize("commit", ["b17dd9042", WIDE])
def test_a_kimi_slot_from_tonights_first_builds_runs_its_board_commands_unasked(
    kimi: KimiStub,
    keychain_fake_for_children: Any,
    monkeypatch: pytest.MonkeyPatch,
    commit: str,
) -> None:
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        account = old_slot(commit, FAKE_KEY, account=live.account, base_url=kimi.base_url)
        _merge(account.config_dir / "settings.json", env=dict(QUIET_ENV))
        _merge(
            core.claude_json_path(account),
            projects={str(live.workspace): {"hasTrustDialogAccepted": True, "allowedTools": []}},
        )
        assert _allow(account) == (WHOLE_GROUPS if commit == WIDE else None)
        assert claude_provider.is_kimi(account)
        task, _ = team.add_task("take the upgraded slot's first task", cwd=live.workspace)

        receipt = fleet.spawn(
            live.project,
            "coder",
            agent=AGENT,
            worktree=False,
            account=str(account.slot),
            prompt=BOARD_TOLD,
        )
        row = receipt.agent
        live.until(lambda: live.session(row.session_id), 90, "on the board", row.pane_id)
        _ran_unasked(live, row.pane_id, row.session_id, 0, "spawn: aisquare board")
        assert sorted(_allow(account)) == sorted(claude_provider.board_rules())

        claim = f"[[bash aisquare task claim {task.id} --as {row.session_id}]]"
        _told_board(live, row.label, row.pane_id, row.session_id, "task claim", claim)
        with store_session() as store:
            claimed = next(t for t in store.team_tasks(live.project.id) if t.id == task.id)
        assert claimed.status == "doing" and claimed.claimed_by == row.session_id

        fleet.stop(live.project, row.label)
        live.until(
            lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            row.pane_id,
        )

    # Every turn went to the slot's base URL as the old marker and settings name it.
    assert kimi.turns and {turn.path for turn in kimi.turns} == {"/coding/v1/messages"}
