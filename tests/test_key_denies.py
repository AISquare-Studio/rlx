"""An Amazon Ergo account's key is off limits to Claude Code's file tools on every account here,
the plain claude among them, not on its own alone (``services.key_denies``): written at the add,
a re-key and every launch, and taken out again with the account."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import ClaudeAccount
from aisquare.services import account_provider, key_denies, provider_slots
from aisquare.services import claude_accounts as service
from tests.fsperms import can_symlink
from tests.test_ergo_provider import (  # noqa: F401 - `bridge` is a fixture, by name
    ERGO_KEY,
    GLOBAL_ID,
    Bridge,
    _file_rules,
    _kimi_slot,
    _settings,
    _slot,
    bridge,
)


@pytest.fixture
def anthropic(fake_home: Path) -> ClaudeAccount:
    """A signed-in slot of rlx's own with hooks and a rule of the person's in its settings."""
    account = core.create_account(core.AGENT)
    _write(account, {"hooks": {"Stop": []}, "permissions": {"deny": ["Bash(rm:*)"]}})
    return account


def _write(account: ClaudeAccount, settings: dict[str, Any]) -> None:
    sharing.settings_path(account).write_text(json.dumps(settings), encoding="utf-8")


def _deny(account: ClaudeAccount) -> list[str]:
    found: list[str] = _settings(account).get("permissions", {}).get("deny", [])
    return found


def _launch(account: ClaudeAccount | None) -> tuple[str, ...]:
    """The launch notes of Claude Code started on ``account`` (the plain claude for ``None``),
    through the one rewrite every launch runs through."""
    env = {} if account is None else {"CLAUDE_CONFIG_DIR": str(account.config_dir)}
    routed = account_provider.in_env(env, core.AGENT)
    return account_provider.on_provider(["claude"], env, routed, agent=core.AGENT).notes


def test_adding_an_ergo_account_keeps_every_other_claude_code_off_its_key(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
) -> None:
    plain = core.default_account()
    _write(plain, {"model": "opus"})
    kimi = _kimi_slot()
    account = _slot()
    rules = _file_rules(account.config_dir)
    assert _deny(anthropic) == ["Bash(rm:*)", *rules]  # the person's own rule kept, first
    assert _settings(anthropic)["hooks"] == {"Stop": []}
    assert _settings(plain) == {"model": "opus", "permissions": {"deny": rules}}
    assert _deny(kimi) == rules  # no web search denied there: that is Ergo's alone
    assert _deny(account) == ["WebSearch", *rules]
    later = _kimi_slot()  # an account added after it has them from the start
    assert _deny(later) == rules


def test_the_add_says_where_else_it_wrote_and_where_it_could_not(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
) -> None:
    broken = core.create_account(core.AGENT)
    sharing.settings_path(broken).write_text("{not json", encoding="utf-8")
    account = core.create_account(core.AGENT)
    notes = provider_slots.write_slot(
        account, ERGO_KEY, provider=provider.ERGO, region="us-west-2", model=GLOBAL_ID
    )
    said = " · ".join(notes)
    assert f"on plain claude and account {anthropic.slot} too" in said, notes
    assert f"account {broken.slot}'s settings.json" in said and "not valid JSON" in said, notes
    assert sharing.settings_path(broken).read_text(encoding="utf-8") == "{not json"
    assert ERGO_KEY not in said


@pytest.mark.parametrize("onto", ["anthropic", "plain", "ergo"])
def test_a_launch_writes_them_for_accounts_made_before_them_and_says_so_once(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    onto: str,
) -> None:
    """rlx was updated with an Ergo account already there: the next launch, onto any account,
    writes them everywhere."""
    account = _slot()
    plain = core.default_account()
    _write(anthropic, {"permissions": {"deny": ["Bash(rm:*)"]}})
    _write(plain, {})
    where = {"anthropic": anthropic, "plain": None, "ergo": account}[onto]
    notes = _launch(where)
    rules = _file_rules(account.config_dir)
    assert _deny(anthropic) == ["Bash(rm:*)", *rules] and _deny(plain) == rules
    assert len([n for n in notes if "file tools" in n]) == 1, notes
    before = sharing.settings_path(plain).stat().st_mtime_ns
    assert not [n for n in _launch(where) if "file tools" in n]
    assert sharing.settings_path(plain).stat().st_mtime_ns == before  # nothing written again


def test_with_no_ergo_account_no_settings_are_read_or_made(
    fake_home: Path, anthropic: ClaudeAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kimi_slot()
    before = sharing.settings_path(anthropic).read_bytes()
    monkeypatch.setattr(
        key_denies, "_settings_edited", lambda *args: pytest.fail("settings opened")
    )
    assert _launch(anthropic) == _launch(None) == ()
    assert sharing.settings_path(anthropic).read_bytes() == before
    assert not sharing.settings_path(core.default_account()).exists()


@pytest.mark.skipif(not can_symlink(), reason="needs symlinks")
def test_a_shared_settings_file_is_written_once_and_another_link_is_left_alone(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    tmp_path: Path,
) -> None:
    plain = core.default_account()
    dotfiles = tmp_path / "dotfiles.json"
    dotfiles.write_text("{}", encoding="utf-8")
    sharing.settings_path(plain).symlink_to(dotfiles)  # the person's own arrangement
    shared, elsewhere = core.create_account(core.AGENT), core.create_account(core.AGENT)
    sharing.settings_path(shared).symlink_to(sharing.settings_path(plain))
    other = tmp_path / "other.json"
    other.write_text("{}", encoding="utf-8")
    sharing.settings_path(elsewhere).symlink_to(other)
    account = _slot()
    rules = _file_rules(account.config_dir)
    assert sharing.settings_path(plain).is_symlink() and sharing.settings_path(shared).is_symlink()
    assert json.loads(dotfiles.read_text(encoding="utf-8")) == {"permissions": {"deny": rules}}
    assert _deny(shared) == rules
    assert other.read_text(encoding="utf-8") == "{}"  # not the slot's to write
    said = " · ".join(_launch(elsewhere))
    assert f"account {elsewhere.slot}'s settings.json" in said and "is a link" in said, said
    assert "is a link" not in " · ".join(_launch(shared))  # said on the account it is about


def test_permissions_claude_code_cannot_read_are_said_and_left_as_they_are(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
) -> None:
    _write(anthropic, {"permissions": {"deny": "everything"}})
    _slot()
    assert _settings(anthropic) == {"permissions": {"deny": "everything"}}
    assert f"account {anthropic.slot}'s settings.json" in " · ".join(_launch(anthropic))


def test_removing_the_account_takes_its_rules_out_everywhere_and_no_others(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    _write(plain, {"model": "opus"})
    gone, stays = _slot(), _slot()
    kept = _file_rules(stays.config_dir)
    service.remove(gone)
    assert _deny(anthropic) == ["Bash(rm:*)", *kept]
    assert _deny(plain) == kept and _deny(stays) == ["WebSearch", *kept]
    service.remove(stays)
    assert _deny(anthropic) == ["Bash(rm:*)"]
    assert _settings(plain) == {"model": "opus"}  # as it was before the first add


def test_an_add_that_fails_after_writing_them_takes_them_out_again(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    installed = SimpleNamespace(installed=True)
    monkeypatch.setattr(service, "install", lambda agent: installed)
    seen: list[list[str]] = []

    def fails(account: ClaudeAccount) -> None:
        seen.append(_deny(anthropic))
        raise RuntimeError("the sign-in could not be completed")

    monkeypatch.setattr(service, "complete_sign_in", fails)

    def write(account: ClaudeAccount, onboard: bool) -> tuple[str, ...]:
        return provider_slots.write_slot(
            account, ERGO_KEY, provider=provider.ERGO, region="us-west-2", model=GLOBAL_ID
        )

    with pytest.raises(RuntimeError):
        provider_slots.make(None, write)
    assert len(seen) == 1 and len(seen[0]) > 1  # they were there when it failed
    assert _deny(anthropic) == ["Bash(rm:*)"]


def test_a_plain_claude_with_no_folder_gets_none(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
) -> None:
    folder = core.default_account().config_dir
    os.rmdir(folder)
    account = _slot()
    assert not folder.exists()
    assert _deny(account) == ["WebSearch", *_file_rules(account.config_dir)]


def test_a_file_that_cannot_be_written_never_stops_a_launch(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _slot()
    _write(anthropic, {})

    def refused(path: Path, body: str) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(
        key_denies,
        "agents",
        SimpleNamespace(
            settings_for_write=lambda path: {},
            write_settings_text=refused,
            AgentSettingsError=RuntimeError,
            SettingsNotAnObjectError=RuntimeError,
        ),
    )
    said = " · ".join(_launch(anthropic))
    assert f"account {anthropic.slot}'s settings.json" in said and "Permission denied" in said
