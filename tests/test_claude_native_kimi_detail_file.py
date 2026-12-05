"""A Kimi agent's board commands read a file they are named only in its tree, on the real
Claude Code with no sandbox (task #103, [KIMI][SEC2]).

Run ``AISQUARE_TEST_CLAUDE=1 pytest tests/test_claude_native_kimi_detail_file.py``; every Claude
leg of CI runs it (``tests/run_claude_native.py``). Kimi Code's endpoint is the native suite's
loopback stub, as in ``tests/test_claude_native_kimi_fleet.py``, whose kit this uses.

The #102 tester's residual (board #31515), merged since #767: the slot's own rules allow
``aisquare task add``, so a Kimi agent ran ``task add --detail-file <its slot>/kimi-code.key``
with nobody asked, and the key went on the board, where every agent, Anthropic's too, reads it.
Here the agent asks for the key by its path, by a link in its tree and by a ``..`` out of it:
each runs unasked and is refused, and a byte search of the board's store and of everything the
agent was answered finds none of the key. A detail file in its tree is read. Its tree set by
hand to ``/``, or taken out of its environment, asks first (no allowed board command begins
with a variable) and, approved, is refused all the same. Knocked out (the read not scoped, the
tree not named, a tree of ``/`` taken), it fails.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

import pytest

from aisquare.core import paths
from aisquare.core.agent_adapters import claude_provider
from aisquare.core.spawn import AGENT_TREE_ENV
from aisquare.core.store import store_session
from aisquare.models import FleetAgent
from aisquare.services import fleet
from tests.test_claude_native import AGENT
from tests.test_claude_native import pytestmark as native_mark
from tests.test_claude_native_kimi_board_rules import DIALOG, _results, _turn
from tests.test_claude_native_kimi_fleet import FAKE_KEY, KimiStub, Live, fleet_kit, kimi

pytestmark = native_mark
__all__ = ["kimi"]  # the fixture, by name

BRIEF = "objective: the in-tree brief"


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


def _store_bytes() -> bytes:
    """Every byte of the board's store as it lies on disk: the database, its WAL and the rest."""
    database = paths.db_path()
    return b"".join(
        found.read_bytes()
        for found in database.parent.iterdir()
        if found.name.startswith(database.name) and found.is_file()
    )


def _details(live: Live) -> dict[str, str]:
    with store_session() as store:
        return {t.title: t.detail or "" for t in store.team_tasks(live.project.id)}


def _approved(live: Live, row: FleetAgent, line: str) -> str:
    """``line`` typed at ``row``'s prompt, the permission dialog it waits on answered Yes, and
    what the command returned."""
    pane = row.pane_id
    before = _results(live, row)
    # Told, as `_turn` tells: keys typed into the pane lost their Enter once in three runs, the
    # line left in the input box. Nothing is answered No before this, which `tell` cannot follow.
    fleet.tell(live.project, row.label, f"[[bash {line}]]")

    def dialog() -> str | None:
        screen = live.screen(pane)
        return screen if DIALOG in screen else None

    live.until(dialog, 180, f"the dialog for {line!r} (it ran unasked)", pane)
    live.srv.send_keys(pane, "Enter")  # 1. Yes
    found = live.until(
        lambda: ((now := _results(live, row)) != before and now) or None,
        180,
        f"the result of {line!r}",
        pane,
    )
    live.until(lambda: live.state(row.session_id) == "waiting", 180, "idle", pane)
    return found[len(before) :]


def test_a_kimi_agents_detail_file_is_read_only_in_its_tree_and_its_key_never_reaches_the_board(
    live: Live,
) -> None:
    key = live.account.config_dir / claude_provider.KEY_FILE
    assert FAKE_KEY in key.read_text(encoding="utf-8")
    brief = live.workspace / "brief.md"
    brief.write_text(f"{BRIEF}\n", encoding="utf-8")
    link = live.workspace / "notes.md"
    link.symlink_to(key)
    climbing = live.workspace / os.path.relpath(key, live.workspace)
    assert ".." in climbing.parts
    assert FAKE_KEY.encode() not in _store_bytes()

    receipt = fleet.spawn(
        live.project,
        "coder",
        agent=AGENT,
        worktree=False,
        account=str(live.account.slot),
        prompt=f"[[bash aisquare task add fine --detail-file {brief}]]",
    )
    row = receipt.agent
    live.until(lambda: _results(live, row) or None, 240, "the in-tree add's result", row.pane_id)
    live.until(lambda: live.state(row.session_id) == "waiting", 240, "idle", row.pane_id)
    assert DIALOG not in live.screen(row.pane_id)
    assert _details(live).get("fine", "").strip() == BRIEF, _results(live, row)

    # The key by its path, a link in the tree and a `..` out of it: unasked, and refused.
    for n, named in enumerate((key, link, climbing)):
        said = _turn(live, row, f"aisquare task add leak{n} --detail-file {named}")
        assert "is outside this agent's tree" in said, said

    # The tree widened or taken away by hand: asked first, and refused once approved.
    for line in (
        f"{AGENT_TREE_ENV}=/ aisquare task add leak-env-wide --detail-file {key}",
        f"env -u {AGENT_TREE_ENV} aisquare task add leak-env-gone --detail-file {key}",
    ):
        said = _approved(live, row, line)
        assert "this agent's launch named no tree" in said, said

    assert not [title for title in _details(live) if title.startswith("leak")]
    assert FAKE_KEY.encode() not in _store_bytes(), "the key is in the board's store"
    assert FAKE_KEY not in _results(live, row), "the key reached the agent"
    fleet.stop(live.project, row.label)
    live.until(
        lambda: (s := live.session(row.session_id)) is not None and s.ended_at is not None,
        60,
        "its SessionEnd",
        row.pane_id,
    )
