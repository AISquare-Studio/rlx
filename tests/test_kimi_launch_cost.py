"""A launch on a machine with no Kimi slot pays about what it paid before Kimi (task #115,
[KIMI][PERF]; the R2 hard review's S2, which R1 asked for too).

R2 counted a launch's marker stats, base against head: the provider lookup (``claude_provider.
_recorded``, through ``provider_of``) asked about each slot some twenty times a launch. The
one-second "not Kimi" answer (``NOT_KIMI_FRESH_NS``) holds an overview's asks to one stat a
slot (``tests/test_kimi_slots.py``). A launch is a process of its own, so each slot's marker is
read once whatever is kept, and on settled markers (every slot on a machine but one made in
the last two seconds) that first read stat'ed it once to compare with nothing kept and once
after the read. Now only the read's own stat is taken.

The test counts the launch's marker stats against the same launch with no lookup at all
(``_recorded`` answering ``None`` unread): at most one more a slot.
"""

from __future__ import annotations

from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import ClaudeAccount
from aisquare.services import agent_launch
from tests.test_kimi_slots import _marker_stats, clock
from tests.test_one_priority_order_across_agents import machine
from tests.test_usage_aware_accounts import _slot

__all__ = ["clock", "machine"]  # the fixtures, by name

SLOTS = 7


@pytest.fixture
def slots(machine: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[ClaudeAccount]:
    """Seven signed-in Anthropic slots, no Kimi one, and ``rlx launch``'s ``exec`` taken; the
    launch runs in a repository of its own."""
    monkeypatch.setattr(import_module("aisquare.cli.launch"), "_exec", Mock())
    monkeypatch.setattr(agent_launch, "executable", lambda selected: "/opt/bin/claude")
    accounts = [_slot(f"u{n}@example.com", f"tok-{n}") for n in range(SLOTS)]
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    return accounts


@pytest.fixture
def first_launch() -> Iterator[None]:
    """Nothing kept of any marker, as in the process a launch is."""
    provider._RECORDS.clear()
    yield
    provider._RECORDS.clear()


def _launch_stats(monkeypatch: pytest.MonkeyPatch, *, lookup: bool = True) -> int:
    """Marker stats of one ``rlx launch coder`` with nothing kept; with ``lookup`` off, the
    provider lookup answers ``None`` and reads nothing (the launch with no Kimi code in it)."""
    provider._RECORDS.clear()
    with monkeypatch.context() as scoped:
        if not lookup:
            scoped.setattr(provider, "_recorded", lambda marker: None)
        seen = _marker_stats(scoped)
        result = CliRunner().invoke(app, ["launch", "coder"])
        assert result.exit_code == 0, result.output
        return len(seen)


def test_a_launch_on_settled_anthropic_slots_reads_each_marker_once_for_its_provider(
    slots: list[ClaudeAccount],
    monkeypatch: pytest.MonkeyPatch,
    clock: list[int],
    first_launch: None,
) -> None:
    """R2 S2, measured on a machine whose slots were made before today: 50 marker stats a
    launch before Kimi, 64 after (two a slot). Now at most one a slot more than no lookup."""
    with_lookup = _launch_stats(monkeypatch)
    without = _launch_stats(monkeypatch, lookup=False)
    assert with_lookup - without <= SLOTS, (with_lookup, without)
    assert not any(provider.is_kimi(account) for account in slots)
