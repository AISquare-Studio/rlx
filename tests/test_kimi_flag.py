"""Kimi's switch (#127): ``[experimental] kimi``, beside the captain's and Remote's in Settings'
*Experimental*, off as 0.10.3 ships (the owner's call).

Off: ``accounts add --kimi`` and every re-key exit 2 with one line, *+ Add account* ▾ offers no
Kimi entry, a Kimi slot is in no automatic choice, and a launch onto one is refused with that
line. A home with a Kimi slot from before the switch reads as on, and is written so once, so
the upgrade cuts no one off. ``AISQUARE_EXPERIMENTAL_KIMI`` wins both ways. The suite runs with
Kimi on (``conftest.kimi_on``); each test here sets the variable, or takes it away so the
config and the home decide.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import Checkbox
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.ui.account_menus import KIMI
from aisquare.cli.ui.views.accounts import account_kinds
from aisquare.cli.ui.views.settings_captain import KimiToggle
from aisquare.core import claude_accounts as core
from aisquare.core import experimental
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.config import load_config, save_config
from aisquare.models import AccountsOverview, ClaudeInstall
from aisquare.services import account_provider, diagnostics
from aisquare.services import claude_accounts as service
from tests import test_ui_shell as ui_suite
from tests.test_captain_view import drive
from tests.test_kimi_accounts_usage import _kimi_slot
from tests.test_remote_flag import _experimental
from tests.test_ui_shell import Script

no_real_tmux = ui_suite.no_real_tmux
script = ui_suite.script

OFF = "Kimi is experimental and off"
"""How :func:`experimental.kimi_off` opens: every refusal's one line."""


@pytest.fixture
def decides(monkeypatch: pytest.MonkeyPatch) -> None:
    """No variable: the config, and the home while it is undecided, decide."""
    monkeypatch.delenv(experimental.KIMI_ENV, raising=False)


def _menu() -> list[str]:
    """*+ Add account* ▾'s entries, by what each adds."""
    claude = ClaudeInstall(installed=True, binary="/opt/bin/claude", version="2.1.266")
    return [kind.kind for kind in account_kinds(AccountsOverview(claude=claude, accounts=[]))]


def _decided() -> bool | None:
    return load_config().experimental.kimi


def _choose(value: bool | None) -> None:
    config = load_config()
    config.experimental.kimi = value
    save_config(config)


# --- the flag and the upgrade rule -----------------------------------------------------------


def test_a_fresh_home_reads_kimi_off_offers_no_kimi_entry_and_writes_nothing(
    fake_home: Path, decides: None
) -> None:
    """A Claude-only home: Kimi off, and the ▾ lists what a home without Kimi always did."""
    assert not experimental.kimi_set_up() and not experimental.kimi_enabled()
    assert KIMI not in _menu() and _menu()[0] == core.AGENT
    assert not experimental.settle_kimi() and _decided() is None


def test_a_home_with_a_kimi_slot_reads_on_and_is_written_so_once(
    fake_home: Path, decides: None
) -> None:
    """Set up before the switch: on, so the upgrade cuts no one off; a read writes nothing, and
    the settle writes ``true`` once."""
    _kimi_slot("a")
    assert experimental.kimi_set_up() and experimental.kimi_enabled() and KIMI in _menu()
    assert _decided() is None
    assert experimental.settle_kimi() and _decided() is True
    assert not experimental.settle_kimi(), "decided: never written again"


def test_an_off_the_person_chose_stays_off_on_a_home_with_a_kimi_slot(
    fake_home: Path, decides: None
) -> None:
    _kimi_slot("a")
    _choose(False)
    assert not experimental.kimi_enabled() and KIMI not in _menu()
    assert not experimental.settle_kimi() and _decided() is False


@pytest.mark.parametrize(
    ("variable", "chosen", "on"),
    [("1", False, True), ("0", True, False), ("yes", None, True), ("off", None, False)],
)
def test_the_variable_wins_both_ways(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, variable: str, chosen: bool | None, on: bool
) -> None:
    """Over a choice made, and over a home whose Kimi slot alone would read on."""
    _kimi_slot("a")
    _choose(chosen)
    monkeypatch.setenv(experimental.KIMI_ENV, variable)
    assert experimental.kimi_forced() is on and experimental.kimi_enabled() is on


# --- what off refuses ------------------------------------------------------------------------


@pytest.mark.parametrize("more", [[], ["--new"], ["--slot", "2"]])
def test_off_refuses_the_add_and_every_rekey_with_one_line(
    fake_home: Path, decides: None, more: list[str]
) -> None:
    """Exit 2 with :func:`experimental.kimi_off`, before any key is asked for or read."""
    kept = _kimi_slot("a")
    _choose(False)
    key = kept.config_dir / claude_provider.KEY_FILE
    before = key.read_bytes()
    result = CliRunner().invoke(
        cli, ["accounts", "add", "--kimi", "--key-file", "-", *more], input="sk-kimi-test-new\n"
    )
    assert result.exit_code == 2, result.output
    assert OFF in result.output and "experimental.kimi true" in result.output, result.output
    assert [a.slot for a in core.managed_accounts(core.AGENT)] == [kept.slot], "nothing made"
    assert key.read_bytes() == before, "no key replaced"


def test_off_a_kimi_slot_is_in_no_automatic_choice_and_a_launch_onto_one_is_refused(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opted in, it is an automatic pick while Kimi is on; off, it is none, and a flag naming
    it (``choose``) or a launch on its environment (``on_provider``) stops with the line. On
    again, both are as they were."""
    account = _kimi_slot("a", auto=True)
    routed = account_provider.of_account(account)
    assert routed is not None
    assert core.auto_selectable(account)

    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    assert not core.auto_selectable(account)
    with pytest.raises(service.KimiOff, match=OFF):
        service.choose(str(account.slot))
    with pytest.raises(claude_kimi.KimiOff, match=OFF):
        account_provider.on_provider([], {}, routed, agent=core.AGENT)

    monkeypatch.setenv(experimental.KIMI_ENV, "1")
    chosen = service.choose(str(account.slot)).account
    assert chosen is not None and chosen.slot == account.slot
    account_provider.on_provider([], {}, routed, agent=core.AGENT)


# --- doctor and Settings ---------------------------------------------------------------------


def test_doctor_says_kimi_is_experimental_and_off_in_its_one_row(
    fake_home: Path, decides: None
) -> None:
    row = diagnostics._experimental_check()
    assert row.name == "experimental" and row.status.value == "ok", row
    assert ", kimi off" in row.detail and "experimental.kimi true" in row.detail, row.detail


def test_doctor_says_a_kimi_slot_from_before_the_switch_reads_on(
    fake_home: Path, decides: None
) -> None:
    _kimi_slot("a")
    row = diagnostics._experimental_check()
    assert ", kimi on (set up before it had a switch)" in row.detail, row.detail


def test_settings_experimental_lists_kimi_and_its_box_writes_the_choice(
    script: Script, captain_off: None, decides: None
) -> None:
    """Off on a fresh home; a tick writes ``true``, which Kimi then reads."""

    async def body(pilot: Pilot[None]) -> tuple[bool, bool | None, bool]:
        section = await _experimental(pilot)
        box = section.query_one(KimiToggle).query_one(Checkbox)
        shown = box.value
        await pilot.click(box)
        await pilot.pause()
        return shown, _decided(), experimental.kimi_enabled()

    assert drive(body) == (False, True, True)


@pytest.mark.parametrize(
    "command",
    [
        ["accounts", "list"],
        ["--json", "accounts", "list"],
        ["accounts", "usage"],
        ["accounts", "default"],
        ["accounts", "add", "--help"],
    ],
)
def test_a_claude_only_home_says_the_same_with_kimi_undecided_as_on(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """A home with no Kimi slot and the switch unset reads off: every output is the one it gave
    while Kimi was always there, the ▾'s Kimi entry aside (tested above)."""
    runner = CliRunner()
    monkeypatch.delenv(experimental.KIMI_ENV, raising=False)
    assert not experimental.kimi_enabled()
    off = runner.invoke(cli, command)
    monkeypatch.setenv(experimental.KIMI_ENV, "1")
    on = runner.invoke(cli, command)
    assert off.exit_code == 0 and (off.exit_code, off.output) == (on.exit_code, on.output)
    assert _decided() is None, "nothing written"
