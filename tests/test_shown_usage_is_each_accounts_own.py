"""The usage figures rlx SHOWS are each account's own, by agent and number (AC2).

AC1 (#749) keyed every reading, pick, hold and limit mark by the account's agent and number
(``claude_accounts.AccountKey``). One ladder numbers every agent's accounts, so a Claude Code
account and a Codex account share a number only after a rollback to 0.9.2. The figures SHOWN
still went through maps by number (#6762, its MISLABEL ONLY paths), so where the two shared one,
a row could show the other agent's figure:

- the Accounts page's rows, its trends and its fleet line;
- ``accounts list --usage``;
- ``accounts usage``, its ``all`` row, its fleet line and the status line's ``fleet.json``;
- the sidebar's ``#N·NN%`` and the agent info line, one map over every agent's summaries
  (``limit_by_slot``).

Part one is the DIFFERENTIAL test: with Claude Code's accounts alone (the owner's setup), every
one of those shows what rc c21edfec showed, over usage levels, plans, signed-out slots, a disabled
account and live agents (AC1's scenarios, ``tests/test_a_shared_account_number_mixes_no_usage``).
The same harness ran on rc's code, and what it showed is
``fixtures/shown_usage/claude_code_only_rc_c21edfec.json``: each command's output, the page's rows
and lines, the sidebar's rows, and the requests each cost.

Part two shares numbers between the agents: one test per path, each failing on rc c21edfec.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static
from typer.testing import CliRunner

from aisquare.cli.app import app as cli_app
from aisquare.cli.ui.sidebar import AgentRow
from aisquare.core.store import store_session
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import claude_accounts as service
from tests.test_a_removed_slots_place_goes_with_it import ticking  # noqa: F401 - fixture
from tests.test_a_shared_account_number_mixes_no_usage import (  # noqa: F401 - fixtures, by name
    SCENARIOS,
    _machine,
    _words,
    installed,
    machine,
    work,
)
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import claude_on_path  # noqa: F401 - fixture, by name
from tests.test_ui_accounts import line, open_accounts
from tests.test_ui_shell import Script, card_for, drive, fleet_app, on_screen, settle, shown
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_usage_aware_accounts import _Usage

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script

RC_SHOWN = Path(__file__).parent / "fixtures" / "shown_usage" / "claude_code_only_rc_c21edfec.json"

#: The commands whose output is compared, as a person types them (``--json`` before the group).
COMMANDS: tuple[tuple[str, ...], ...] = (
    ("accounts", "list", "--usage"),
    ("--json", "accounts", "list", "--usage"),
    ("accounts", "usage"),
    ("--json", "accounts", "usage", "--summary"),
)


# --------------------------------------------------------------------------- part one: the table


def _masked(text: str, tmp: Path) -> str:
    """``text`` with the test's own directory as ``<tmp>``: the scratch home and the stand-in
    binaries live there, and its name is the test's, not rlx's."""
    for spelling in sorted({str(tmp), os.path.realpath(tmp)}, key=len, reverse=True):
        text = text.replace(spelling, "<tmp>")
    return text


#: A run of spaces: a table pads its columns to their widest cell, and a path's length is the
#: test's.
_PADDING = re.compile(r" {2,}")


def _lines(text: str, tmp: Path) -> list[str]:
    """``text``'s lines as compared: masked, each column gap two spaces, no trailing space."""
    return _words(_PADDING.sub("  ", line).rstrip() for line in _masked(text, tmp).splitlines())


def _fleet_record() -> dict[str, Any] | None:
    """The status line's ``fleet.json`` as ``accounts usage`` wrote it, its moment left out, and
    its labels by what they say (their keys are the scratch home's directories)."""
    path = service.statusline_dir() / service.STATUSLINE_FLEET_FILE
    if not path.is_file():
        return None
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    record.pop("updated_at", None)
    record["labels"] = sorted(record.get("labels", {}).values())
    path.unlink()
    return record


def _live_rows() -> list[FleetAgentStatus]:
    """The store's live fleet rows as the sidebar lists them, working."""
    with store_session() as store:
        rows = store.live_fleet_agents()
    return [FleetAgentStatus(agent=row, state="working") for row in rows]


def _shown(of: ProjectInfo, endpoint: _Usage, script: Script, tmp: Path) -> dict[str, Any]:
    """Every figure the paths #6762 names show on this machine, and the requests each cost.

    The commands run in a terminal wide enough that no path is folded across lines."""
    out: dict[str, Any] = {}

    def asked(key: str, answer: Any) -> None:
        out[key] = {"answer": answer, "requests": len(endpoint.calls)}
        endpoint.calls.clear()

    service.statusline_dir().mkdir(parents=True, exist_ok=True)  # so `accounts usage` writes one
    runner = CliRunner()
    for args in COMMANDS:
        result = runner.invoke(cli_app, list(args), env={"COLUMNS": "1000"})
        asked(" ".join(args), {"exit": result.exit_code, "out": _lines(result.stdout, tmp)})
        if args[-1] == "usage":
            asked("fleet.json", _fleet_record())
    script[of.id] = _live_rows()

    async def go(pilot: Pilot[None]) -> dict[str, Any]:
        app = fleet_app(pilot)
        await settle(app)  # the headroom read follows the first accounts frame
        sidebar = [on_screen(row).strip() for row in card_for(app, of.id).query(AgentRow)]
        view = await open_accounts(pilot)
        await settle(app)
        return {
            "sidebar": sidebar,
            "rows": {row.key: _words([line(view, row.key)])[0] for row in view.rows()},  # type: ignore[arg-type]
            "fleet line": _words([shown(view.query_one("#fleet-summary", Static))]),
            "age": _words([shown(view.query_one("#usage-age", Static))]),
        }

    for key, answer in drive(go).items():
        asked(f"ui {key}", answer)
    return out


def _recorded() -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(RC_SHOWN.read_text(encoding="utf-8"))
    return recorded


def test_the_table_is_rcs_table() -> None:
    """Every scenario has rc's figures recorded, and nothing recorded is left untested."""
    assert sorted(_recorded()) == sorted(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_with_claude_code_accounts_alone_every_figure_shown_is_rcs(
    name: str,
    machine: Path,  # noqa: F811
    work: ProjectInfo,  # noqa: F811
    script: Script,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """THE DIFFERENTIAL TEST (AC2's acceptance 1): rc c21edfec's figures, every one."""
    endpoint = _machine(SCENARIOS[name], work, monkeypatch)

    shown_now = _shown(work, endpoint, script, tmp_path)

    recorded = _recorded()[name]
    assert sorted(shown_now) == sorted(recorded)
    for key, answer in shown_now.items():
        assert answer == recorded[key], key
