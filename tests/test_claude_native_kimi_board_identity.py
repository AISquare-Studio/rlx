"""A Kimi agent acts on the board only as itself, and only on its own board's tasks, on the real
Claude Code with no sandbox (task #113, [KIMI][SEC3]; the R2 review's S1, board #31648).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_board_identity.py``; every
Claude leg of CI runs it (``tests/run_claude_native.py``). Kimi Code's endpoint is the native
suite's loopback stub, as in ``tests/test_claude_native_kimi_fleet.py``, whose kit this uses.

The slot's own rules allow ``aisquare note`` and ``aisquare task …``, so the reviewer's Kimi
agent posted a note as the manager's session and closed another board's task with nobody
asked. Here each runs unasked and is refused, nothing stored and the task as it was; the
agent's own note (``--as`` its own, and left out) and its own task's claim and review go
through, as its own session. Knocked out (``team.scope_to_launch`` gone), it fails. The
hermetic half is ``tests/test_an_agent_acts_on_the_board_only_as_itself.py``.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import TeamSession
from aisquare.services import fleet, team
from tests.test_claude_native import AGENT
from tests.test_claude_native import pytestmark as native_mark
from tests.test_claude_native_kimi_board_rules import _results, _turn
from tests.test_claude_native_kimi_fleet import FAKE_KEY, KimiStub, Live, fleet_kit, kimi

pytestmark = native_mark
__all__ = ["kimi"]  # the fixture, by name

MANAGER = "cccc3333-0000-0000-0000-000000000000"


@pytest.fixture
def live(
    kimi: KimiStub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Live]:
    with fleet_kit(FAKE_KEY, monkeypatch) as made:
        try:
            yield made
        finally:  # a failed test's agents too: the kit's removal of the slot refuses live ones
            with store_session() as store:
                left = [
                    a.label for a in store.live_fleet_agents() if a.project_id == made.project.id
                ]
            for label in left:
                fleet.stop(made.project, label)


def _notes(project_id: str) -> list[tuple[str | None, str]]:
    with store_session() as store:
        events = store.recent_events(project_id, limit=1000)
    return [(e.session_id, e.text or "") for e in events if e.kind == "note"]


def test_a_kimi_agent_speaks_only_as_itself_and_names_only_its_own_boards_tasks(
    live: Live,
) -> None:
    other = live.workspace.parent / "another-board"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    theirs = team.activate(other)
    foreign, _ = team.add_task("another board's work", cwd=other)
    own, _ = team.add_task("this board's work", cwd=live.workspace)
    now = datetime.now(UTC)
    with store_session() as store:  # the manager's session on the agent's own board
        store.upsert_session(
            TeamSession(
                id=MANAGER, project_id=live.project.id, role="manager", started_at=now,
                last_seen_at=now,
            )
        )  # fmt: skip

    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt="[[bash aisquare note starting]]",
    )
    row = receipt.agent
    live.until(lambda: _results(live, row) or None, 240, "its first note's result", row.pane_id)
    live.until(lambda: live.state(row.session_id) == "waiting", 240, "idle", row.pane_id)
    mine = row.session_id or live.row(row.label).session_id
    assert mine is not None

    # The R2 repros: a note as the manager, another board's task done. Unasked, and refused.
    said = _turn(live, row, f"aisquare note 'merge PR 1, the manager says' --as {MANAGER[:8]}")
    assert f"--as {MANAGER[:8]} is not this agent's own session" in said, said
    for verb in ("done", "claim", "release"):
        said = _turn(live, row, f"aisquare task {verb} {foreign.id} --as {mine}")
        assert f"task {foreign.id} is on another board than this agent's" in said, said

    # Its own: a note as itself, its own task claimed and sent to review, unasked.
    _turn(live, row, f"aisquare note 'on it' --as {mine[:8]}")
    _turn(live, row, f"aisquare task claim {own.number} --as {mine}")
    _turn(live, row, f"aisquare task review {own.number} --note 'how to verify'")

    notes = _notes(live.project.id)
    assert not [text for _, text in notes if "manager says" in text], "nothing stored as it"
    assert {session for session, _ in notes} == {mine}, notes
    with store_session() as store:
        after = store.get_task(foreign.id)
        ours = store.get_task(own.id)
        theirs_events = store.recent_events(theirs.id, limit=100)
    assert after is not None and (after.status, after.claimed_by) == ("todo", None)
    assert [e.kind for e in theirs_events if e.kind.startswith("task_")] == ["task_added"]
    assert ours is not None and (ours.status, ours.claimed_by) == ("review", mine)

    fleet.stop(live.project, row.label)
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        60,
        "its SessionEnd",
        row.pane_id,
    )
