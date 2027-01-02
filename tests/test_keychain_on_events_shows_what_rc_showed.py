"""Reading the Keychain on events changes no figure shown (AC4's differential).

AC4 reads each account's Keychain item when something can have changed it, where rc b545777b
read it every ten seconds (tests/test_keychain_read_on_events.py counts them). WHEN an item is
read must change nothing a person sees. So, on a Mac (the ``security`` stand-in holding each
slot's login, the platform's Keychain switched on), with the readings scripted, every figure is
compared to what rc b545777b showed on the same machine:

- ``accounts list --usage``, as text and ``--json``;
- ``accounts usage`` as text, ``--json --summary``, and the status line's ``fleet.json``;
- the sidebar's agent rows, and the Accounts page's rows, fleet line and age line;

with the requests each cost, over AC1's sixteen machines (usage levels, plans, signed-out slots,
a disabled account, live agents: ``tests/test_a_shared_account_number_mixes_no_usage``). The same
file ran on rc's code twice, byte-identical, and what it showed is
``fixtures/keychain_reads/shown_rc_b545777b.json``. The surfaces #106 redrew (its Accounts page
for every agent: ``accounts usage``'s plan column, the page's rows and fleet line) are compared
with its recording, ``fixtures/keychain_reads/shown_106.json``, and with rc's recording byte for
byte once those three layout changes are undone
(:func:`tests.test_shown_usage_is_each_accounts_own.rcs_words_missed`, #118): every word, figure
and request on them is rc's, as on every other surface, and their figures are rc's row by row
(:func:`tests.test_shown_usage_is_each_accounts_own.rcs_figures_missed`).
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
from aisquare.core import claude_accounts as core
from aisquare.core.store import store_session
from aisquare.models import FleetAgentStatus, ProjectInfo
from aisquare.services import claude_accounts as service
from aisquare.statusline import FLEET_FILE
from tests.ic1_marks import as_drawn_now
from tests.test_a_shared_account_number_mixes_no_usage import (  # noqa: F401 - fixtures, by name
    SCENARIOS,
    _machine,
    _words,
    installed,
    machine,
    work,
)
from tests.test_claude_keychain import POSIX_ONLY, FakeKeychain
from tests.test_claude_keychain import keychain as _keychain
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import claude_on_path  # noqa: F401 - fixture, by name
from tests.test_shown_usage_is_each_accounts_own import (
    LAYOUT_CHANGES,
    LEFT_IN_PLACE,
    REDRAWN,
    WORD_CHANGES,
    WordChange,
    rcs_figures_missed,
    rcs_words_missed,
    with_kimi_code_offered,
)
from tests.test_ui_accounts import line, open_accounts
from tests.test_ui_shell import Script, card_for, drive, fleet_app, on_screen, settle, shown
from tests.test_ui_shell import no_real_tmux as _no_real_tmux
from tests.test_ui_shell import script as _script
from tests.test_usage_aware_accounts import _Usage

#: Re-exported so pytest collects them here (the guard is autouse there, and here).
no_real_tmux = _no_real_tmux
script = _script
keychain = _keychain

pytestmark = POSIX_ONLY  # the stand-in is a POSIX script, as /usr/bin/security is a program

RC_SHOWN = Path(__file__).parent / "fixtures" / "keychain_reads" / "shown_rc_b545777b.json"
SHOWN_106 = RC_SHOWN.with_name("shown_106.json")
"""What the surfaces #106 redrew (:data:`REDRAWN`) show, by this harness, with each login in
its Keychain item."""

#: The commands whose output is compared, as a person types them (``--json`` before the group).
COMMANDS: tuple[tuple[str, ...], ...] = (
    ("accounts", "list", "--usage"),
    ("--json", "accounts", "list", "--usage"),
    ("accounts", "usage"),
    ("--json", "accounts", "usage", "--summary"),
)


def _in_the_keychain(item: FakeKeychain) -> int:
    """Each slot's login moved into its Keychain item, as Claude Code keeps it on a Mac: the
    item holds the file's JSON, and the file is gone. How many were moved."""
    moved = 0
    for account in [core.default_account(), *core.all_managed_accounts()]:
        path = core.credentials_path(account)
        if path.is_file():
            item.put(core.keychain_service(account), stdout=path.read_text(encoding="utf-8"))
            path.unlink()
            moved += 1
    return moved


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
    path = service.statusline_dir() / FLEET_FILE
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
    """Every figure the commands, the sidebar and the Accounts page show on this machine, and
    the requests each cost. The commands run in a terminal wide enough that no path folds."""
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


def _recorded(path: Path = RC_SHOWN) -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return recorded


def test_the_table_is_rcs_table() -> None:
    """Every scenario has rc's figures recorded, and nothing recorded is left untested; #106's
    recording has each scenario's redrawn surfaces, and those alone."""
    assert sorted(_recorded()) == sorted(SCENARIOS)
    redrawn = _recorded(SHOWN_106)
    assert sorted(redrawn) == sorted(SCENARIOS)
    assert all(sorted(shown) == sorted(REDRAWN) for shown in redrawn.values())


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_what_106_redrew_shows_rcs_figures(name: str) -> None:
    """With each login in its Keychain item, the surfaces #106 redrew show rc b545777b's
    figures, row by row, and ask as many times."""
    assert rcs_figures_missed(_recorded()[name], _recorded(SHOWN_106)[name]) == []


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_what_106_redrew_is_rcs_once_its_layout_is_undone(name: str) -> None:
    """With each login in its Keychain item, the surfaces #106 redrew are rc b545777b's, every
    word, figure and request, once its three layout changes are undone (#118)."""
    assert rcs_words_missed(_recorded()[name], _recorded(SHOWN_106)[name]) == []


@pytest.mark.parametrize("change", WORD_CHANGES, ids=lambda change: change.says)
def test_a_word_changed_on_a_redrawn_surface_is_not_rcs(change: WordChange) -> None:
    """The control: each of the #106 tester's word changes W1-W9 (made in this recording,
    where they passed at d00012b72), and the opening's count, reads as a difference from rc on
    its own surface alone."""
    rc, redrawn = _recorded()[change.scenario], _recorded(SHOWN_106)[change.scenario]
    assert rcs_words_missed(rc, redrawn) == [], "unchanged, it is rc's"
    assert rcs_words_missed(rc, change.made(redrawn)) == [change.surface], change.says


@pytest.mark.parametrize("change", LAYOUT_CHANGES)
def test_a_layout_change_left_in_place_is_not_rcs(change: str) -> None:
    """The knock-out: each of the three undoes is needed on every machine."""
    others = [other for other in LAYOUT_CHANGES if other != change]
    for name in sorted(SCENARIOS):
        rc, redrawn = _recorded()[name], _recorded(SHOWN_106)[name]
        assert rcs_words_missed(rc, redrawn, undone=others) == LEFT_IN_PLACE[change], name
        assert rcs_words_missed(rc, redrawn, undone=()) == list(REDRAWN), name


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_reading_the_keychain_on_events_every_figure_shown_is_rcs(
    name: str,
    machine: Path,  # noqa: F811
    work: ProjectInfo,  # noqa: F811
    script: Script,
    keychain: FakeKeychain,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """THE DIFFERENTIAL (AC4's acceptance 2): rc b545777b's figures, every one, with each
    login in its Keychain item; on the surfaces #106 redrew, its recording, and rc's words once
    its layout is undone (#118)."""
    endpoint = _machine(SCENARIOS[name], work, monkeypatch)
    moved = _in_the_keychain(keychain)

    shown_now = _shown(work, endpoint, script, tmp_path)

    assert moved == sum(1 for slot in SCENARIOS[name].slots if slot.signed == "in")
    assert keychain.calls(), "the control: the logins were read from the Keychain"
    # rc's sidebar rows with the marks IC1 drew since (``tests.ic1_marks``): its figures and
    # words are compared, and its emoji were redrawn on purpose.
    # Kimi Code is offered since (``with_kimi_code_offered``).
    recorded = as_drawn_now({**_recorded()[name], **_recorded(SHOWN_106)[name]})
    recorded = with_kimi_code_offered(recorded)
    assert sorted(shown_now) == sorted(recorded)
    for key, answer in shown_now.items():
        assert answer == recorded[key], key
    assert rcs_words_missed(as_drawn_now(_recorded()[name]), shown_now) == []
