"""A Kimi agent working unattended in Claude Code's own sandbox, on the real Claude Code (task
#98, KIMI H3).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_sandbox.py``; every Claude leg
of CI runs it (``tests/run_claude_native.py``), its Linux leg with bubblewrap and socat installed
for it. Kimi Code's endpoint is the native suite's loopback stub, as in
``tests/test_claude_native_kimi_fleet.py``, whose kit this uses: no account, network or quota.

1. :func:`test_a_kimi_coder_works_unattended_in_its_worktree_in_claude_codes_sandbox`, where the
   sandbox can run (``claude_sandbox.support``): a coder spawned into a worktree on a Kimi slot,
   whose only rules are rlx's board commands (``claude_provider.board_rules``), runs pytest,
   commits in its worktree, and claims its board task, with nobody answering anything; and a
   write to the project's own checkout, outside its worktree, fails.
2. :func:`test_a_kimi_session_is_never_offered_auto_mode`, everywhere: a command the session
   must ask about is asked about without "Yes, and switch to auto mode", which would stall it.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest

from aisquare.core.agent_adapters import claude_provider, claude_sandbox
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, TeamTask
from aisquare.services import fleet, team
from tests.test_claude_native import AGENT
from tests.test_claude_native import pytestmark as native_mark
from tests.test_claude_native_kimi_fleet import (
    FAKE_KEY,
    KimiStub,
    Live,
    _merge,
    _tool_results,
    fleet_kit,
    kimi,
)

pytestmark = native_mark
T = TypeVar("T")
__all__ = ["kimi"]  # the fixture, by name

SANDBOX = claude_sandbox.support()
DIALOG = "Do you want to proceed"
IDENTITY = {"user.email": "fleet@test", "user.name": "fleet"}
"""The repository's own identity, as a person's checkout has one: a ``git -c`` on the agent's
line is a command Claude Code asks about in its sandbox too (it can name what git runs)."""


def _board_rules_only(live: Live) -> None:
    """The slot's rules as ``rlx accounts add --kimi`` writes them, rlx's board commands and
    nothing else: the native kit allows its own commands besides, which would prove less."""
    _merge(
        live.account.config_dir / "settings.json",
        permissions={"allow": claude_provider.board_rules()},
    )


def _committed(workspace: Path, name: str, text: str) -> None:
    for key, value in IDENTITY.items():
        subprocess.run(["git", "-C", str(workspace), "config", key, value], check=True)
    (workspace / name).write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(workspace), "add", name], check=True)
    subprocess.run(["git", "-C", str(workspace), "commit", "-qm", f"add {name}"], check=True)


def _subject(tree: Path) -> str:
    done = subprocess.run(
        ["git", "-C", str(tree), "log", "-1", "--format=%s"], capture_output=True, text=True
    )
    return done.stdout.strip()


def _task(live: Live, task_id: str) -> TeamTask:
    with store_session() as handle:
        found = next(t for t in handle.team_tasks(live.project.id) if t.id == task_id)
    return found


def _results(live: Live, row: FleetAgent) -> str:
    return _tool_results(live.transcript(row.session_id))


def _stopped(live: Live, row: FleetAgent) -> None:
    """``row`` stopped, and its process gone through its own SessionEnd before the kit ends: a
    session killed with the kit's tmux server would run that hook after the home is removed."""
    fleet.stop(live.project, row.label)
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        60,
        "its SessionEnd",
        row.pane_id,
    )


def _until(
    live: Live, row: FleetAgent, check: Callable[[], T | None], seconds: float, what: str
) -> T:
    """:meth:`Live.until`, whose failure says what ``row``'s tool calls returned besides its
    screen: a sandboxed command that failed shows only "Ran 1 shell command" there."""
    try:
        return live.until(check, seconds, what, row.pane_id)
    except AssertionError as failed:
        returned = _results(live, row) or "(no tool result)"
        raise AssertionError(f"{failed}\n--- what its tool calls returned:\n{returned}") from None


def _turn(live: Live, row: FleetAgent, line: str, seconds: float = 180) -> str:
    """``line`` told to ``row``'s session, its one tool call run and answered with nobody at
    the keyboard: a dialog would hold the turn, and the wait would fail showing it. What the
    tool call returned, from the transcript."""
    before = _results(live, row)

    def answered() -> str | None:
        now = _results(live, row)
        return now if now != before else None

    fleet.tell(live.project, row.label, line)
    found = _until(
        live, row, answered, seconds, f"the result of {line!r} (a dialog on screen holds it)"
    )
    live.until(lambda: live.state(row.session_id) == "waiting", seconds, "idle", row.pane_id)
    assert DIALOG not in live.screen(row.pane_id)
    return found[len(before) :]


@pytest.fixture
def unattended(
    kimi: KimiStub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Live]:
    with fleet_kit(FAKE_KEY, monkeypatch) as live:
        _board_rules_only(live)
        _committed(live.workspace, "test_probe.py", "def test_probe():\n    assert True\n")
        try:
            yield live
        finally:  # a failed test's agents too: the kit's removal of the slot refuses live ones
            with store_session() as store:
                left = [
                    a.label for a in store.live_fleet_agents() if a.project_id == live.project.id
                ]
            for label in left:
                fleet.stop(live.project, label)


@pytest.mark.skipif(
    not SANDBOX.ok, reason=f"Claude Code's sandbox cannot run here: {SANDBOX.reason}"
)
def test_a_kimi_coder_works_unattended_in_its_worktree_in_claude_codes_sandbox(
    unattended: Live,
) -> None:
    live = unattended
    task, _ = team.add_task("probe the sandbox", cwd=live.workspace)
    pytest_line = f"{sys.executable} -m pytest -q -p no:cacheprovider test_probe.py"
    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=True,
        account=str(live.account.slot),
        prompt=f"[[bash {pytest_line}]]",
    )
    row = receipt.agent
    tree = Path(row.cwd).resolve()
    assert row.worktree and tree != live.workspace.resolve()

    # pytest, in the worktree, with nobody answering.
    _until(live, row, lambda: "1 passed" in _results(live, row), 240, "pytest's result")
    live.until(lambda: live.state(row.session_id) == "waiting", 240, "idle", row.pane_id)
    assert DIALOG not in live.screen(row.pane_id)

    # A commit on its branch: the repository's objects and its branch's ref, in the git
    # directory outside the worktree, are what the sandbox was given.
    _turn(
        live,
        row,
        "[[bash echo made > made.txt && git add made.txt && git commit -qm made-in-the-sandbox]]",
    )
    assert _subject(tree) == "made-in-the-sandbox"
    assert _subject(live.workspace) == "add test_probe.py", "the principal checkout untouched"

    # Its board task claimed: rlx's board command runs outside the sandbox, allowed by the
    # slot's own rule, and writes the store.
    _turn(live, row, f"[[bash aisquare task claim {task.id} --as {row.session_id}]]")
    claimed = _task(live, task.id)
    assert claimed.status == "doing" and claimed.claimed_by == row.session_id

    # A write outside what it was given fails, unasked: the project's own checkout.
    escaped = live.workspace / "escaped.txt"
    said = _turn(live, row, f"[[bash touch {escaped}]]")
    assert not escaped.exists(), said

    _stopped(live, row)


def test_a_kimi_session_is_never_offered_auto_mode(unattended: Live) -> None:
    """The reviewer's read-only seat is never sandboxed, so a command no rule allows asks: the
    dialog offers no "switch to auto mode" (``claude_modes.GUARD``), the way out that would
    stall a Kimi session on a check only Anthropic's server answers."""
    live = unattended
    target = live.workspace / "asked.txt"
    receipt = fleet.spawn(
        live.project,
        "reviewer",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt=f"[[bash python3 -c \"open('{target}', 'w').close()\"]]",
    )
    row = receipt.agent

    def dialog() -> str | None:
        screen = live.screen(row.pane_id)
        return screen if DIALOG in screen else None

    shown = live.until(dialog, 240, "the permission dialog", row.pane_id)

    assert "switch to auto mode" not in shown.lower(), shown
    assert not target.exists()

    live.srv.send_keys(row.pane_id, "Escape")  # No: the turn ends at the prompt
    live.until(lambda: DIALOG not in live.screen(row.pane_id), 30, "No taken", row.pane_id)
    live.ready(row.pane_id, 60)
    _stopped(live, row)
