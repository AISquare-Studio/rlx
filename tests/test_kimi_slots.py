"""Kimi Code-backed Claude Code accounts: ``services.kimi_slots`` and ``claude_provider``.

A Kimi slot is a managed Claude Code slot whose marker names Kimi as its provider, whose key
sits in a 0600 file of its own, and whose settings point Claude Code at Kimi's endpoint through
a key helper. Every test runs in a redirected home (``fake_home``) and every question to Kimi
is answered by a scripted fetch: no test sends a key anywhere, and the keys here are fakes.

Every positive claim has its negative beside it: the key Kimi refuses leaves no slot, the
Anthropic slot is no Kimi slot, the plain slot's launch drops nothing.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import atomic, paths
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.services import account_provider, kimi_slots
from aisquare.services import claude_accounts as service

FAKE_KEY = "sk-kimi-test-0000-fake-key-AbCdEf12"
BOARD_COMMANDS = (
    *(
        f"task {sub}"
        for sub in [
            "add",
            "list",
            "show",
            "claim",
            "next",
            "review",
            "done",
            "block",
            "release",
            "reopen",
        ]
    ),
    "note",
    "board",
    *(f"team {sub}" for sub in ["show", "status", "log", "verify", "focus", "signals"]),
)
"""What an agent needs of the board, each by its subcommand (board #31501), as the task's
contract names them: never a whole ``task`` or ``team``."""
SAID = (
    "task add/list/show/claim/next/review/done/block/release/reopen, note, board, "
    "team show/status/log/verify/focus/signals"
)
"""How a launch's line names them."""
WIDE = [f"Bash({word} {group}:*)" for word in ("rlx", "aisquare") for group in ("task", "team")]
"""The whole groups rc/kimi's #767 wrote into every Kimi slot (the owner's slot 8 holds them)."""
OTHER_KEY = "sk-kimi-test-1111-fake-key-ZyXwVu98"

_REAL_WHICH = shutil.which


def _installed(monkeypatch: pytest.MonkeyPatch, path: str | None = "/opt/bin/claude") -> None:
    monkeypatch.setattr(
        shutil, "which", lambda name, *a, **k: path if name == "claude" else _REAL_WHICH(name)
    )


class Kimi:
    """A scripted Kimi: which hosts take which keys, which cannot be reached, and every
    request it was asked (url and the header NAMES; the key is checked, never kept)."""

    def __init__(
        self,
        takes: Mapping[str, str] | None = None,
        down: tuple[str, ...] = (),
        status: Mapping[str, int] | None = None,
    ) -> None:
        self.takes = dict(takes or {})
        self.down = down
        self.status = dict(status or {})
        self.asked: list[tuple[str, tuple[str, ...]]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes, Mapping[str, str]]:
        self.asked.append((url, tuple(sorted(headers))))
        host = url.split("//", 1)[1].split("/", 1)[0]
        if host in self.down:
            raise OSError("connection refused")
        if host in self.status:
            return self.status[host], b"", {}
        key = headers.get("Authorization", "").removeprefix("Bearer ")
        if self.takes.get(host) == key and headers.get("x-api-key") == key:
            return 200, b'{"data": [{"id": "k3.1-pro"}]}', {}
        return 401, b'{"error": {"message": "Invalid Authentication"}}', {}


GLOBAL = "api.kimi.ai"
CHINA = "api.kimi.com"


@pytest.fixture
def kimi(monkeypatch: pytest.MonkeyPatch) -> Kimi:
    fake = Kimi(takes={GLOBAL: FAKE_KEY})
    monkeypatch.setattr(service, "http_get", fake)
    return fake


def _settings(account: Any) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(sharing.settings_path(account).read_text())
    return loaded


# --------------------------------------------------------------------- the key check


def test_the_region_is_found_by_trying_global_then_china(kimi: Kimi) -> None:
    assert kimi_slots.check_key(FAKE_KEY, fetch=kimi) == "global"
    assert [url for url, _ in kimi.asked] == ["https://api.kimi.ai/coding/v1/models"]

    china = Kimi(takes={CHINA: FAKE_KEY})
    assert kimi_slots.check_key(FAKE_KEY, fetch=china) == "china"
    assert [url for url, _ in china.asked] == [
        "https://api.kimi.ai/coding/v1/models",
        "https://api.kimi.com/coding/v1/models",
    ]
    # Sent as Kimi's Anthropic-compatible endpoint takes it: both headers.
    assert china.asked[0][1] == ("Accept", "Authorization", "User-Agent", "x-api-key")


def test_a_named_region_is_the_only_one_asked() -> None:
    china = Kimi(takes={CHINA: FAKE_KEY})
    with pytest.raises(kimi_slots.KeyRejected):
        kimi_slots.check_key(FAKE_KEY, "global", fetch=china)
    assert [url for url, _ in china.asked] == ["https://api.kimi.ai/coding/v1/models"]
    assert kimi_slots.check_key(FAKE_KEY, "china", fetch=china) == "china"


def test_a_key_every_region_refuses_is_rejected_without_quoting_it() -> None:
    nobody = Kimi()
    with pytest.raises(kimi_slots.KeyRejected) as caught:
        kimi_slots.check_key(FAKE_KEY, fetch=nobody)
    said = str(caught.value)
    assert "Kimi refused the key" in said and "Kimi Code Console" in said
    assert FAKE_KEY not in said and FAKE_KEY[-8:] not in said


def test_kimi_out_of_reach_is_not_a_wrong_key() -> None:
    down = Kimi(down=(GLOBAL, CHINA))
    with pytest.raises(kimi_slots.KimiUnreachable, match="could not be checked") as caught:
        kimi_slots.check_key(FAKE_KEY, fetch=down)
    assert not isinstance(caught.value, kimi_slots.KeyRejected)
    # One region refusing and the other down is no verdict on the key either.
    half = Kimi(down=(CHINA,))
    with pytest.raises(kimi_slots.KimiUnreachable):
        kimi_slots.check_key(FAKE_KEY, fetch=half)
    # A server error is not a refusal.
    broken = Kimi(status={GLOBAL: 500, CHINA: 502})
    with pytest.raises(kimi_slots.KimiUnreachable, match="HTTP 500"):
        kimi_slots.check_key(FAKE_KEY, fetch=broken)


@pytest.mark.parametrize("raw", ["", "   \n", "sk-kimi two words", "sk-kimi\x00x"])
def test_what_is_not_one_key_is_refused_before_anything_is_asked(raw: str, kimi: Kimi) -> None:
    with pytest.raises(kimi_slots.KimiError):
        kimi_slots.add(raw)
    assert kimi.asked == []


# --------------------------------------------------------------------- making the slot


def test_adding_makes_a_claude_code_slot_on_kimi(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    added = kimi_slots.add(FAKE_KEY + "\n")
    account = added.status.account
    assert not added.refreshed and account.managed and account.agent == core.AGENT

    # The marker records the provider; the key file is 0600 and holds the key alone.
    marker = json.loads((account.config_dir / core.MARKER).read_text())
    assert marker["provider"] == {
        "name": "kimi",
        "region": "global",
        "base_url": "https://api.kimi.ai/coding/",
        "model": "k3.1-pro",
        "key_file": "kimi-code.key",
    }
    key_file = account.config_dir / provider.KEY_FILE
    assert key_file.read_text() == FAKE_KEY + "\n"
    if sys.platform != "win32":
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600

    # The settings: Kimi's Claude Code configuration, the key through the helper only.
    settings = _settings(account)
    assert settings["env"] == {
        "ANTHROPIC_BASE_URL": "https://api.kimi.ai/coding/",
        "ANTHROPIC_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_FABLE_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "k3.1-pro",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "k3.1-pro",
        "CLAUDE_CODE_SUBAGENT_MODEL": "k3.1-pro",
        "CLAUDE_CODE_EFFORT_LEVEL": "high",
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "262144",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "262144",
    }
    assert settings["apiKeyHelper"].startswith("cat ")
    assert key_file.as_posix() in settings["apiKeyHelper"]
    assert FAKE_KEY not in sharing.settings_path(account).read_text()
    assert "ANTHROPIC_API_KEY" not in settings["env"]
    # rlx's hooks, as in any slot, beside the provider's keys.
    assert "SessionStart" in settings["hooks"] and added.status.hooks_installed

    # The first-run answers: onboarding done, nothing about a login.
    first = json.loads(core.claude_json_path(account).read_text())
    assert first == {"hasCompletedOnboarding": True}

    # It reads as signed in, as Kimi, with no email.
    status = added.status
    assert status.signed_in and status.token_state == "ok"
    assert status.identity is not None and "@" not in status.identity.email
    assert status.provider is not None and status.provider.model_dump() == {
        "name": "kimi",
        "region": "global",
        "base_url": "https://api.kimi.ai/coding/",
        "model": "k3.1-pro",
        "automatic": False,  # out of automatic selection until opted in (decision #31237)
    }
    assert status.identity.account_uuid is not None
    assert FAKE_KEY not in status.model_dump_json()


def test_the_long_context_model_and_the_china_region(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch)
    monkeypatch.setattr(service, "http_get", Kimi(takes={CHINA: FAKE_KEY}))
    account = kimi_slots.add(FAKE_KEY, model="k3.1-pro[1m]").status.account
    env = _settings(account)["env"]
    assert env["ANTHROPIC_BASE_URL"] == "https://api.kimi.com/coding/"
    assert {env[name] for name in provider.MODEL_VARS} == {"k3.1-pro[1m]"}
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "1048576"
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "1048576"
    found = provider.provider_of(account)
    assert found is not None and found.region == "china" and found.context_window == 1048576
    assert found.api_base == "https://api.kimi.com/coding/v1"


def test_only_kimi_model_ids_are_ever_written(fake_home: Path, kimi: Kimi) -> None:
    with pytest.raises(kimi_slots.KimiError, match="no Kimi model"):
        kimi_slots.add(FAKE_KEY, model="claude-opus-5-5")
    with pytest.raises(kimi_slots.KimiError, match="no Kimi region"):
        kimi_slots.add(FAKE_KEY, region="europe")
    assert kimi.asked == [] and core.managed_accounts() == []


def test_a_refused_key_leaves_no_slot_behind(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch)
    monkeypatch.setattr(service, "http_get", Kimi())
    with pytest.raises(kimi_slots.KeyRejected):
        kimi_slots.add(FAKE_KEY)
    assert core.managed_accounts() == []
    root = core.accounts_root()
    assert not root.exists() or list(root.iterdir()) == []


def test_a_write_that_fails_after_the_slot_was_made_takes_it_away(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(kimi_slots, "write_slot", broken)
    with pytest.raises(OSError, match="disk full"):
        kimi_slots.add(FAKE_KEY)
    assert core.managed_accounts() == []


def test_no_claude_code_no_slot(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch, None)
    with pytest.raises(service.ClaudeNotInstalled):
        kimi_slots.add(FAKE_KEY)
    assert core.managed_accounts() == []


# --------------------------------------------------------------------- re-adding


def test_re_adding_replaces_the_key_in_place(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _installed(monkeypatch)
    monkeypatch.setattr(service, "http_get", Kimi(takes={GLOBAL: FAKE_KEY}))
    first = kimi_slots.add(FAKE_KEY, model="k3.1-pro[1m]").status.account
    settings_before = _settings(first)
    monkeypatch.setattr(service, "http_get", Kimi(takes={GLOBAL: OTHER_KEY}))

    again = kimi_slots.add(OTHER_KEY)

    assert again.refreshed and again.status.account.slot == first.slot
    assert [a.slot for a in core.managed_accounts()] == [first.slot]
    assert (first.config_dir / provider.KEY_FILE).read_text() == OTHER_KEY + "\n"
    # Its model is kept, and its settings with it: hooks and all.
    assert _settings(first) == settings_before


def test_re_adding_with_no_region_asks_the_slots_own_region_first(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R1 S2: a re-key keeps the slot's pins unless they are named. Its model was kept; its
    region is now asked first, so a key that both regions take stays where the slot was."""
    _installed(monkeypatch)
    monkeypatch.setattr(service, "http_get", Kimi(takes={CHINA: FAKE_KEY}))
    account = kimi_slots.add(FAKE_KEY, model="k3.1-pro[1m]").status.account
    both = Kimi(takes={CHINA: OTHER_KEY, GLOBAL: OTHER_KEY})
    monkeypatch.setattr(service, "http_get", both)

    again = kimi_slots.add(OTHER_KEY)

    assert again.refreshed
    assert [url for url, _ in both.asked] == ["https://api.kimi.com/coding/v1/models"]
    found = provider.provider_of(account)
    assert found is not None and (found.region, found.model) == ("china", "k3.1-pro[1m]")
    # Named, a region is the only one asked, and the slot moves to it.
    kimi_slots.add(OTHER_KEY, region="global")
    assert provider.provider_of(account).region == "global"  # type: ignore[union-attr]


def test_several_kimi_slots_need_one_named(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    one = kimi_slots.add(FAKE_KEY).status.account
    two = kimi_slots.add(FAKE_KEY, new=True).status.account
    assert one.slot != two.slot
    with pytest.raises(kimi_slots.KimiError, match="several Kimi accounts"):
        kimi_slots.add(FAKE_KEY)
    named = kimi_slots.add(FAKE_KEY, slot=str(two.slot))
    assert named.refreshed and named.status.account.slot == two.slot


def test_an_anthropic_slot_is_never_given_a_kimi_key(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    plain = core.create_account()
    assert provider.provider_of(plain) is None and not provider.is_kimi(plain)
    with pytest.raises(kimi_slots.KimiError, match="not a Kimi account"):
        kimi_slots.add(FAKE_KEY, slot=str(plain.slot))
    assert not (plain.config_dir / provider.KEY_FILE).exists()
    assert kimi.asked == []


# --------------------------------------------------------------------- the seam


def test_the_provider_is_read_off_the_marker_alone(fake_home: Path) -> None:
    account = core.create_account()
    assert provider.provider_of(account) is None
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text())
    data["provider"] = {"name": "kimi", "region": "global", "model": "k3.1-pro"}
    marker.write_text(json.dumps(data))
    found = provider.provider_of(account)
    assert found is not None and found.key_path == account.config_dir / provider.KEY_FILE
    # A key file named elsewhere stays in the slot; a URL in the marker is not where the key goes.
    data["provider"].update(key_file="../../elsewhere.key", base_url="https://example.com/")
    marker.write_text(json.dumps(data) + " ")
    found = provider.provider_of(account)
    assert found is not None and found.key_path.parent == account.config_dir
    assert found.base_url == "https://api.kimi.ai/coding/"
    # An unknown model or region is no Kimi slot: nothing would know what to send.
    data["provider"]["model"] = "claude-opus-5-5"
    marker.write_text(json.dumps(data) + "  ")
    assert provider.provider_of(account) is None
    assert provider.provider_of(core.default_account()) is None


def test_a_kimi_slot_without_its_key_reads_signed_out(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    assert core.signed_in(account)
    (account.config_dir / provider.KEY_FILE).unlink()
    assert not core.signed_in(account)
    assert service.describe(account).token_state == "missing"


def test_a_launch_on_a_kimi_slot_drops_the_shells_own_login(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    shell = {
        "PATH": "/usr/bin",
        "ANTHROPIC_API_KEY": "sk-ant-shell",
        "ANTHROPIC_AUTH_TOKEN": "tok",
        "CLAUDE_CODE_OAUTH_TOKEN": "oauth",
    }
    env = service.session_env(account, shell)
    assert env[core.CONFIG_DIR_VAR] == str(account.config_dir)
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"} & set(env)
    assert FAKE_KEY not in json.dumps(env)
    # The control: an Anthropic slot's launch keeps what the shell had, as it always did.
    other = core.create_account()
    kept = service.session_env(other, shell)
    assert kept["ANTHROPIC_API_KEY"] == "sk-ant-shell"


# --------------------------------------------------------------------- the plain claude's rules
#
# A Kimi session runs in acceptEdits, so a shell command no rule covers waits for a person:
# without the plain claude's rules a fleet agent stalled on its first ``git status`` (R1 B1).

PLAIN_RULES: dict[str, Any] = {
    "allow": ["Bash(git status:*)", "Bash(pytest:*)", "Bash(git push:*)"],
    "ask": ["Bash(git commit:*)"],
    "deny": ["Read(./.env)"],
    "additionalDirectories": ["/srv/shared"],
}


def _plain_settings(home: Path, data: dict[str, Any]) -> Path:
    path = home / ".claude" / "settings.json"
    path.write_text(json.dumps(data))
    return path


def _rules(account: Any) -> dict[str, list[str]]:
    permissions = _settings(account).get("permissions", {})
    return {name: permissions.get(name, []) for name in sharing.PERMISSION_LISTS}


def test_a_kimi_slot_takes_the_plain_claudes_rules_at_add_and_never_its_login(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    _plain_settings(
        fake_home,
        {
            "permissions": {**PLAIN_RULES, "defaultMode": "bypassPermissions"},
            "apiKeyHelper": "echo plain-helper",
            "env": {"ANTHROPIC_API_KEY": "sk-ant-plain", "ANTHROPIC_BASE_URL": "https://p.example"},
            "model": "opus",
        },
    )
    account = kimi_slots.add(FAKE_KEY).status.account
    settings = _settings(account)

    assert _rules(account) == {
        **PLAIN_RULES,
        "allow": [*provider.board_rules(), *PLAIN_RULES["allow"]],  # rlx's own, then the plain's
    }
    # Only the four lists: the plain claude's mode, model and login are not the slot's.
    assert "defaultMode" not in settings["permissions"] and "model" not in settings
    assert settings["apiKeyHelper"] == provider.key_helper(account.config_dir / provider.KEY_FILE)
    assert settings["env"]["ANTHROPIC_BASE_URL"] == "https://api.kimi.ai/coding/"
    assert "ANTHROPIC_API_KEY" not in settings["env"]
    assert "sk-ant-plain" not in sharing.settings_path(account).read_text()
    assert "SessionStart" in settings["hooks"]  # rlx's hooks, beside the rules
    # The control: an Anthropic slot made beside it has no rules written into it.
    other = core.create_account()
    assert not sharing.settings_path(other).exists()


def test_settings_sync_merges_the_plain_claudes_rules_and_the_slots_own_win(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    _plain_settings(fake_home, {"permissions": PLAIN_RULES})
    account = kimi_slots.add(FAKE_KEY).status.account
    anthropic = core.create_account()
    # The owner edits the slot's own rules: one of its own, and git push moved to ask.
    path = sharing.settings_path(account)
    own = json.loads(path.read_text())
    own["permissions"]["allow"] = ["Bash(make lint)", "Bash(git status:*)", "Bash(pytest:*)"]
    own["permissions"]["ask"].append("Bash(git push:*)")
    own["model"] = "k3.1-pro"
    path.write_text(json.dumps(own))
    # The plain claude's change: pytest dropped, a deny added, git push still allowed there.
    _plain_settings(
        fake_home,
        {
            "permissions": {
                **PLAIN_RULES,
                "allow": ["Bash(git status:*)", "Bash(git push:*)"],
                "deny": ["Read(./.env)", "Bash(rm -rf:*)"],
            },
            "model": "opus",
        },
    )

    result = CliRunner().invoke(app, ["accounts", "settings", "--sync"])

    assert result.exit_code == 0, result.output
    assert f"account {account.slot} has its own, with the plain claude's permissions" in (
        result.output
    )
    assert _rules(account) == {
        # Its own first, rlx's board commands made sure of again though the owner's edit
        # dropped them (board #31421); pytest gone with the plain claude's; git push stays
        # its own ask.
        "allow": ["Bash(make lint)", *provider.board_rules(), "Bash(git status:*)"],
        "ask": ["Bash(git push:*)", "Bash(git commit:*)"],
        "deny": ["Read(./.env)", "Bash(rm -rf:*)"],
        "additionalDirectories": ["/srv/shared"],
    }
    after = _settings(account)
    assert not path.is_symlink() and after["model"] == "k3.1-pro"  # its own model kept
    assert after["apiKeyHelper"].startswith("cat ") and FAKE_KEY not in path.read_text()
    assert after["env"]["ANTHROPIC_MODEL"] == "k3.1-pro"
    # The Anthropic slot beside it is linked, as it always was.
    assert sharing.settings_path(anthropic).is_symlink()
    assert not (anthropic.config_dir / sharing.MERGED_RECORD).exists()

    # Asked again with nothing changed: the same file, byte for byte.
    before = path.read_bytes()
    service.share_settings()
    assert path.read_bytes() == before
    # The listing says what it holds.
    _source, _refusal, held = service.settings_overview()
    assert {c.account.slot: c.outcome for c in held}[account.slot] == "merged"


def test_share_settings_merges_at_a_launch_on_a_kimi_slot_and_says_so_once(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, tmp_path: Path
) -> None:
    from aisquare.core.config import load_config, save_config

    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    assert _rules(account)["allow"] == provider.board_rules()  # no plain settings at the add
    _plain_settings(fake_home, {"permissions": PLAIN_RULES})
    config = load_config()
    config.accounts.share_settings = True
    save_config(config)

    notes = service.share_for_launch(tmp_path, account=account)

    assert notes == [f"account {account.slot} now holds the plain claude's permissions"]
    assert isinstance(notes[0], service.SharedNote)
    assert _rules(account) == {
        **PLAIN_RULES,
        "allow": [*provider.board_rules(), *PLAIN_RULES["allow"]],
    }
    assert service.share_for_launch(tmp_path, account=account) == []  # nothing new


def test_a_kimi_slot_allows_rlxs_board_commands_and_nothing_more(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31290/#31291: the owner's plain claude allows nothing, so with the merge alone a
    Kimi agent still waited for a person at the kickoff's ``aisquare task claim``."""
    _installed(monkeypatch)
    plain = _plain_settings(fake_home, {"permissions": {"allow": []}})
    account = kimi_slots.add(FAKE_KEY).status.account

    allow = _rules(account)["allow"]
    assert allow == [
        f"Bash({word} {command}:*)" for word in ("rlx", "aisquare") for command in BOARD_COMMANDS
    ]
    # Only the board's commands: no test runner, no commit, no mode that skips the asking, and
    # no whole group: `team spawn --bin <program> --exec` runs any program, `team bind --arg
    # --dangerously-skip-permissions` writes rlx's config (board #31501, B3).
    assert not any("pytest" in rule or "commit" in rule or rule == "Bash" for rule in allow)
    for command in ("team spawn", "team bind", "team harness", "team role", "task drop"):
        rule = f"Bash(aisquare {command}:*)"
        assert not sharing.catches(rule, allow), f"{command} is allowed"
    assert not set(provider.retired_board_rules()) & set(allow)
    assert "defaultMode" not in _settings(account)["permissions"]
    # The slot's own rules: a sync of a plain claude without them keeps them.
    service.share_settings()
    assert _rules(account)["allow"] == allow
    # A re-key adds one the owner took out back, and none twice; its own rules stay.
    path = sharing.settings_path(account)
    own = json.loads(path.read_text())
    own["permissions"]["allow"] = ["Bash(make lint)", *allow[1:]]
    path.write_text(json.dumps(own))
    kimi_slots.add(FAKE_KEY)
    assert _rules(account)["allow"] == ["Bash(make lint)", *allow[1:], allow[0]]
    # Never into the plain claude's or an Anthropic slot's.
    assert json.loads(plain.read_text()) == {"permissions": {"allow": []}}
    other = core.create_account()
    service.share_settings()
    assert "aisquare" not in plain.read_text() and sharing.settings_path(other).is_symlink()


def _as_made_before_h1(account: Any) -> None:
    """``account`` as rlx wrote a Kimi slot before the board rules (rc/kimi 10c64569d, the
    owner's slot 8): no permissions block, no merge record."""
    path = sharing.settings_path(account)
    settings = json.loads(path.read_text())
    settings.pop("permissions", None)
    path.write_text(json.dumps(settings))
    (account.config_dir / sharing.MERGED_RECORD).unlink(missing_ok=True)


def test_every_launch_onto_a_kimi_slot_makes_sure_it_allows_rlxs_board_commands(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31421: a slot made before the add wrote the rules never got them, at a spawn, a
    restart, a resume or a switch alike, and its agent waited at its first ``aisquare board``.
    Every one of them launches through ``account_provider.on_provider``, whatever
    ``[accounts] share_settings`` says (off here, its default)."""
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    _as_made_before_h1(account)
    anthropic = core.create_account()
    routed = account_provider.of_account(account)
    assert routed is not None and account_provider.of_account(anthropic) is None

    first = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)
    assert _rules(account)["allow"] == provider.board_rules()
    said = f"account {account.slot} now allows rlx's board commands ({SAID})"
    assert said in first.notes
    # Idempotent and silent once they are there: nothing written, nothing said.
    before = sharing.settings_path(account).read_bytes()
    again = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)
    assert sharing.settings_path(account).read_bytes() == before
    assert not any("board commands" in note for note in again.notes)
    # Its own rules kept, and the rest of the file: the key helper and Kimi's env.
    settings = _settings(account)
    assert settings["apiKeyHelper"].startswith("cat ") and settings["env"]
    # Never an Anthropic slot's.
    account_provider.on_provider(["claude"], {}, None, agent=core.AGENT)
    theirs = sharing.settings_path(anthropic)
    assert not theirs.exists() or "task:*" not in theirs.read_text()


@pytest.mark.parametrize("how", ["moved", "copied"])
def test_a_launch_after_the_home_moved_reads_the_key_where_it_is_now(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, tmp_path: Path, how: str
) -> None:
    """K1R of #824, MINOR 8: the key helper is an absolute path, written at the add and at a
    re-key only, and the home move leaves slots with hooks as they are. A home moved since left
    it naming a file gone (Claude Code then had no key); a copy, the old home's key. The next
    launch points it at the slot's key file where it is now, keeps the rest of the file, says
    so once, and then writes nothing."""
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    old_key = account.config_dir / provider.KEY_FILE
    assert _settings(account)["apiKeyHelper"] == provider.key_helper(old_key)

    old_home = paths.aisquare_home()
    new_home = tmp_path / "moved-home"
    if how == "moved":
        old_home.rename(new_home)
    else:
        shutil.copytree(old_home, new_home, symlinks=True)
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(new_home))
    moved = service.resolve(str(account.slot))
    routed = account_provider.of_account(moved)
    assert routed is not None
    new_key = routed.provider.key_path
    assert new_key.is_relative_to(new_home) and new_key.read_text().strip() == FAKE_KEY
    before = _settings(moved)

    launched = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)

    after = _settings(moved)
    assert after["apiKeyHelper"] == provider.key_helper(Path(os.path.realpath(new_key)))
    assert {k: v for k, v in after.items() if k != "apiKeyHelper"} == {
        k: v for k, v in before.items() if k != "apiKeyHelper"
    }
    said = f"account {account.slot}'s key is read from {new_key} now"
    assert any(note.startswith(said) for note in launched.notes), launched.notes
    written = sharing.settings_path(moved).read_bytes()
    again = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)
    assert sharing.settings_path(moved).read_bytes() == written, "once"
    assert not any("key is read from" in note for note in again.notes), again.notes


def test_the_board_rules_name_each_subcommand_under_both_spellings() -> None:
    assert provider.BOARD_COMMANDS == BOARD_COMMANDS
    assert provider.board_rules() == [
        f"Bash({word} {command}:*)" for word in ("rlx", "aisquare") for command in BOARD_COMMANDS
    ]
    assert provider.retired_board_rules() == WIDE
    assert provider.board_commands_said() == SAID
    assert provider.board_commands_said(("task done", "board")) == "task done, board"


def _holding_the_wide_rules(account: Any) -> list[str]:
    """``account`` as #767 left a Kimi slot: rlx's whole ``task`` and ``team`` groups in its
    own allow, among the rules it allows now and one of the owner's."""
    path = sharing.settings_path(account)
    settings = json.loads(path.read_text())
    allow = ["Bash(make lint)", *WIDE, *provider.board_rules()]
    settings["permissions"] = {"allow": allow}
    path.write_text(json.dumps(settings))
    return allow


def test_a_slot_holding_the_whole_groups_loses_them_at_its_next_launch_sync_and_rekey(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31501 (B3): a slot #767 wrote holds ``Bash(aisquare team:*)``, which lets its
    agent run ``team spawn --bin <program> --exec`` and ``team bind … --arg
    --dangerously-skip-permissions`` unasked. Its next launch takes them out and says so; so do
    ``accounts settings --sync``, a launch's share and a re-key. The owner's own rules stay."""
    _installed(monkeypatch)
    _plain_settings(fake_home, {"permissions": {"allow": []}})
    account = kimi_slots.add(FAKE_KEY).status.account
    routed = account_provider.of_account(account)
    assert routed is not None

    _holding_the_wide_rules(account)
    launched = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)
    assert _rules(account)["allow"] == ["Bash(make lint)", *provider.board_rules()]
    assert (
        f"account {account.slot} now allows rlx's board commands ({SAID}); "
        f"{', '.join(WIDE)} taken out: the rest of those commands asks"
    ) in launched.notes
    again = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)
    assert not any("board commands" in note for note in again.notes), "once"

    _holding_the_wide_rules(account)
    result = CliRunner().invoke(app, ["accounts", "settings", "--sync"])
    assert result.exit_code == 0, result.output
    assert _rules(account)["allow"] == ["Bash(make lint)", *provider.board_rules()]

    _holding_the_wide_rules(account)
    service._share_settings_into(account)  # `[accounts] share_settings` on, at a launch
    assert _rules(account)["allow"] == ["Bash(make lint)", *provider.board_rules()]

    _holding_the_wide_rules(account)
    (fake_home / ".claude" / "settings.json").unlink()  # the re-key's own write, no merge
    kimi_slots.add(FAKE_KEY)  # a re-key in place
    assert _rules(account)["allow"] == ["Bash(make lint)", *provider.board_rules()]


def test_a_plain_allow_of_a_whole_group_is_never_merged_and_a_plain_ask_of_one_still_is(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """The owner's plain claude allowing ``Bash(aisquare team:*)`` is for a session a reviewer
    or a person watches; on a Kimi slot nothing does, so the merge never gives it the slot.
    Asking about a whole group is the owner's to keep: ``Bash(aisquare task:*)`` asked is
    merged (Claude Code asks over the allow), as before the narrowing."""
    _installed(monkeypatch)
    _plain_settings(
        fake_home,
        {
            "permissions": {
                "allow": [*WIDE, "Bash(git status:*)"],
                "ask": ["Bash(aisquare task:*)", "Bash(aisquare:*)"],
            }
        },
    )
    account = kimi_slots.add(FAKE_KEY).status.account

    rules = _rules(account)
    assert rules["allow"] == [*provider.board_rules(), "Bash(git status:*)"]
    assert rules["ask"] == ["Bash(aisquare task:*)"], "the whole-rlx ask is still too broad"
    service.share_settings()
    assert _rules(account) == rules
    record = json.loads((account.config_dir / sharing.MERGED_RECORD).read_text())["added"]
    assert not set(WIDE) & set(record.get("allow", []))


def test_a_launch_says_when_it_cannot_allow_the_board_commands_and_still_launches(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    _as_made_before_h1(account)
    path = sharing.settings_path(account)
    elsewhere = fake_home / "elsewhere.json"
    elsewhere.write_text(path.read_text())
    path.unlink()
    path.symlink_to(elsewhere)
    before = elsewhere.read_bytes()
    routed = account_provider.of_account(account)
    assert routed is not None

    done = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT)

    assert done.argv[0] == "claude"
    assert any("are not allowed in" in note and "its agent asks" in note for note in done.notes)
    assert elsewhere.read_bytes() == before  # never written through the link


def test_settings_sync_and_a_launch_share_give_a_kimi_slot_made_before_them_the_rules(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    _plain_settings(fake_home, {"permissions": {"allow": []}})
    one = kimi_slots.add(FAKE_KEY).status.account
    two = kimi_slots.add(FAKE_KEY, new=True).status.account
    _as_made_before_h1(one)
    _as_made_before_h1(two)

    result = CliRunner().invoke(app, ["accounts", "settings", "--sync"])
    assert result.exit_code == 0, result.output
    assert _rules(one)["allow"] == provider.board_rules()
    _as_made_before_h1(two)
    service._share_settings_into(two)  # `[accounts] share_settings` on, at a launch
    assert _rules(two)["allow"] == provider.board_rules()
    # Theirs, never the plain claude's, and never recorded as merged from it.
    assert json.loads((fake_home / ".claude" / "settings.json").read_text()) == {
        "permissions": {"allow": []}
    }
    assert not json.loads((one.config_dir / sharing.MERGED_RECORD).read_text())["added"]


def test_a_plain_ask_is_dropped_only_when_it_is_broader_than_a_board_rule(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31421 and #31436: Claude Code ranks ask over allow whatever file a rule is in, so
    the plain claude's ``ask`` of ``Bash(aisquare:*)`` stopped every board command the slot
    allows ('Rule Bash(aisquare:*) from user settings says to ask'). One broader than a board
    rule is not merged; one on a single board command is the owner's to keep."""
    _installed(monkeypatch)
    broad = ["Bash", "Bash(*)", "Bash(aisquare:*)", "Bash(rlx *)"]
    narrow = ["Bash(aisquare task done:*)", "Bash(aisquare board)", "Bash(git commit:*)"]
    _plain_settings(fake_home, {"permissions": {"ask": [*broad, *narrow, "Bash(* --force)"]}})
    account = kimi_slots.add(FAKE_KEY).status.account

    assert _rules(account)["ask"] == [*narrow, "Bash(* --force)"]
    service.share_settings()  # the same at a sync
    assert _rules(account)["ask"] == [*narrow, "Bash(* --force)"]
    record = json.loads((account.config_dir / sharing.MERGED_RECORD).read_text())["added"]
    assert record["ask"] == [*narrow, "Bash(* --force)"]


def test_a_plain_deny_is_always_merged_and_a_launch_says_what_it_stops(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31436: dropping a plain deny that caught a board command let the Kimi agent run
    what the owner denied ('aisquare task done 1' ran unprompted; with plain ``Bash`` denied,
    ``ls`` did). A deny is merged whatever it catches, Claude Code refuses what it covers, and
    each launch says which board commands it stops."""
    _installed(monkeypatch)
    _plain_settings(
        fake_home,
        {"permissions": {"deny": ["Bash(aisquare task done:*)", "Read(./.env)"]}},
    )
    account = kimi_slots.add(FAKE_KEY).status.account
    assert _rules(account)["deny"] == ["Bash(aisquare task done:*)", "Read(./.env)"]
    assert _rules(account)["allow"] == provider.board_rules()
    routed = account_provider.of_account(account)
    assert routed is not None

    notes = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT).notes
    said = [note for note in notes if "denies" in note]
    assert said == [
        f"account {account.slot}'s settings.json denies Bash(aisquare task done:*): its agent "
        "will not run what that covers of rlx's board commands (task done)"
    ]

    # The broadest deny is kept too, and said for every board command.
    _plain_settings(fake_home, {"permissions": {"deny": ["Bash"]}})
    service.share_settings()
    assert _rules(account)["deny"] == ["Bash"]
    notes = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT).notes
    assert [note for note in notes if "denies" in note] == [
        f"account {account.slot}'s settings.json denies Bash: its agent will not run what that "
        f"covers of rlx's board commands ({SAID})"
    ]

    # No deny on a board command: nothing said.
    _plain_settings(fake_home, {"permissions": {"deny": ["Read(./.env)"]}})
    service.share_settings()
    notes = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT).notes
    assert not any("denies" in note for note in notes)


def test_a_plain_deny_or_ask_equal_to_a_board_rule_is_merged_and_said(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31441: rlx's own board rules in the slot's allow counted as the slot's decision,
    so a plain deny string-equal to one (``Bash(aisquare task claim:*)``) was dropped with no
    word, and the Kimi agent ran 'aisquare task claim 1' unprompted. They are rlx's, not the
    owner's: the deny is merged (Claude Code refuses over the allow), and so is an equal ask."""
    _installed(monkeypatch)
    denied = ["Bash(aisquare task claim:*)", "Bash(rlx board:*)"]
    _plain_settings(fake_home, {"permissions": {"deny": denied, "ask": ["Bash(aisquare note:*)"]}})
    account = kimi_slots.add(FAKE_KEY).status.account

    rules = _rules(account)
    assert rules["deny"] == denied and rules["ask"] == ["Bash(aisquare note:*)"]
    assert rules["allow"] == provider.board_rules()  # rlx's, and still there under the deny
    routed = account_provider.of_account(account)
    assert routed is not None
    notes = account_provider.on_provider(["claude"], {}, routed, agent=core.AGENT).notes
    assert [note for note in notes if "denies" in note] == [
        f"account {account.slot}'s settings.json denies Bash(aisquare task claim:*), "
        "Bash(rlx board:*): its agent will not run what that covers of rlx's board commands "
        "(task claim, board)"
    ]
    # A sync, and a launch that makes sure of the board rules again, keep them all.
    service.share_settings()
    assert _rules(account) == rules


def test_a_dropped_broad_ask_takes_the_plain_allows_it_overrode_with_it(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Board #31441: with the plain claude's ask of ``Bash(rlx *)`` dropped, its allow of
    ``Bash(rlx fleet ls:*)`` was merged, and 'rlx fleet ls' ran on the Kimi slot with no
    dialog, where the plain claude asks (ask beats allow). The allows that ask overrode are
    not merged; rlx's own rules and other tools' allows are."""
    _installed(monkeypatch)
    _plain_settings(
        fake_home,
        {
            "permissions": {
                "allow": [
                    "Bash(rlx fleet ls:*)",
                    "Bash(rlx)",
                    "Bash(git push:*)",
                    "Bash(aisquare task:*)",
                    "Read(./src/**)",
                ],
                "ask": ["Bash(rlx *)"],
            }
        },
    )
    account = kimi_slots.add(FAKE_KEY).status.account

    rules = _rules(account)
    assert rules["ask"] == []
    assert rules["allow"] == [*provider.board_rules(), "Bash(git push:*)", "Read(./src/**)"]

    # Bash asked of everything at the plain claude: no Bash allow of its comes along.
    merged, added = sharing.merged_permissions(
        {},
        {
            "permissions": {
                "ask": ["Bash"],
                "allow": ["Bash(git push:*)", "Bash(* --help)", "Read(x)"],
            }
        },
        {},
        clear_of=provider.board_rules(),
    )
    assert merged["permissions"]["allow"] == ["Read(x)"] and "ask" not in added


@pytest.mark.parametrize(
    ("ask", "allow", "overrode"),
    [
        ("Bash", "Bash(git push:*)", True),
        ("Bash(rlx *)", "Bash(rlx fleet ls:*)", True),
        ("Bash(rlx *)", "Bash(rlx)", True),
        ("Bash(aisquare:*)", "Bash(aisquare fleet top)", True),
        ("Bash(rlx *)", "Bash(* --help)", True),
        ("Bash(rlx *)", "Bash(git push:*)", False),
        ("Bash(aisquare:*)", "Read(./src/**)", False),
    ],
)
def test_which_plain_allows_a_broad_ask_overrode(ask: str, allow: str, overrode: bool) -> None:
    assert sharing.overlaps(ask, allow) is overrode


@pytest.mark.parametrize(
    ("rule", "wider"),
    [
        ("Bash", True),
        ("Bash(*)", True),
        ("Bash(:*)", True),
        ("Bash(aisquare:*)", True),
        ("Bash(rlx *)", True),
        ("Bash(aisq*)", True),
        ("Bash(aisquare board:*)", False),
        ("Bash(aisquare board)", False),
        ("Bash(aisquare task done:*)", False),
        ("Bash(aisquare fleet:*)", False),
        ("Bash(* --force)", False),
        ("Read(./.env)", False),
    ],
)
def test_which_plain_asks_are_broader_than_a_board_rule(rule: str, wider: bool) -> None:
    assert sharing.widens(rule, provider.board_rules()) is wider


@pytest.mark.parametrize(
    ("rule", "caught"),
    [
        ("Bash", True),
        ("Bash(*)", True),
        ("Bash(:*)", True),
        ("Bash(aisquare:*)", True),
        ("Bash(rlx *)", True),
        ("Bash(aisq*)", True),
        ("Bash(aisquare board)", True),
        ("Bash(aisquare board --json)", True),
        ("Bash(aisquare task done:*)", True),
        ("Bash(rlx   note:*)", True),
        ("Bash(aisquare boardgame)", False),
        ("Bash(aisquare fleet:*)", False),
        ("Bash(aisquare)", False),
        ("Bash(git push:*)", False),
        ("Bash(* --force)", False),
        ("Read(./.env)", False),
        ("WebFetch", False),
    ],
)
def test_which_plain_rules_would_catch_a_board_command(rule: str, caught: bool) -> None:
    assert sharing.catches(rule, provider.board_rules()) is caught


@pytest.mark.parametrize(
    "permissions",
    [
        "Bash(aisquare task:*)",
        ["Bash(aisquare task:*)"],
        {"allow": "Bash(aisquare task:*)", "deny": ["Bash(rm:*)"]},
    ],
    ids=["a string", "a list", "an allow that is a string"],
)
def test_permissions_claude_code_cannot_read_are_left_as_the_slot_has_them(
    tmp_path: Path, permissions: object
) -> None:
    """The board rules go into an ``allow`` list alone: a hand-written ``permissions`` of
    another shape is the owner's to fix, and a list written over it would hide what they
    meant. The key helper and Kimi's env are written all the same."""
    found = provider.SlotProvider(
        provider.KIMI,
        "global",
        provider.REGIONS["global"],
        provider.DEFAULT_MODEL,
        tmp_path / provider.KEY_FILE,
    )
    merged = provider.apply_settings({"permissions": permissions}, found)
    assert merged["permissions"] == permissions
    assert merged[provider.KEY_HELPER] and merged["env"]


def test_a_plain_settings_file_that_does_not_read_still_makes_the_slot_and_says_so(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, key_file: Path
) -> None:
    _installed(monkeypatch)
    (fake_home / ".claude" / "settings.json").write_text("{not json")
    account = kimi_slots.add(FAKE_KEY).status.account
    result = CliRunner().invoke(app, _rekey(account, key_file))
    assert result.exit_code == 0, result.output
    assert "permissions were not merged into it" in result.output
    assert "accounts settings --sync" in result.output
    assert provider.is_kimi(account) and _rules(account)["allow"] == provider.board_rules()


def test_removing_a_kimi_slot_deletes_its_key(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    notes: list[str] = []
    moved = service.remove(account, notes=notes)
    assert not (moved / provider.KEY_FILE).exists()
    assert (moved / core.MARKER).is_file()  # the rest is kept, as for any slot
    assert any("key file was deleted" in note for note in notes)
    assert core.managed_accounts() == []
    for path in moved.rglob("*"):
        if path.is_file():
            assert FAKE_KEY[-8:] not in path.read_text(errors="replace")


# --------------------------------------------------------------------- the commands


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "kimi.key"
    path.write_text(FAKE_KEY + "\n")
    os.chmod(path, 0o600)
    return path


def _rekey(account: Any, key_file: Path | str) -> list[str]:
    return [
        *("accounts", "add", "--kimi", "--slot"),
        str(account.slot),
        "--key-file",
        str(key_file),
    ]


def _keys(account: Any) -> str:
    return Path(account.config_dir / provider.KEY_FILE).read_text(encoding="utf-8").strip()


@pytest.mark.parametrize("more", [[], ["--new"], ["--agent", "kimi"], ["--region", "global"]])
def test_accounts_add_kimi_adds_none_and_names_kimi_codes_own_way_in_one_sentence(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, key_file: Path, more: list[str]
) -> None:
    """0.10.8: Kimi Code is offered, Claude Code on a Kimi key no more. No key is asked for, none
    is sent, and where such an account is here its key's replacement is named beside."""
    _installed(monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(service, "http_get", lambda url, headers: asked.append(url))
    words = ["accounts", "add", "--kimi", *more, "--key-file", str(key_file)]
    refused = CliRunner().invoke(app, words)
    said = " ".join(refused.output.split())
    assert refused.exit_code == 1
    assert said == (
        "✗ rlx adds no new account that runs Claude Code on a Kimi key: add a Kimi Code account "
        "with rlx accounts add --agent kimi"
    )
    assert core.managed_accounts() == [] and asked == []

    monkeypatch.setattr(service, "http_get", kimi)
    first = kimi_slots.add(FAKE_KEY).status.account
    beside = " ".join(CliRunner().invoke(app, words).output.split())
    again = f"rlx accounts add --kimi --slot {first.slot}"
    assert beside == f"{said}, or replace the key of account {first.slot} with {again}"

    monkeypatch.setattr(service, "http_get", Kimi(takes={GLOBAL: OTHER_KEY}))
    second = kimi_slots.add(OTHER_KEY, new=True).status.account
    several = " ".join(CliRunner().invoke(app, words).output.split())
    both = f"{first.slot}, {second.slot}"
    command = "rlx accounts add --kimi --slot <slot>"
    assert several == f"{said}, or replace the key of one of accounts {both} with {command}"
    assert [a.slot for a in core.managed_accounts()] == [first.slot, second.slot]


def test_the_command_replaces_the_key_of_the_slot_it_names(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, key_file: Path
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    result = CliRunner().invoke(app, _rekey(account, key_file))
    assert result.exit_code == 0, result.output
    kind = provider.KIMI_ROW.shown
    assert f"Replaced the key of {kind} account {account.slot}" in result.output, result.output
    assert FAKE_KEY not in result.output and FAKE_KEY[-8:] not in result.output

    result = CliRunner().invoke(app, ["--json", *_rekey(account, key_file)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["refreshed"] == account.slot and payload["added"] is None
    assert payload["provider"]["region"] == "global"
    assert [a.slot for a in core.managed_accounts()] == [account.slot]


def test_a_key_kimi_refuses_exits_non_zero_and_leaves_the_slot_its_own(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, key_file: Path
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    monkeypatch.setattr(service, "http_get", Kimi())
    result = CliRunner().invoke(app, _rekey(account, key_file))
    assert result.exit_code != 0
    assert "Kimi refused the key" in result.output and "Nothing was changed" in result.output
    assert FAKE_KEY[-8:] not in result.output
    assert _keys(account) == FAKE_KEY


def test_the_command_reads_the_key_from_stdin(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    result = CliRunner().invoke(app, _rekey(account, "-"), input=FAKE_KEY + "\n")
    assert result.exit_code == 0, result.output
    assert _keys(account) == FAKE_KEY


def test_a_slot_of_another_kind_is_refused_and_no_new_one_is_suggested(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi, key_file: Path
) -> None:
    _installed(monkeypatch)
    plain = core.create_account()
    refused = CliRunner().invoke(app, _rekey(plain, key_file))
    said = " ".join(refused.output.split())
    assert refused.exit_code != 0
    assert said.endswith(f"✗ slot {plain.slot} is not a Kimi account — its key cannot be replaced")


def test_the_kimi_flags_go_with_kimi_only(fake_home: Path, key_file: Path) -> None:
    result = CliRunner().invoke(app, ["accounts", "add", "--key-file", str(key_file)])
    assert result.exit_code != 0 and "goes with --ergo or --kimi only" in result.output
    words = ["accounts", "add", "--kimi", "--slot", "2", "--agent", "codex"]
    result = CliRunner().invoke(app, words)
    assert result.exit_code != 0 and "takes no --agent" in result.output


def test_without_a_terminal_the_command_asks_for_a_key_file(fake_home: Path) -> None:
    result = CliRunner().invoke(app, ["accounts", "add", "--kimi", "--slot", "2"])
    assert result.exit_code != 0 and "--key-file" in result.output


def test_a_key_account_bound_by_its_old_words_is_still_found(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """Up to 0.10.7 it read ``Kimi Code key`` where an email would be, and could be named so."""
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    for words in ("Kimi Code key", "kimi code key", "Claude Code on Kimi"):
        assert service.resolve(words).slot == account.slot, words


def test_app_settings_preset_account_names_a_kimi_slot_by_its_kind_with_its_mark(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """App settings' preset account select names a slot on a Kimi key by its kind, where an
    email would be; a plain slot as before."""
    from aisquare.cli.ui.views.app_settings import account_options
    from aisquare.models import ClaudeAccount

    _installed(monkeypatch)  # Claude Code found by the test, not by PATH: Windows has no stand-in
    account = kimi_slots.add(FAKE_KEY).status.account
    plain = ClaudeAccount(slot=1, config_dir=fake_home / ".claude")
    shown = {value: label.plain for label, value in account_options([plain, account], None)}
    assert shown[str(account.slot)] == f"{account.slot} · Claude Code on Kimi (beta)"
    assert shown["1"] == "1 · not signed in"


def test_accounts_list_shows_the_provider(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    result = CliRunner().invoke(app, ["accounts", "list"], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    (row,) = [line for line in result.output.splitlines() if line.startswith(str(account.slot))]
    # its kind with the beta mark, as every place a person sees it (RP3c, 0.10.5), by the name
    # the pickers give it, never Kimi (beta) (RP3c tester, seq 12455)
    assert "Claude Code on Kimi (beta) · global" in row and "k3.1-pro" in row and "✓" in row
    assert "not signed in" not in row and "@" not in row

    result = CliRunner().invoke(app, ["--json", "accounts", "list"])
    assert result.exit_code == 0, result.output
    rows = json.loads(result.output)["accounts"]
    (kimi_row,) = [r for r in rows if r["account"]["slot"] == account.slot]
    assert kimi_row["provider"]["name"] == "kimi" and kimi_row["signed_in"] is True
    assert kimi_row["hooks_installed"] is True
    assert all(r.get("provider") is None for r in rows if r["account"]["slot"] != account.slot)
    assert FAKE_KEY not in result.output


def test_accounts_list_says_a_kimi_slot_is_out_of_automatic_selection_and_how_to_opt_it_in(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """R1 S10: a new Kimi slot is out of automatic selection until the owner opts it in
    (decision #31237), and the list read as if a launch could pick it."""
    from aisquare.core import program

    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    core.create_account()  # an Anthropic slot beside it: never marked
    enable = program.words("accounts", "enable", str(account.slot))

    def listed() -> tuple[str, str, dict[str, Any]]:
        shown = CliRunner().invoke(app, ["accounts", "list"], env={"COLUMNS": "200"})
        assert shown.exit_code == 0, shown.output
        (row,) = [line for line in shown.output.splitlines() if line.startswith(str(account.slot))]
        read = CliRunner().invoke(app, ["--json", "accounts", "list"])
        assert read.exit_code == 0, read.output
        rows = json.loads(read.output)["accounts"]
        assert all(r.get("provider") is None for r in rows if r["account"]["slot"] != account.slot)
        (kimi_row,) = [r for r in rows if r["account"]["slot"] == account.slot]
        return shown.output, row, kimi_row["provider"]

    output, row, shown = listed()
    assert "(auto off)" in row and output.count("(auto off)") == 1
    assert (
        f"account {account.slot} on {provider.KIMI_ROW.shown} is out of automatic selection "
        "until you "
        f"opt it in: {enable};"
    ) in output, output
    assert shown["automatic"] is False and shown["enable"] == enable

    result = CliRunner().invoke(app, ["accounts", "enable", str(account.slot)])
    assert result.exit_code == 0, result.output
    output, row, shown = listed()
    assert "(auto off)" not in output and "out of automatic selection" not in output
    assert shown["automatic"] is True and "enable" not in shown


def test_the_opt_in_command_names_a_number_two_agents_hold_as_the_table_does() -> None:
    """A bare number another agent's account holds too is refused (#100's reopen): the
    command says ``claude-code:8``, as the table's slot column does."""
    from aisquare.cli import accounts as accounts_cli
    from aisquare.models import (
        AccountProvider,
        AccountsOverview,
        ClaudeAccount,
        ClaudeAccountStatus,
        ClaudeInstall,
    )

    held = AccountProvider(
        name="kimi", region="global", base_url=provider.REGIONS["global"], model="k3.1-pro"
    )
    kimi = ClaudeAccount(slot=8, config_dir=Path("/x/8"), managed=True)
    codex = ClaudeAccount(agent="codex", slot=8, config_dir=Path("/x/c8"), managed=True)
    overview = AccountsOverview(
        claude=ClaudeInstall(installed=True),
        accounts=[
            ClaudeAccountStatus(account=kimi, label="account 8", provider=held),
            ClaudeAccountStatus(account=codex, label="codex 8"),
        ],
    )
    (kimi_row, codex_row) = json.loads(accounts_cli._overview_json(overview))["accounts"]
    assert kimi_row["provider"]["enable"].endswith(f" accounts enable {core.qualified_ref(kimi)}")
    assert core.qualified_ref(kimi) != "8"
    assert codex_row.get("provider") is None


def test_the_provider_is_found_by_config_dir_and_by_number(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    """A slot's provider by the home an environment names, by the home itself, or by its
    number: one home, ``account_provider.in_env``/``of_home``/``of_slot`` (review R1,
    duplication row 2: the seam's own ``provider_for`` pair, which nothing but this test
    called, is gone)."""
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    other = core.create_account()
    home = core.kind(core.AGENT).home_env

    def in_env(config_dir: Path, agent: str | None = core.AGENT) -> account_provider.Routed | None:
        return account_provider.in_env({home: str(config_dir)}, agent)

    found = in_env(account.config_dir)
    assert found is not None and found.host == "api.kimi.ai" and found.label == "Kimi"
    assert found.account.slot == account.slot
    assert in_env(account.config_dir, None) == found  # the one agent a provider backs
    assert account_provider.of_slot(core.AGENT, account.slot) == found
    assert account_provider.of_home(core.AGENT, account.config_dir) == found
    # The controls: an Anthropic slot, the plain one, another agent's id, a stray folder.
    assert in_env(other.config_dir) is None
    assert account_provider.of_slot(core.AGENT, other.slot) is None
    assert account_provider.of_slot(core.AGENT, core.DEFAULT_SLOT) is None
    assert account_provider.of_slot(core.AGENT, None) is None
    assert in_env(account.config_dir, "codex") is None
    assert account_provider.of_slot("codex", account.slot) is None
    assert in_env(fake_home) is None
    assert account_provider.of_home(core.AGENT, other.config_dir) is None
    assert account_provider.of_home(core.AGENT, fake_home) is None
    assert account_provider.of_home("codex", account.config_dir) is None


@pytest.mark.parametrize(
    "recorded",
    [
        {"name": "kimi", "region": "europe", "model": "k3.1-pro"},
        {"name": "kimi", "region": 7, "model": "k3.1-pro"},
        {"name": "kimi", "region": "global", "model": "k3.1-pro", "key_file": 3},
        {"name": "other", "region": "global", "model": "k3.1-pro"},
        "kimi",
    ],
)
def test_a_marker_that_names_no_usable_provider_is_an_anthropic_slot(
    fake_home: Path, recorded: object
) -> None:
    account = core.create_account()
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text())
    data["provider"] = recorded
    marker.write_text(json.dumps(data))
    assert provider.provider_of(account) is None
    assert not provider.forget_key(account)


def test_a_key_that_cannot_be_made_owner_only_is_not_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(atomic, "write_replacing", lambda *a, **k: False)
    path = tmp_path / provider.KEY_FILE
    path.write_text("half")
    with pytest.raises(OSError, match="owner alone"):
        provider.write_key(path, FAKE_KEY)
    assert not path.exists()


def test_forgetting_a_key_already_gone_is_no_error(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, kimi: Kimi
) -> None:
    _installed(monkeypatch)
    account = kimi_slots.add(FAKE_KEY).status.account
    assert provider.forget_key(account)
    assert not provider.forget_key(account)
    assert provider.read_key(provider.provider_of(account)) is None  # type: ignore[arg-type]


def test_reading_the_provider_keeps_no_parse_in_the_shared_cache(fake_home: Path) -> None:
    """The A1 tester's blocker on #742: read through ``core.parsed_files``, every Anthropic
    slot's marker took a place in the LRU the overview keeps for ``.claude.json``."""
    from aisquare.core import parsed_files

    account = core.create_account()
    before = set(parsed_files._KEPT)
    assert provider.provider_of(account) is None
    assert provider.is_kimi(account) is False
    assert not {key for key in set(parsed_files._KEPT) - before if key[0].name == core.MARKER}


# --------------------------------------------------------------------- what a lookup costs


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """``parsed_files``' clock, five seconds ahead of the files' times: every marker here has
    settled, as on a machine whose slots were made before today. Move it on by adding to it."""
    import time

    from aisquare.core import parsed_files

    skew = [5_000_000_000]
    monkeypatch.setattr(parsed_files, "_clock", lambda: time.time_ns() + skew[0])
    return skew


def _marker_stats(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every ``os.stat`` of a slot's marker from now on."""
    seen: list[str] = []
    real = os.stat

    def counting(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if os.fspath(path).endswith(core.MARKER):
            seen.append(os.fspath(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counting)
    return seen


def test_an_anthropic_only_pass_stats_each_marker_once_for_its_provider(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, clock: list[int], tmp_path: Path
) -> None:
    """R1 (4): on a machine with no Kimi account, the provider lookup took an overview, a
    choice, a usage read and a launch's environment from 43 marker stats to 206. Each
    marker's "no provider" answer is now stat'ed once a pass: the pass costs at most one stat
    a slot more than the same pass with no lookup at all, and its questions asked again
    within the second cost none."""
    from aisquare.core.orchestrator import team_project
    from aisquare.core.store import store_session
    from tests.test_usage_aware_accounts import _payload, _slot, _Usage

    accounts = [_slot(f"u{n}@example.com", f"tok-{n}") for n in range(7)]
    fetch = _Usage({f"tok-{n}": _payload(10 + n) for n in range(7)})
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    project = team_project(root)
    with store_session() as store:
        store.onboard_project(project)

    def one_pass() -> int:
        clock[0] += 2_000_000_000  # asq's next tick: past what was fresh
        with monkeypatch.context() as scoped:
            seen = _marker_stats(scoped)
            service.overview()
            service.choose(role="coder", project=project, fetch=fetch)
            service.read_usage(accounts, fetch=fetch)
            service.session_env(accounts[0])
            return len(seen)

    one_pass()  # warm: the parse caches and the markers' answers
    with_lookup = one_pass()
    with monkeypatch.context() as no_lookup:
        no_lookup.setattr(provider, "_recorded", lambda marker: None)
        without = one_pass()
    assert with_lookup - without <= len(accounts), (with_lookup, without)
    assert all(not provider.is_kimi(account) for account in accounts)
    # The same questions again within the second: no marker stat for the provider at all.
    seen = _marker_stats(monkeypatch)
    for account in accounts:
        assert provider.provider_of(account) is None and not provider.launch_drops(account)
    assert seen == []


def test_a_marker_rewritten_within_its_timestamp_granularity_is_read_again(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Board #31249: the marker cache kept a read with no racy-window guard, so a same-size
    write inside one timestamp tick read stale. A fresh marker's answer is not kept."""
    from aisquare.core import parsed_files

    monkeypatch.setattr(parsed_files, "CTIME_IN_SIGNATURE", False)  # as on Windows
    account = core.create_account()
    marker = account.config_dir / core.MARKER
    before = os.stat(marker)
    plain = json.loads(marker.read_text())
    assert provider.provider_of(account) is None
    kimi = {**plain, "provider": {"name": "kimi", "region": "global", "model": "k3.1-pro"}}
    body = json.dumps(kimi)
    padded = json.dumps(plain).ljust(len(body))
    assert provider.provider_of(account) is None
    # Same inode, size and modification time: a write a coarse clock and no ctime cannot see.
    marker.write_text(padded)
    with marker.open("r+", encoding="utf-8") as handle:
        handle.write(body.ljust(len(padded)))
    os.utime(marker, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(marker)
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        len(padded),
        before.st_mtime_ns,
    )
    found = provider.provider_of(account)
    assert found is not None and found.region == "global"


def test_a_settled_marker_is_read_once_and_a_change_is_read_at_once(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, clock: list[int], kimi: Kimi
) -> None:
    from aisquare.core import parsed_files

    _installed(monkeypatch)
    plain = core.create_account()
    reads: list[Path] = []
    real_read = parsed_files.read_signed

    def counting(path: Path) -> Any:
        reads.append(path)
        return real_read(path)

    monkeypatch.setattr(parsed_files, "read_signed", counting)
    assert provider.provider_of(plain) is None and provider.provider_of(plain) is None
    clock[0] += 2_000_000_000
    assert provider.provider_of(plain) is None  # stat'ed again, not read again
    assert reads == [plain.config_dir / core.MARKER]
    # A Kimi answer is stat'ed at every call: a re-key's model is read at once.
    account = kimi_slots.add(FAKE_KEY).status.account
    assert provider.provider_of(account).model == "k3.1-pro"  # type: ignore[union-attr]
    kimi_slots.add(FAKE_KEY, model="k3.1-pro[1m]")
    assert provider.provider_of(account).model == "k3.1-pro[1m]"  # type: ignore[union-attr]


def test_a_slot_number_reused_for_a_kimi_account_is_read_as_one_at_once(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, clock: list[int], kimi: Kimi
) -> None:
    """Within the second an Anthropic slot's "no provider" is handed out without a stat, a
    Kimi slot made at its number in this process is read as Kimi: its writer forgets it."""
    _installed(monkeypatch)
    anthropic = core.create_account()
    assert provider.provider_of(anthropic) is None
    service.remove(anthropic)
    account = kimi_slots.add(FAKE_KEY).status.account
    assert account.slot == anthropic.slot
    assert provider.is_kimi(account)


def test_a_key_cut_short_is_refused_before_anything_is_asked(kimi: Kimi) -> None:
    with pytest.raises(kimi_slots.KimiError, match="not a whole key"):
        kimi_slots.add("sk-kimi-test-0000…")
    assert kimi.asked == []


def test_a_marker_gone_or_not_json_names_no_provider(fake_home: Path) -> None:
    account = core.create_account()
    marker = account.config_dir / core.MARKER
    marker.write_text("{not json")
    assert provider.provider_of(account) is None
    marker.unlink()
    assert provider.provider_of(account) is None
