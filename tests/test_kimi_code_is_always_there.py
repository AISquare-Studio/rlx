"""Kimi Code is an agent like Claude Code and Codex: no switch, no mark, offered everywhere.

Until 0.10.8 it shipped behind ``[experimental] kimi``. That setting and its variable mean nothing
now, whatever they say, and a home where it was off gains an offer alone: no account, no hook, no
file, and no launch that lands on it by itself.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views import settings_captain
from aisquare.cli.ui.views.accounts import account_kinds, name_text
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts, config, experimental, kimi_accounts, program
from aisquare.core.agent_adapters import (
    adapters,
    claude_kimi,
    get_adapter,
    kimi_routing,
    offered,
    requested_adapter,
    stage_mark_of,
    switch_environment,
)
from aisquare.core.agent_adapters.types import staged_label
from aisquare.core.config import load_config, save_config
from aisquare.models import ClaudeAccount
from aisquare.services import agent_launch, diagnostics
from aisquare.services import claude_accounts as accounts_service
from tests import fakebin, rendered
from tests.test_kimi_cli_accounts import _sign_in
from tests.test_kimi_upgrade_path import FAKE_KEY, GENERATIONS, old_slot

KIMI = "kimi"
OLD_ENV = "AISQUARE_EXPERIMENTAL_KIMI"


def _written(home: Path, text: str) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    path = home / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


# --- the setting that was ------------------------------------------------------------------------


@pytest.mark.parametrize("variable", [None, "0", "1", "typo"])
@pytest.mark.parametrize("said", [None, "false", "true", '"banana"', "[1, 2]"])
def test_whatever_the_old_setting_says_kimi_code_is_there(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch, said: str | None, variable: str | None
) -> None:
    _written(isolated_home, f"[experimental]\nkimi = {said}\n" if said is not None else "")
    monkeypatch.delenv(OLD_ENV, raising=False)
    if variable is not None:
        monkeypatch.setenv(OLD_ENV, variable)
    load_config()  # a value no release ever wrote is no reason to refuse the file
    assert offered(KIMI) and requested_adapter(KIMI).id == KIMI
    assert KIMI in {adapter.id for adapter in adapters()}
    assert KIMI in claude_accounts.account_agents()
    assert agent_launch.resolve(agent=KIMI).adapter.id == KIMI
    assert switch_environment(get_adapter(KIMI)) == {}, "no window carries the variable on"


@pytest.mark.parametrize("said", ["false", "true"])
def test_a_save_keeps_the_old_setting_for_a_way_back(
    isolated_home: Path, runner: CliRunner, said: str
) -> None:
    """0.10.7 reads it: what the person chose there is there again after a way back, and no
    save of this release turns it on or off."""
    path = _written(isolated_home, f"[experimental]\nkimi = {said}\n")
    assert runner.invoke(app, ["config", "set", "capture.enabled", "false"]).exit_code == 0
    save_config(load_config())
    kept = config._parse_toml(path.read_bytes())["experimental"]
    assert kept == {"kimi": said == "true"}


def test_the_steps_an_older_guide_names_say_it_is_not_needed_and_fail_nothing(
    isolated_home: Path, runner: CliRunner
) -> None:
    path = _written(isolated_home, "[experimental]\nkimi = false\n")
    before = path.read_bytes()
    line = f"experimental.kimi: {experimental.OUTGROWN['experimental.kimi']}"
    for words in (["set", "experimental.kimi", "true"], ["get", "experimental.kimi"]):
        answered = runner.invoke(app, ["config", *words])
        assert (answered.exit_code, answered.output.strip()) == (0, line), words
    asked = runner.invoke(app, ["--json", "config", "get", "experimental.kimi"])
    assert json.loads(asked.stdout) == {"experimental.kimi": None}
    assert path.read_bytes() == before

    gone = runner.invoke(app, ["config", "unset", "experimental.kimi"])
    assert (gone.exit_code, gone.output.strip()) == (0, line)
    assert "kimi" not in path.read_text(encoding="utf-8")
    listed = runner.invoke(app, ["config", "list"]).output
    assert "opencode = false" in listed and not re.search(r"^kimi\b", listed, re.MULTILINE)


# --- its name ------------------------------------------------------------------------------------


def test_its_name_carries_no_mark_and_settings_has_no_box_for_it(runner: CliRunner) -> None:
    kimi = get_adapter(KIMI)
    assert (kimi.release_stage, staged_label(kimi), stage_mark_of(KIMI)) == (
        "stable",
        "Kimi Code",
        "",
    )
    assert kimi.capabilities.experimental is None
    assert [switch.key for switch in experimental.BOXED] == ["opencode"]
    assert "Kimi" not in str(settings_captain.TITLE)
    assert "kimi" not in diagnostics._experimental_check().detail.lower()
    (entry,) = [kind for kind in account_kinds(None) if kind.kind == KIMI]
    assert entry.shown == "Kimi Code"


def test_the_helps_list_its_commands_in_plain_words(runner: CliRunner) -> None:
    """Read by the commands a panel lists, its escapes stripped: on GitHub Actions typer draws a
    terminal's colours, so a command's name has no plain space beside it."""

    def commands(output: str) -> set[str]:
        plain = rendered.ANSI.sub("", output)
        return set(re.findall(r"^│ ([a-z][a-z-]*) ", plain, re.MULTILINE))

    listed = runner.invoke(app, ["accounts", "--help"], terminal_width=120)
    assert {"list", "add", "remove", "workspace"} <= commands(listed.output)
    assert "Claude Code, Codex and Kimi Code accounts" in rendered.plain(listed.output)
    hooks = runner.invoke(app, ["hook", "--help"], terminal_width=120)
    assert {"session-start", "stop", "event", "kimi-asks"} <= commands(hooks.output)
    said = rendered.plain(runner.invoke(app, ["hook", "kimi-asks", "--help"]).output)
    assert "Kimi Code's check before a Bash command: a force push" in said and "``" not in said


# --- a home where it was off ---------------------------------------------------------------------


def _everything(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_a_home_where_it_was_off_gains_an_offer_and_nothing_else(
    isolated_home: Path,
    fake_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    """Kimi Code installed and signed in by the person's own hand, for themselves, and rlx told
    nothing of it: listed as one to add, and otherwise as it was."""
    _written(isolated_home, "[experimental]\nkimi = false\n")
    own = fake_home / ".kimi-code"
    monkeypatch.setenv(kimi_accounts.HOME_VAR, str(own))
    _sign_in(own, "theirs")
    before = _everything(own)
    bare = tmp_path / "bare-bin"
    bare.mkdir()
    monkeypatch.setenv("PATH", str(bare))
    for binary in ("claude", KIMI):
        fakebin.executable_fake(bare, binary, posix="exit 0", windows="exit /b 0")

    for words in (["accounts"], ["--json", "accounts", "list"], ["doctor"], ["agents", "list"]):
        runner.invoke(app, words)
    overview = accounts_service.overview()

    assert overview.installs[KIMI].installed, "offered"
    assert [status.account.agent for status in overview.accounts] == ["claude-code"]
    assert _everything(own) == before, "its own home is as the person left it"
    assert not agent_core.hooks_installed(KIMI, own)
    assert not claude_accounts.accounts_root(KIMI).exists(), "no folder for its accounts"
    assert agent_launch.resolve("coder").adapter.id == "claude-code"
    assert "kimi = false" in (isolated_home / "config.toml").read_text(encoding="utf-8")


def test_an_account_of_it_waits_for_the_person_before_any_automatic_pick(fake_home: Path) -> None:
    """Decision 100, switch or no switch: a Kimi plan is spent only where its owner said."""
    account = claude_accounts.create_account(KIMI)
    assert claude_accounts.needs_opt_in(account) and not claude_accounts.auto_selectable(account)


# --- an account enabled in an earlier rlx --------------------------------------------------------


def _enabled_in_0_10_7(config_dir_of: int = 1) -> list[ClaudeAccount]:
    """Accounts as 0.10.7's ``accounts enable`` left them: its one mark, and no other."""
    found = []
    for at in range(config_dir_of):
        account = claude_accounts.create_account(KIMI)
        _sign_in(account.config_dir, f"earlier-{at}")
        _mark(account, {claude_kimi.AUTO_FIELD: True})
        found.append(account)
    return found


def _mark(account: ClaudeAccount, more: dict[str, object]) -> None:
    marker = account.config_dir / claude_accounts.MARKER
    held = json.loads(marker.read_text(encoding="utf-8"))
    marker.write_text(json.dumps({**held, **more}), encoding="utf-8")


def _marks(account: ClaudeAccount) -> set[str]:
    held = json.loads((account.config_dir / claude_accounts.MARKER).read_text(encoding="utf-8"))
    return {claude_kimi.AUTO_FIELD, claude_kimi.AGAIN_FIELD} & set(held)


def _row_says(account: ClaudeAccount) -> str:
    (status,) = [
        status
        for status in accounts_service.overview().accounts
        if (status.account.agent, status.account.slot) == (account.agent, account.slot)
    ]
    return name_text(status).plain


def test_a_new_account_says_that_it_is_not_enabled_until_it_is(
    fake_home: Path, runner: CliRunner
) -> None:
    """tester-108's walk: signed in and in the list, and nothing said that rlx does not pick it by
    itself. The list marks it and names the command, its JSON too, and the page's row says it; a
    Claude Code account beside it waits for nobody and says nothing."""
    beside = claude_accounts.create_account()
    account = claude_accounts.create_account(KIMI)
    _sign_in(account.config_dir, "a-new-one")

    def listed() -> tuple[str, dict[str, Any]]:
        shown = rendered.plain(runner.invoke(app, ["accounts"], terminal_width=300).output)
        rows = json.loads(runner.invoke(app, ["--json", "accounts", "list"]).output)["accounts"]
        (own,) = [row for row in rows if row["account"]["agent"] == KIMI]
        assert not [row for row in rows if row is not own and "enable" in row], rows
        return shown, own

    line = f"account {account.slot} on Kimi Code is out of automatic selection until you opt it in"
    enable = program.words("accounts", "enable", str(account.slot))
    shown, row = listed()
    assert f"{line}: {enable};" in shown and shown.count("(auto off)") == 1, shown
    assert row["enable"] == enable
    assert "\nnot enabled" in _row_says(account) and "not enabled" not in _row_says(beside)

    assert runner.invoke(app, ["accounts", "enable", str(account.slot)]).exit_code == 0
    shown, row = listed()
    assert line not in shown and "(auto off)" not in shown and "enable" not in row
    assert "not enabled" not in _row_says(account)
    assert runner.invoke(app, ["accounts", "disable", str(account.slot)]).exit_code == 0
    shown, _ = listed()
    assert "(disabled)" in shown and "(auto off)" not in shown
    assert "\ndisabled" in _row_says(account) and "not enabled" not in _row_says(account)


def test_the_persons_own_kimi_code_is_enabled_and_disabled_as_an_account_rlx_made_is(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    """tester-108's walk: signed in with ``kimi login`` and connected, ``rlx accounts enable`` ended
    with 1, as rlx's mark was to go into a file that only a home it made has. The mark is in rlx's
    own home, and the person's is as it was."""
    monkeypatch.delenv(kimi_accounts.HOME_VAR, raising=False)
    own = fake_home / ".kimi-code"
    _sign_in(own, "theirs")
    assert agent_core.install_hooks(KIMI, own)
    before = _everything(own)
    (account,) = [
        status.account
        for status in accounts_service.overview().accounts
        if status.account.agent == KIMI
    ]
    assert account.config_dir == own and not account.managed
    kept = claude_accounts.accounts_root(KIMI) / claude_accounts.PLAIN_MARKER

    def picked() -> bool:
        assert accounts_service.auto_pickable([account]) in ([account], [])
        return bool(accounts_service.auto_pickable([account]))

    assert not picked() and "\nnot enabled" in _row_says(account) and not kept.exists()
    for _ in range(2):  # again after it was taken back
        enabled = runner.invoke(app, ["accounts", "enable", str(account.slot)])
        assert enabled.exit_code == 0, enabled.output
        assert picked() and "enabled" not in _row_says(account)
        assert json.loads(kept.read_text(encoding="utf-8"))[claude_kimi.AUTO_FIELD] is True
        disabled = runner.invoke(app, ["accounts", "disable", str(account.slot)])
        assert disabled.exit_code == 0, disabled.output
        assert not picked() and "\ndisabled" in _row_says(account)
    assert kept.is_file(), "what 0.10.7 asks of it: that it is there"
    assert _everything(own) == before
    assert not (own / claude_accounts.MARKER).exists()


def test_enable_on_a_login_without_rlxs_hooks_says_so_and_names_the_command(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    """The review of KM1: enabled, the person's own login is picked, and a start there is refused,
    as no launch connects a home that rlx did not make. One rlx made is connected by its launch."""
    monkeypatch.delenv(kimi_accounts.HOME_VAR, raising=False)
    own = fake_home / ".kimi-code"
    _sign_in(own, "theirs")
    slot = str(kimi_accounts.PLAIN_SLOT)

    def said(verb: str, ref: str) -> str:
        result = runner.invoke(app, ["accounts", verb, ref], terminal_width=300)
        assert result.exit_code == 0, result.output
        return rendered.plain(result.output)

    missing = f"rlx's hooks are not in {own}"
    connect = program.words("agents", "connect", KIMI, "--config-dir", str(own))
    enabled = said("enable", slot)
    assert missing in enabled and enabled.rstrip().endswith(connect), enabled
    assert missing not in said("disable", slot)
    assert said("enable", slot) == enabled
    default = said("default", slot)  # the other way to enable it
    assert missing in default and default.rstrip().endswith(connect), default
    assert agent_core.install_hooks(KIMI, own)
    assert "hooks" not in said("enable", slot)
    made = claude_accounts.create_account(KIMI)
    _sign_in(made.config_dir, "made-by-rlx")
    assert "hooks" not in said("enable", str(made.slot))


@pytest.mark.parametrize("damaged", ["", "[]"])
def test_an_enable_that_a_damaged_mark_keeps_from_counting_is_refused(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner, damaged: str
) -> None:
    """The review of KM1: it said "now in automatic selection", and no pick took the account. The
    refusal names the file, and what it says to do works. The machine's default enables too."""
    monkeypatch.delenv(kimi_accounts.HOME_VAR, raising=False)
    own = fake_home / ".kimi-code"
    _sign_in(own, "theirs")
    assert agent_core.install_hooks(KIMI, own)
    claude_accounts.take_on_plain_home(KIMI)
    account = claude_accounts.default_account(agent=KIMI)
    kept = claude_accounts.accounts_root(KIMI) / claude_accounts.PLAIN_MARKER
    kept.write_text(damaged, encoding="utf-8")
    slot = str(account.slot)

    refused = runner.invoke(app, ["accounts", "enable", slot], terminal_width=300)
    assert refused.exit_code == 1 and not claude_accounts.auto_selectable(account)
    told = rendered.plain(refused.output)
    assert f"{kept} is damaged; delete that file, then enable the account again" in told, told
    before = [status.account.slot for status in accounts_service.overview().accounts]
    assert before[0] != account.slot
    with pytest.raises(accounts_service.AccountsError, match="is damaged"):
        accounts_service.set_default(slot)
    after = [status.account.slot for status in accounts_service.overview().accounts]
    assert after == before, "refused, it is not the first either"
    assert runner.invoke(app, ["accounts", "disable", slot]).exit_code == 0, "nothing to undo"

    kept.unlink()
    assert runner.invoke(app, ["accounts", "enable", slot]).exit_code == 0
    assert claude_accounts.auto_selectable(account)

    made = claude_accounts.create_account(KIMI)
    (made.config_dir / claude_accounts.MARKER).write_text(damaged, encoding="utf-8")
    with pytest.raises(accounts_service.AccountsError, match=r"is damaged$"):
        accounts_service.set_disabled(str(made.slot), False)  # deleted, it would be no account


@pytest.mark.parametrize("variable", [None, "0", "1"])
@pytest.mark.parametrize(
    ("said", "picked"),
    [(None, False), ("false", False), ('"banana"', False), ("true", True), ('"yes"', True)],
)
def test_an_account_enabled_in_0_10_7_is_picked_only_where_its_switch_was_left_on(
    isolated_home: Path,
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    said: str | None,
    picked: bool,
    variable: str | None,
) -> None:
    """Off at the update, it was in no pick, and the update is no word of its owner's: it shows, not
    enabled, until they enable it. By the variable alone it was on in one shell, and counts as off.
    """
    _written(isolated_home, f"[experimental]\nkimi = {said}\n" if said is not None else "")
    monkeypatch.delenv(OLD_ENV, raising=False)
    if variable is not None:
        monkeypatch.setenv(OLD_ENV, variable)
    (account,) = _enabled_in_0_10_7()

    assert claude_accounts.auto_selectable(account) is picked
    assert accounts_service.auto_pickable([account]) == ([account] if picked else [])
    listed = rendered.plain(runner.invoke(app, ["accounts"], terminal_width=300).output)
    line = f"account {account.slot} on Kimi Code is not enabled: it was in an earlier rlx"
    assert (line in listed, "(auto off)" in listed) == (not picked, not picked), listed
    assert ("not enabled" in _row_says(account)) is not picked
    assert _marks(account) == {claude_kimi.AUTO_FIELD}, "looking writes nothing"

    enabled = runner.invoke(app, ["accounts", "enable", str(account.slot)])
    assert enabled.exit_code == 0, enabled.output
    _written(isolated_home, "[experimental]\nkimi = false\n")
    assert claude_accounts.auto_selectable(account), "the person's word, whatever the switch says"
    assert "not enabled" not in _row_says(account)
    # What 0.10.7 reads is there too, for a way back; Disable takes both.
    assert _marks(account) == {claude_kimi.AUTO_FIELD, claude_kimi.AGAIN_FIELD}
    assert runner.invoke(app, ["accounts", "disable", str(account.slot)]).exit_code == 0
    assert _marks(account) == set() and not claude_accounts.auto_selectable(account)


def test_a_launch_that_finds_only_such_an_account_says_what_enable_does(
    isolated_home: Path, fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (account,) = _enabled_in_0_10_7()
    refused = str(accounts_service.HeldOut([account]))
    assert f"Kimi Code slot {account.slot} is out of automatic selection until opted in" in refused
    assert f"opt it in: rlx accounts enable {account.slot}" in refused
    fakebin.executable_fake(tmp_path, KIMI, posix="exit 0", windows="exit /b 0")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert [waiting.slot for waiting in accounts_service.not_enabled_yet()] == [account.slot]


def test_making_it_the_default_is_the_persons_word_too(
    isolated_home: Path, fake_home: Path
) -> None:
    for said in ("false", "true"):
        _written(isolated_home, f"[experimental]\nkimi = {said}\n")
        (account,) = _enabled_in_0_10_7()
        accounts_service.set_default(accounts_service.ref_for(account))
        assert claude_kimi.AGAIN_FIELD in _marks(account), said


def test_the_old_switch_counts_for_no_other_account(isolated_home: Path, fake_home: Path) -> None:
    """Claude Code on a Kimi key never stood behind it, and opencode has its own."""
    _written(isolated_home, "[experimental]\nkimi = false\nopencode = true\n")
    on_a_key = old_slot(GENERATIONS[0], FAKE_KEY)
    opencode = claude_accounts.create_account("opencode")
    for account in (on_a_key, opencode):
        _mark(account, {claude_kimi.AUTO_FIELD: True})
        assert claude_accounts.auto_selectable(account), account.agent
        assert not claude_accounts.enabled_before(account)
        claude_kimi.set_auto(account, True)
        assert _marks(account) == {claude_kimi.AUTO_FIELD}, "its marker is as it always was"


def test_taking_the_old_setting_out_says_which_accounts_leave_the_automatic_choice(
    isolated_home: Path, fake_home: Path, runner: CliRunner
) -> None:
    path = _written(isolated_home, "[experimental]\nkimi = true\n")
    first, second = (str(account.slot) for account in _enabled_in_0_10_7(2))
    both = f"rlx accounts enable {first} && rlx accounts enable {second}"
    asked = runner.invoke(app, ["config", "get", "experimental.kimi"]).output.strip()
    assert asked == (
        f"experimental.kimi: {experimental.OUTGROWN['experimental.kimi']}, but for accounts "
        f"{first} and {second}, enabled in an earlier rlx: rlx picks them by itself as long as "
        f"this is on. To keep that without it: {both}"
    )
    gone = runner.invoke(app, ["config", "unset", "experimental.kimi"])
    assert gone.exit_code == 0 and "kimi" not in path.read_text(encoding="utf-8")
    assert gone.output.strip() == (
        f"experimental.kimi: taken out of your config. rlx no longer picks accounts {first} and "
        f"{second} by itself: they were enabled in an earlier rlx, under this setting. To have "
        f"them picked again: {both}"
    )
    assert accounts_service.auto_pickable(accounts_service.enabled_before()) == []


# --- where the program is missing ----------------------------------------------------------------


def test_with_no_kimi_program_it_is_offered_as_codex_is_with_where_to_get_it(
    fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    bare = tmp_path / "bare-bin"
    bare.mkdir()
    monkeypatch.setenv("PATH", str(bare))
    assert {"codex", KIMI} <= set(claude_accounts.agents_to_add())
    overview = accounts_service.overview()
    kinds = {entry.kind: entry for entry in account_kinds(overview)}
    for agent in ("codex", KIMI):
        adapter, entry = get_adapter(agent), kinds[agent]
        assert not entry.installed
        assert entry.detail == f"not installed · install it from {adapter.install_page}"
        with pytest.raises(accounts_service.ClaudeNotInstalled) as refused:
            accounts_service.begin_sign_in(None, agent=agent)
        assert adapter.install_hint in str(refused.value)
    last = runner.invoke(app, ["accounts"], terminal_width=200).output
    assert "[--agent codex | kimi]" in " ".join(last.split())
    rows = {check.name: check.detail for check in diagnostics._check_other_agents()}
    assert rows["codex"] == "Codex not detected on this machine"
    assert rows[KIMI] == "Kimi Code not detected on this machine"


# --- a Kimi model --------------------------------------------------------------------------------


def test_a_kimi_models_refusals_name_kimi_code_by_its_name() -> None:
    for words in (
        kimi_routing.no_account("k3.1-pro"),
        kimi_routing.agent_refusal("Codex", "k3.1-pro"),
    ):
        assert "Kimi Code" in words and "experimental" not in words, words
        assert "Kimi Code CLI" not in words and "Claude Code" not in words, words
    assert "rlx accounts add --agent kimi" in kimi_routing.no_account("k3.1-pro")


def test_a_kimi_model_goes_to_kimi_code_once_an_account_of_it_is_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    native = ClaudeAccount(slot=8, agent=KIMI, config_dir=Path("/nonexistent/kimi"))
    with pytest.raises(ValueError, match="no enabled account here runs one: slot 8"):
        kimi_routing.agent_for("k3.1-pro", default=None, accounts=[native])
    monkeypatch.setattr(kimi_routing, "auto_selectable", lambda account: True)
    assert kimi_routing.agent_for("k3.1-pro", default=None, accounts=[native]) == KIMI
