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

import json
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Checkbox
from typer.testing import CliRunner

from aisquare.cli.app import app as cli
from aisquare.cli.ui import app as ui_app
from aisquare.cli.ui.account_menus import KIMI
from aisquare.cli.ui.views.accounts import account_kinds
from aisquare.cli.ui.views.settings_captain import KimiToggle
from aisquare.core import claude_accounts as core
from aisquare.core import experimental, paths
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.core.config import load_config, salvaged_kimi, save_config
from aisquare.models import AccountsOverview, ClaudeInstall
from aisquare.services import account_provider, diagnostics
from aisquare.services import claude_accounts as service
from tests import test_ui_shell as ui_suite
from tests.test_captain_view import drive
from tests.test_codex_device_sign_in import _claude_installed
from tests.test_kimi_accounts_usage import _kimi_slot
from tests.test_kimi_off_launches_as_rc_did import ANSI, _help_console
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


# --- #127's reopen: what off says of a Kimi slot (B1) --------------------------------------


def _opted_and_not(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """An opted-in Kimi slot and one not opted in, with Kimi off by the person's choice."""
    monkeypatch.delenv(experimental.KIMI_ENV, raising=False)
    opted, held = _kimi_slot("a", auto=True), _kimi_slot("b")
    _choose(False)
    return opted, held


def test_off_the_list_says_kimi_is_off_once_and_offers_no_opt_in(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's B1: "(auto off)" and "opt it in … use it now" on a slot already opted in,
    whose --account refuses. Off, each Kimi row reads "(Kimi off)" and the line says how to
    turn Kimi on, once; ``--json`` carries that line, and the opt-in it records."""
    opted, held = _opted_and_not(monkeypatch)
    text = CliRunner().invoke(cli, ["accounts", "list"], env={"COLUMNS": "250"}).output
    assert "(auto off)" not in text and "opt it in" not in text, text
    assert text.count("(Kimi off)") == 2 and text.count(OFF) == 1, text

    rows = {
        row["account"]["slot"]: row["provider"]
        for row in json.loads(CliRunner().invoke(cli, ["--json", "accounts", "list"]).output)[
            "accounts"
        ]
        if row.get("provider") is not None
    }
    assert {slot: row["kimi_off"] for slot, row in rows.items()} == {
        opted.slot: experimental.kimi_off(),
        held.slot: experimental.kimi_off(),
    }
    assert not any("enable" in row for row in rows.values())
    # No automatic pick takes either while off, as ``automatic`` is defined (the tester's N1);
    # ``kimi_off`` says why.
    assert rows[opted.slot]["automatic"] is False and rows[held.slot]["automatic"] is False


@pytest.mark.parametrize("verb", ["enable", "disable", "default"])
def test_off_enable_disable_and_default_on_a_kimi_slot_refuse_and_change_nothing(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    """``enable`` said "now in automatic selection" and ``disable`` "still usable with
    --account", neither true while off: each exits 2 with the line, the slot as it was."""
    opted, held = _opted_and_not(monkeypatch)
    for account in (opted, held):
        before = (core.opted_in(account), core.list_accounts())
        said = CliRunner().invoke(cli, ["accounts", verb, str(account.slot)])
        assert said.exit_code == 2 and OFF in said.output, said.output
        assert (core.opted_in(account), core.list_accounts()) == before
    as_json = CliRunner().invoke(cli, ["--json", "accounts", verb, str(opted.slot)])
    assert json.loads(as_json.output) == {
        "error": "kimi_off",
        "hint": experimental.kimi_off(),
    }


def test_on_enable_and_disable_on_a_kimi_slot_are_as_they_were(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = _kimi_slot("a")
    assert CliRunner().invoke(cli, ["accounts", "enable", str(account.slot)]).exit_code == 0
    assert core.opted_in(account) and core.auto_selectable(account)
    assert CliRunner().invoke(cli, ["accounts", "disable", str(account.slot)]).exit_code == 0
    assert not core.opted_in(account) and not core.auto_selectable(account)


def test_off_no_kimi_slot_is_held_so_a_launch_reads_as_on_a_home_without_one(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On, a launch whose only signed-in accounts are Kimi slots not opted in is refused
    (``HeldOut``: "opt it in"). Off, those words would contradict the switch: no Kimi slot is
    held, it is out."""
    account = _kimi_slot("a")
    accounts = core.managed_accounts(core.AGENT)
    monkeypatch.setattr(service, "signed_in_slots", lambda held: {a.slot for a in held})
    with pytest.raises(service.HeldOut):
        service._refuse_held_only(accounts, core.AGENT, ())
    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    service._refuse_held_only(accounts, core.AGENT, ())
    assert account.slot in {a.slot for a in accounts}


# --- the launch's --json says kimi_off (S1) ------------------------------------------------


def _stand_in_claude(monkeypatch: pytest.MonkeyPatch, cli_module: str = "launch") -> list[object]:
    """Claude Code installed, as the Kimi tests mark it on every OS (#828:
    ``test_codex_device_sign_in._claude_installed``; on Windows conftest puts no stand-in
    ``claude`` on PATH), and the command's ``exec`` taken: what it was handed, which a refused
    launch leaves empty."""
    _claude_installed(monkeypatch)
    started: list[object] = []
    monkeypatch.setattr(
        import_module(f"aisquare.cli.{cli_module}"), "_exec", lambda *a: started.append(a)
    )
    return started


NO_TMUX = pytest.mark.skipif(
    sys.platform == "win32", reason="fleet spawn needs tmux, which Windows has not: it stops there"
)


@pytest.mark.parametrize(
    "command",
    [
        ["launch", "coder", "--account"],
        pytest.param(["fleet", "spawn", "coder", "--account"], marks=NO_TMUX),
    ],
)
def test_a_json_launch_onto_a_kimi_slot_while_off_names_kimi_off_with_the_line(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """It said ``unknown_account`` for a slot that is there, and dropped the line. The fleet
    files every refusal of a spawn as its own ``fleet_error``, the line in it."""
    account = _kimi_slot("a", auto=True)
    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    started = _stand_in_claude(monkeypatch)
    said = CliRunner().invoke(cli, ["--json", *command, str(account.slot)])
    assert said.exit_code != 0 and not started
    payload = json.loads(said.output.strip().splitlines()[-1])
    assert experimental.kimi_off() in json.dumps(payload, ensure_ascii=False), payload
    assert payload["error"] == ("kimi_off" if command[0] == "launch" else "fleet_error"), payload


def test_accounts_run_on_a_kimi_slot_while_off_is_refused_with_the_line(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = _kimi_slot("a", auto=True)
    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    started = _stand_in_claude(monkeypatch, "accounts")
    said = CliRunner().invoke(cli, ["accounts", "run", str(account.slot)])
    assert said.exit_code != 0 and OFF in said.output and not started, said.output
    assert "Opening" not in said.output, "refused before it says it opens (the tester's N3)"


def test_a_json_team_bind_of_a_kimi_slot_while_off_names_kimi_off_with_the_line(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's N2: ``team bind``'s refusal, which no test caught."""
    account = _kimi_slot("a", auto=True)
    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    _stand_in_claude(monkeypatch)
    said = CliRunner().invoke(
        cli, ["--json", "team", "bind", "coder", "--account", str(account.slot)]
    )
    assert said.exit_code != 0, said.output
    assert json.loads(said.output.strip().splitlines()[-1]) == {
        "error": "kimi_off",
        "ref": str(account.slot),
        "hint": experimental.kimi_off(),
    }


# --- the resets keep Kimi's switch (B2) ----------------------------------------------------


#: (what the person chose, whether the home has a Kimi slot, how it reads after): each a case
#: where losing the choice would flip how Kimi reads. Undecided stays undecided.
KEPT = [(False, True, False), (True, False, True), (None, True, True)]
KEPT_IDS = ["off-on-a-kimi-home", "on-on-a-fresh-home", "undecided-on-a-kimi-home"]


def _decide(chosen: bool | None, kimi_home: bool) -> None:
    if kimi_home:
        _kimi_slot("a")
    _choose(chosen)


@pytest.mark.parametrize(("chosen", "kimi_home", "on"), KEPT, ids=KEPT_IDS)
def test_init_reinit_keeps_kimis_switch(
    fake_home: Path,
    decides: None,
    tmp_path: Path,
    chosen: bool | None,
    kimi_home: bool,
    on: bool,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    first = CliRunner().invoke(cli, ["init", "--local", "--yes", "--no-onboard", str(project)])
    assert first.exit_code == 0, first.output
    _decide(chosen, kimi_home)

    again = CliRunner().invoke(
        cli, ["init", "--reinit", "--yes", "--local", "--no-onboard", str(project)]
    )

    assert again.exit_code == 0, again.output
    assert _decided() is chosen and experimental.kimi_enabled() is on


@pytest.mark.parametrize(("chosen", "kimi_home", "on"), KEPT, ids=KEPT_IDS)
def test_reset_all_keeps_kimis_switch_and_a_file_with_only_it_holds_nothing_to_reset(
    fake_home: Path, decides: None, chosen: bool | None, kimi_home: bool, on: bool
) -> None:
    from aisquare.services import settings as settings_service

    _decide(chosen, kimi_home)
    settings_service.set_value("fleet.escape_key", "f11")

    backup = settings_service.reset_settings()

    assert backup is not None and "f11" in backup.read_text(encoding="utf-8")
    assert _decided() is chosen and experimental.kimi_enabled() is on
    assert settings_service.anything_to_reset() is False
    assert settings_service.reset_settings() is None


@pytest.mark.parametrize("command", [["config", "reset", "--yes"], ["init", "--reinit", "--yes"]])
def test_a_reset_of_a_broken_file_keeps_kimis_off_read_from_its_text(
    fake_home: Path, decides: None, tmp_path: Path, command: list[str]
) -> None:
    """The tester's B2: ``remote = false`` was kept and ``kimi = false`` lost, so the home
    read on again ("set up before it had a switch")."""
    _decide(False, kimi_home=True)
    config = load_config()
    config.experimental.remote = False
    save_config(config)
    path = paths.config_path()
    path.write_text(
        path.read_text(encoding="utf-8") + "\n[ui]\nthis is = not [toml\n", encoding="utf-8"
    )
    project = tmp_path / "project"
    project.mkdir()
    more = ["--local", "--no-onboard", str(project)] if command[0] == "init" else []

    reset = CliRunner().invoke(cli, [*command, *more])

    assert reset.exit_code == 0, reset.output
    assert _decided() is False and load_config().experimental.remote is False
    assert experimental.kimi_enabled() is False


def test_kimis_switch_is_salvaged_from_its_own_table_alone() -> None:
    assert salvaged_kimi(b"[ui]\nkimi = true\n[experimental]\nkimi = false # off\n") is False
    assert salvaged_kimi(b"[experimental]\nremote = true\n[ui]\nkimi = true\n") is None
    assert salvaged_kimi(b"[ experimental ]\n  kimi = true\n\xff[oops\n") is True


# --- the help says Kimi only while it is on (B3) --------------------------------------------

KIMI_OPTIONS = ("--kimi", "--key-file", "--region", "--model", "--slot", "--new")


def test_add_help_shows_kimi_and_its_options_only_while_kimi_is_on(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off, ``accounts add --help`` reads as 0.10.3's (word for word:
    ``tests/test_kimi_off_launches_as_rc_did.py``); on, as before the switch. Drawn unstyled on
    one console, so CI's forced terminal splits no option's name (round 3), and the on half is
    asked first: the off half's "none of them" means something only once each is found on."""
    _help_console(monkeypatch)

    def helped(switch: str) -> str:
        monkeypatch.setenv(experimental.KIMI_ENV, switch)
        result = CliRunner().invoke(cli, ["accounts", "add", "--help"])
        assert result.exit_code == 0, result.output
        return ANSI.sub("", result.output)

    on = helped("1")
    assert [o for o in KIMI_OPTIONS if o in on] == list(KIMI_OPTIONS) and "Kimi" in on, on
    off = helped("0")
    assert "Kimi" not in off and not [o for o in KIMI_OPTIONS if o in off], off
    assert "--agent" in off and "--browser" in off


# --- the four gates the tester found untested (S2) ------------------------------------------


def test_config_list_and_get_show_kimi_as_it_reads(fake_home: Path, decides: None) -> None:
    runner = CliRunner()
    got = ["config", "get", "experimental.kimi"]
    assert runner.invoke(cli, got).output.split("=")[-1].strip() == "false"
    assert "kimi = false" in runner.invoke(cli, ["config", "list"]).output
    _kimi_slot("a")
    assert runner.invoke(cli, got).output.split("=")[-1].strip() == "true"
    assert "kimi = true" in runner.invoke(cli, ["config", "list"]).output
    assert _decided() is None, "a read writes nothing"


def test_the_apps_start_settles_a_kimi_home_once(
    fake_home: Path, decides: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``ui_app._run_registered``, the app's start, writes ``true`` for a home with a Kimi slot
    from before the switch, as it does Remote's; a stand-in app runs."""

    class _App:
        def __init__(self, **_options: Any) -> None:
            self.hand_off = None
            self.unsaved: list[str] = []

        def run(self) -> None:
            return None

    monkeypatch.setattr(ui_app, "FleetApp", _App)
    monkeypatch.setattr(import_module("aisquare.core.terminal_app"), "remember", lambda: None)
    _kimi_slot("a")
    assert _decided() is None
    ui_app._run_registered(None, {})
    assert _decided() is True


def test_a_launch_in_a_kimi_pane_while_off_is_refused_before_anything_starts(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No account chosen, so it would run on the slot the pane's ``CLAUDE_CONFIG_DIR`` names:
    refused with the line, as ``--account`` naming that slot is."""
    account = _kimi_slot("a", auto=True)
    monkeypatch.setenv(experimental.KIMI_ENV, "0")
    monkeypatch.setenv(core.CONFIG_DIR_VAR, str(account.config_dir))
    monkeypatch.setattr(
        service, "choose", lambda *a, **k: service.AccountChoice(account=None, source=None)
    )
    started = _stand_in_claude(monkeypatch)
    said = CliRunner().invoke(cli, ["--json", "launch", "coder"])
    assert said.exit_code != 0 and not started, said.output
    assert json.loads(said.output.strip().splitlines()[-1]) == {
        "error": "kimi_off",
        "hint": experimental.kimi_off(),
    }
