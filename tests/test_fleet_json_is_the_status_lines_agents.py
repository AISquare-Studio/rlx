"""``fleet.json`` is the room across the accounts of the agent whose sessions print rlx's
status line, and no other agent's read writes it (task #9, after the review of #980).

The file is one. ``asq-statusline`` prints its figure in a Claude Code session as ``fleet 90%
left``, with how many accounts, and names the session's account from its labels. Every
agent's accounts are read in turn (the sidebar's read, the service's tick for the tray,
``accounts usage`` over them all), and each read wrote the file: the last one won, so a Kimi
Code read left Kimi Code's figure, count and labels in Claude Code's status line.

Whose file it is is the agent's own answer (``AgentAccounts.status_line``), never its name.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.models import ClaudeAccount, ClaudeUsage
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import service_host
from aisquare.statusline import FLEET_FILE

CLAUDE_CODE = accounts_service.AGENT
OTHERS = ("codex", "kimi")
USED = {CLAUDE_CODE: 10.0, "codex": 70.0, "kimi": 40.0}
"""The five-hour window's share used that each agent's accounts read here."""


def _fleet_file() -> Path:
    return accounts_service.statusline_dir() / FLEET_FILE


def fleet_json() -> dict[str, Any]:
    written: dict[str, Any] = json.loads(_fleet_file().read_text(encoding="utf-8"))
    return written


@pytest.fixture
def machine(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[ClaudeAccount]]:
    """Claude Code's accounts (the plain one and two numbered) and one of each other agent,
    every one signed in, enabled and read at its agent's :data:`USED`; the status line
    installed (its directory is there)."""
    core.create_account()
    core.create_account()
    for agent in OTHERS:
        core.create_account(agent)
    listed = accounts_service.list_accounts()
    accounts = {
        agent: [account for account in listed if account.agent == agent]
        for agent in (CLAUDE_CODE, *OTHERS)
    }
    assert [len(accounts[agent]) for agent in (CLAUDE_CODE, *OTHERS)] == [3, 1, 1], listed
    monkeypatch.setattr(
        accounts_service,
        "usage",
        lambda account, **_: ClaudeUsage(available=True, session_percent=USED[account.agent]),
    )
    monkeypatch.setattr(
        accounts_service,
        "signed_in_slots",
        lambda listed, **_: {account.slot for account in listed},
    )
    monkeypatch.setattr(core, "auto_selectable", lambda account: True)
    accounts_service.statusline_dir().mkdir(parents=True, exist_ok=True)
    return accounts


def _is_claude_codes(written: dict[str, Any], accounts: dict[str, list[ClaudeAccount]]) -> None:
    assert (written["accounts"], written["percent_left"]) == (3, 90.0), written
    named = {path for path in written["labels"] if path}
    assert named == {os.path.realpath(a.config_dir) for a in accounts[CLAUDE_CODE]}, written


@pytest.mark.parametrize("other", OTHERS)
def test_a_read_of_another_agents_accounts_leaves_the_file_as_claude_codes_read_wrote_it(
    machine: dict[str, list[ClaudeAccount]], other: str
) -> None:
    accounts_service.read_fleet_headroom(agent=CLAUDE_CODE)
    before = _fleet_file().read_text(encoding="utf-8")
    _is_claude_codes(fleet_json(), machine)

    summary = accounts_service.read_fleet_headroom(agent=other)

    # The read is the other agent's own, for its line and its room in the tray.
    assert (summary.usable, summary.percent_left) == (1, 100.0 - USED[other])
    assert _fleet_file().read_text(encoding="utf-8") == before, "another agent's read wrote it"


@pytest.mark.parametrize("other", OTHERS)
def test_another_agents_read_alone_writes_no_file(
    machine: dict[str, list[ClaudeAccount]], other: str
) -> None:
    """Nothing is better than another agent's figure: the status line leaves the fleet's part
    out where there is no file."""
    accounts_service.read_fleet_headroom(agent=other)
    accounts_service.read_fleet_headroom(machine[other])

    assert not _fleet_file().exists()


def test_the_services_tick_over_every_agent_leaves_claude_codes_figure(
    machine: dict[str, list[ClaudeAccount]],
) -> None:
    """The service reads each agent's accounts in turn, by name: Claude Code's are not last."""
    part = service_host.UsagePart(out_of_reach=lambda: False)
    part.start_part()

    part.tick_part()

    _is_claude_codes(fleet_json(), machine)


def test_the_writer_names_and_weighs_no_other_agents_account(
    machine: dict[str, list[ClaudeAccount]],
) -> None:
    """``accounts usage`` reads every agent's accounts at once, and its ``all`` row weighs them
    all (``tests/test_shown_usage_is_each_accounts_own.py`` has the command itself). What it
    hands the file's writer is the status line's agent's accounts; given more, the writer
    still names none of another agent's."""
    everyone = [account for listed in machine.values() for account in listed]
    readings = accounts_service.usage_by_account(everyone)
    printed = accounts_service.statusline_accounts(everyone)
    assert printed == machine[CLAUDE_CODE]

    accounts_service.write_statusline_fleet(
        accounts_service.fleet_headroom_by_account(printed, readings), everyone, readings=readings
    )

    _is_claude_codes(fleet_json(), machine)
    accounts_service.write_statusline_fleet(
        accounts_service.fleet_headroom_by_account(everyone, readings),
        [account for account in everyone if account.agent != CLAUDE_CODE],
        readings=readings,
    )
    _is_claude_codes(fleet_json(), machine)


def test_whose_file_it_is_is_the_agents_own_answer_never_its_name(
    machine: dict[str, list[ClaudeAccount]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent whose sessions print the status line has the file, whichever it is."""
    other = OTHERS[0]
    monkeypatch.setattr(type(core.kind(CLAUDE_CODE)), "status_line", False)
    monkeypatch.setattr(type(core.kind(other)), "status_line", True)

    accounts_service.read_fleet_headroom(agent=CLAUDE_CODE)
    assert not _fleet_file().exists()
    accounts_service.read_fleet_headroom(agent=other)

    written = fleet_json()
    assert (written["accounts"], written["percent_left"]) == (1, 100.0 - USED[other])
    assert list(written["labels"]) == [os.path.realpath(machine[other][0].config_dir)]
    assert (
        accounts_service.statusline_accounts(
            [account for listed in machine.values() for account in listed]
        )
        == machine[other]
    )
