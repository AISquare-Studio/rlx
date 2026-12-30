"""An Amazon Ergo account's key is off limits to Claude Code's file tools on every account here,
the plain claude among them, not on its own alone (``services.key_denies``): written at the add,
a re-key and every launch, and taken out again with the account."""

from __future__ import annotations

import functools
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.cli import accounts as accounts_cli
from aisquare.core import agents
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import ClaudeAccount
from aisquare.services import account_provider, key_denies, provider_bridge, provider_slots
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
from tests.test_regular_files import KINDS, in_time, put_no_file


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
    monkeypatch.setattr(key_denies, "_rewritten", lambda *args: pytest.fail("settings opened"))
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

    monkeypatch.setattr(agents, "write_settings_text", refused)
    said = " · ".join(_launch(anthropic))
    assert f"account {anthropic.slot}'s settings.json" in said and "Permission denied" in said


# --- a person's settings are never damaged, whatever they hold -------------------------------


def _raw(account: ClaudeAccount) -> Path:
    return sharing.settings_path(account)


def test_an_odd_character_is_kept_in_a_file_with_two_names(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    tmp_path: Path,
) -> None:
    """A lone surrogate, which is JSON and no UTF-8, in a hard-linked dotfile, which is written
    in place: both names keep all they held, and gain the rules."""
    plain = core.default_account()
    dotfile = tmp_path / "dotfile.json"
    dotfile.write_text('{"note": "a \\ud800 b", "model": "opus"}', encoding="utf-8")
    os.link(dotfile, _raw(plain))
    rules = _file_rules(_slot().config_dir)
    assert dotfile.read_bytes() == _raw(plain).read_bytes() and os.path.samefile(
        dotfile, _raw(plain)
    )
    assert _settings(plain) == {
        "note": "a \ud800 b",
        "model": "opus",
        "permissions": {"deny": rules},
    }


@pytest.mark.parametrize(
    "held",
    [
        pytest.param('{"cost": 1e999}', id="past-a-double"),
        pytest.param('{"cost": -1e999}', id="past-a-double-below"),
        pytest.param('{"cost": ' + "9" * 5000 + "}", id="5000-digits"),
        pytest.param('{"deep": ' + "[" * 100_000 + "]" * 100_000 + "}", id="deep"),
    ],
)
@pytest.mark.parametrize("whose", ["plain", "anthropic"])
def test_a_file_rlx_cannot_write_back_as_it_is_is_left_alone_and_said(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    held: str,
    whose: str,
) -> None:
    """It stays byte for byte as it is, the add and every launch go on, every other account has
    the rules, and a launch on the account it belongs to says why it has not."""
    plain = core.default_account()
    odd, other = (plain, anthropic) if whose == "plain" else (anthropic, plain)
    _write(other, {})
    _raw(odd).write_text(held, encoding="utf-8")
    account = _slot()
    rules = _file_rules(account.config_dir)
    notes = _launch(None if odd.slot == plain.slot else odd)
    assert _raw(odd).read_text(encoding="utf-8") == held
    assert _deny(other) == rules
    said = [note for note in notes if "could not be given" in note]
    assert len(said) == 1 and key_denies.INEXACT in said[0], notes
    assert not [n for n in _launch(account) if "could not be given" in n]


def test_a_keyed_accounts_own_file_nested_too_deep_is_said_in_words(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
) -> None:
    """A Kimi Code account's launch goes on and says so; an Amazon Ergo one's stops in words,
    as for any settings that cannot name its bridge, and neither ends in a traceback."""
    ergo, kimi = _slot(), _kimi_slot()
    deep = '{"deep": ' + "[" * 100_000 + "]" * 100_000 + "}"
    for account in (ergo, kimi):
        _raw(account).write_text(deep, encoding="utf-8")
    assert any("could not be given" in note for note in _launch(kimi))
    with pytest.raises(provider_bridge.BridgeDown, match="does not name its Bedrock bridge"):
        _launch(ergo)
    assert _raw(ergo).read_text(encoding="utf-8") == deep


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("whose", ["plain", "anthropic"])
def test_settings_that_are_no_file_hold_up_no_launch_and_are_said(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    kind: str,
    whose: str,
) -> None:
    """The add and every launch go on at once, whichever account has it."""
    plain = core.default_account()
    odd, other = (plain, anthropic) if whose == "plain" else (anthropic, plain)
    _write(other, {})
    put_no_file(_raw(odd), kind)
    account = in_time(_slot, _raw(odd))
    assert _deny(other) == _file_rules(account.config_dir)
    for launched in (plain, anthropic, account):
        where = None if launched.slot == plain.slot else launched
        notes = in_time(functools.partial(_launch, where), _raw(odd))
        said = [note for note in notes if "not a regular file" in note]
        assert len(said) == (1 if launched is odd else 0), (launched.slot, notes)
    assert not _raw(odd).is_file()  # left as it was


@pytest.mark.parametrize("kind", KINDS)
def test_a_keyed_accounts_own_settings_that_are_no_file_are_said(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    kind: str,
) -> None:
    ergo, kimi = _slot(), _kimi_slot()
    for account in (ergo, kimi):
        put_no_file(_raw(account), kind)
    both = (_raw(ergo), _raw(kimi))
    notes = in_time(lambda: _launch(kimi), *both)
    assert any("not a regular file" in note for note in notes), notes
    with pytest.raises(provider_bridge.BridgeDown, match="not a regular file"):
        in_time(lambda: _launch(ergo), *both)
    with pytest.raises(provider_slots.ProviderError, match="not a regular file"):
        in_time(lambda: provider_slots.json_object(_raw(ergo)), *both)


def test_a_change_made_while_the_rules_are_worked_out_is_kept(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plain = core.default_account()
    _write(plain, {"model": "opus"})
    real, late = agents.settings_text, [{"model": "sonnet"}]

    def text(settings: dict[str, Any], **how: bool) -> str:
        if settings.get("model") == "opus" and late:
            _write(plain, late.pop())  # Claude Code saves /model at this moment
        return real(settings, **how)

    monkeypatch.setattr(agents, "settings_text", text)
    rules = _file_rules(_slot().config_dir)
    assert _settings(plain) == {"model": "sonnet", "permissions": {"deny": rules}}


def test_an_unknown_users_home_in_the_variable_never_stops_a_launch(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
) -> None:
    _slot()
    env = {"CLAUDE_CONFIG_DIR": "~no-such-user-here/.claude"}
    routed = account_provider.in_env(env, core.AGENT)
    assert routed is None
    account_provider.on_provider(["claude"], env, routed, agent=core.AGENT)


# --- links -----------------------------------------------------------------------------------


@pytest.mark.skipif(not can_symlink(), reason="needs symlinks")
def test_a_link_to_a_file_with_the_rules_is_guarded_and_nothing_is_said(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    tmp_path: Path,
) -> None:
    """One to another account's file, whichever is listed first, and one to a file the person
    added the rules to by hand."""
    first, by_hand = core.create_account(core.AGENT), core.create_account(core.AGENT)
    second = core.create_account(core.AGENT)
    _write(second, {})
    _raw(first).symlink_to(_raw(second))
    dotfile = tmp_path / "dotfile.json"
    dotfile.write_text("{}", encoding="utf-8")
    _raw(by_hand).symlink_to(dotfile)
    account = core.create_account(core.AGENT)
    notes = provider_slots.write_slot(
        account, ERGO_KEY, provider=provider.ERGO, region="us-west-2", model=GLOBAL_ID
    )
    said = [note for note in notes if "could not be given" in note]
    assert len(said) == 1 and f"account {by_hand.slot}'s settings.json" in said[0], notes
    assert not [n for n in _launch(first) if "could not be given" in n]
    rules = {"permissions": {"deny": _file_rules(account.config_dir)}}
    dotfile.write_text(json.dumps(rules), encoding="utf-8")
    assert not [n for n in _launch(by_hand) if "could not be given" in n]


@pytest.mark.skipif(not can_symlink(), reason="needs symlinks")
def test_a_launch_on_an_account_sharing_the_plain_claudes_file_says_its_trouble(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
) -> None:
    plain = core.default_account()
    _raw(plain).write_text("{not json", encoding="utf-8")
    shared = core.create_account(core.AGENT)
    _raw(shared).symlink_to(_raw(plain))
    account = core.create_account(core.AGENT)
    notes = provider_slots.write_slot(
        account, ERGO_KEY, provider=provider.ERGO, region="us-west-2", model=GLOBAL_ID
    )
    assert len([n for n in notes if "could not be given" in n]) == 1, notes  # the file, once
    (said,) = [n for n in _launch(shared) if "could not be given" in n]
    assert f"account {shared.slot}'s settings.json" in said and "plain claude's" in said
    assert "not valid JSON" in said


# --- taking them back leaves what the person had ---------------------------------------------


def test_rules_given_before_the_home_moved_are_taken_back_too(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The move changes the accounts' folder, so a launch after it adds the rules as they are
    spelled now; the removal takes out both spellings."""
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    _write(plain, {"model": "opus"})
    had, bare = core.create_account(core.AGENT), core.create_account(core.AGENT)
    _write(had, {"model": "opus"})
    account = _slot()
    before = _file_rules(account.config_dir)
    assert _deny(plain) == _deny(had) == _deny(bare) == before
    new_root = tmp_path / "new-home" / "accounts" / "claude"
    new_root.parent.mkdir(parents=True)
    shutil.move(str(core.accounts_root()), str(new_root))
    monkeypatch.setattr(core, "accounts_root", lambda agent=core.AGENT: new_root)
    (moved,) = provider_slots.provider_accounts(provider.ERGO)
    _launch(None)
    after = _file_rules(moved.config_dir)
    assert _deny(plain) == [*before, *after] and not set(before) & set(after)
    service.remove(moved)
    assert _settings(plain) == {"model": "opus"}
    there = {account.slot: account for account in core.managed_accounts()}
    assert _settings(there[had.slot]) == {"model": "opus"}
    assert not _raw(there[bare.slot]).exists()  # rlx made it, under its old place


def test_another_plain_home_given_them_is_cleaned_too(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given from a shell whose CLAUDE_CONFIG_DIR names it, taken back from any."""
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    other = tmp_path / "other-claude"
    other.mkdir()
    (other / "settings.json").write_text('{"model": "opus"}', encoding="utf-8")
    account = _slot()
    usual = core.default_account()
    elsewhere = usual.model_copy(update={"config_dir": other})
    with monkeypatch.context() as patch:
        patch.setattr(core, "default_account", lambda *args, **kwargs: elsewhere)
        key_denies.keep_denied()
    assert _deny(elsewhere) == _file_rules(account.config_dir)
    service.remove(account)
    assert _settings(elsewhere) == {"model": "opus"}


@pytest.mark.parametrize(
    "had",
    [{"permissions": {"deny": []}}, {"permissions": {}}, {"permissions": {"allow": ["Bash(ls)"]}}],
    ids=["an_empty_deny", "empty_permissions", "an_allow"],
)
def test_what_the_person_had_is_left_as_it_was(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    had: dict[str, Any],
) -> None:
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    _write(plain, had)
    first, second = _slot(), _slot()
    service.remove(first)
    assert _deny(plain) == _file_rules(second.config_dir)
    service.remove(second)  # the last to go still knows what rlx made
    assert _settings(plain) == had


@pytest.mark.parametrize("had", [None, "{}"], ids=["no_file", "an_empty_object"])
def test_a_file_rlx_made_goes_with_the_rules_and_one_it_did_not_stays(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    had: str | None,
) -> None:
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    if had is not None:
        _raw(plain).write_text(had, encoding="utf-8")
    account = _slot()
    assert _deny(plain) == _file_rules(account.config_dir)
    service.remove(account)
    assert _raw(plain).exists() is (had is not None)
    if had is not None:
        assert _settings(plain) == {}


def test_hooks_put_in_a_file_rlx_made_for_the_rules_take_it_with_them(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    account = _slot()
    assert agents.install_hooks(core.AGENT, plain.config_dir)
    service.remove(account)
    assert set(_settings(plain)) == {"hooks"}
    assert agents.remove_hooks(core.AGENT, plain.config_dir)
    assert not _raw(plain).exists()


@pytest.mark.parametrize(
    "held",
    [
        pytest.param(
            '{\n    "model": "opus",\n    "env": {\n        "A": "é"\n    }\n}\n', id="4-spaces"
        ),
        pytest.param('{\n\t"model": "opus"\n}', id="tabs-and-no-last-line-break"),
        pytest.param('{\r\n  "model": "opus"\r\n}\r\n', id="crlf"),
        pytest.param('{"model": "opus", "env": {}}', id="one-line"),
    ],
)
def test_the_persons_layout_is_kept_both_ways(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    held: str,
) -> None:
    """The rules go in as the file is laid out, and once they are out again it is the file it
    was, byte for byte."""
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    _raw(plain).write_bytes(held.encode("utf-8"))
    account = _slot()
    given = _raw(plain).read_bytes().decode("utf-8")
    assert _deny(plain) == _file_rules(account.config_dir)
    assert given.startswith(held[: held.index('"opus"')])
    assert ("\n" in given) is ("\n" in held) and ("\r\n" in given) is ("\r\n" in held)
    service.remove(account)
    assert _raw(plain).read_bytes() == held.encode("utf-8")


def test_the_add_shows_what_it_did_as_news_and_only_trouble_as_a_warning(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    anthropic: ClaudeAccount,
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken = core.create_account(core.AGENT)
    _raw(broken).write_text("{not json", encoding="utf-8")
    account = core.create_account(core.AGENT)
    notes = provider_slots.write_slot(
        account, ERGO_KEY, provider=provider.ERGO, region="us-west-2", model=GLOBAL_ID
    )
    news = [note for note in notes if isinstance(note, provider_slots.Done)]
    trouble = [note for note in notes if not isinstance(note, provider_slots.Done)]
    assert len(news) == 1 and "now stay off" in news[0]
    assert len(trouble) == 1 and "could not be given" in trouble[0]
    shown = SimpleNamespace(account=account, provider=None, detail=None, hooks_installed=True)
    accounts_cli._say_added(
        provider_slots.Added(status=shown, refreshed=True, notes=notes),  # type: ignore[arg-type]
        row=provider.ERGO_ROW,
    )
    lines = " ".join(capsys.readouterr().err.split())
    assert f"⚠ {trouble[0][:40]}" in lines and f"· {news[0][:40]}" in lines
    assert f"⚠ {news[0][:40]}" not in lines


def test_a_file_rlx_made_and_deleted_is_not_taken_for_the_next_one_there(
    fake_home: Path,
    bridge: Bridge,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With two Ergo accounts the first removal leaves the file to the second, which deletes
    it: an empty one the person makes there later is theirs, and stays."""
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    plain = core.default_account()
    first, second = _slot(), _slot()
    service.remove(first)
    service.remove(second)
    assert not _raw(plain).exists()
    _write(plain, {})
    assert agents.install_hooks(core.AGENT, plain.config_dir)
    assert agents.remove_hooks(core.AGENT, plain.config_dir)
    assert _settings(plain) == {}
