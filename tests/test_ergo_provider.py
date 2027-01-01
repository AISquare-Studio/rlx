"""Amazon Ergo as a Claude Code provider (EG2): the provider table, an Ergo slot's settings and
launch, its refusals, its crossing, its limits, its spend and its Doctor row.

Ergo runs on Amazon Bedrock through rlx's own local bridge (EG1, ``services.bedrock_bridge``),
which these tests never start: ``services.provider_bridge.bridge`` answers with a stand-in that
records what it was asked. Every slot is made in a redirected home (``fake_home``), every key is
a fake, and no test sends anything anywhere.

Each Ergo claim has Kimi's beside it, unchanged: the seam grew a second row, and the first
reads as it did.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts as core
from aisquare.core import claude_sharing as sharing
from aisquare.core import pricing, program
from aisquare.core.agent_adapters import claude_ergo, claude_kimi, claude_provided
from aisquare.core.agent_adapters import claude_provider as provider
from aisquare.models import AccountProvider, ClaudeAccount, ClaudeAccountStatus, UsageSpend
from aisquare.services import (
    account_provider,
    diagnostics,
    metrics,
    provider_bridge,
    provider_slots,
)
from aisquare.services import claude_accounts as service
from aisquare.services.bedrock_bridge import lifecycle, slot_files
from tests.fsperms import can_symlink
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _two_slots_with_usage,
    claude_on_path,
    project,
    repo,
    tmux,
)

ERGO_KEY = "ABSKZmFrZS1lcmdvLWtleS1mb3ItdGVzdHMtb25seQ=="
GLOBAL_ID = "global.amazon.ergo-1.0"
US_ID = "us.amazon.ergo-1.0"
BRIDGE_URL = "http://127.0.0.1:53211"


class Bridge:
    """A stand-in for ``services.bedrock_bridge`` as EG1 round 2 (#953 at 48b1c938) has it:
    what it was asked, never a process. ``port`` is where the next ``ensure_running`` answers
    (a new port is a new token there, so the slot's settings must name it again)."""

    def __init__(self, *, state: str = "running", fails: bool = False) -> None:
        self.ensured: list[Any] = []
        self.forgotten: list[Path] = []
        self.sessions = 0  # the slot's Claude Code sessions running now, by the bridge's check
        self.state = state
        self.fails = fails
        self.port = 53211

    def BridgeSlot(self, **fields: Any) -> SimpleNamespace:
        return SimpleNamespace(**fields)

    def ensure_running(self, slot: Any) -> SimpleNamespace:
        if self.fails:
            raise OSError(f"port {self.port} is taken by another program")
        self.ensured.append(slot)
        return SimpleNamespace(
            base_url=f"http://127.0.0.1:{self.port}", port=self.port, pid=4242, token_path=None
        )

    def settings_for(self, slot: Any, running: Any) -> dict[str, Any]:
        return {
            "apiKeyHelper": "rlx-bridge-token-helper",
            "env": {"ANTHROPIC_BASE_URL": running.base_url},  # EG1 sets no TTL (seq 11485)
        }

    def status(self, config_dir: Path) -> SimpleNamespace:
        return SimpleNamespace(state=self.state, port=53211, pid=4242, last_error=None)

    def forget(self, config_dir: Path) -> None:
        self.forgotten.append(config_dir)

    def running_sessions(self, config_dir: Path) -> int:
        return self.sessions

    def stop(self, config_dir: Path) -> bool:
        return True  # round 2: whether no bridge runs after it


@pytest.fixture
def bridge(monkeypatch: pytest.MonkeyPatch) -> Bridge:
    found = Bridge()
    monkeypatch.setattr(provider_bridge, "bridge", lambda: found)
    return found


def _slot(region: str = "us-west-2", model: str = GLOBAL_ID, *, key: str | None = ERGO_KEY) -> Any:
    """An Ergo slot on disk as the add leaves it: marker, key file, settings (the stand-in
    bridge's)."""
    account = core.create_account(core.AGENT)
    provider_slots.write_slot(
        account, key or "x", provider=provider.ERGO, region=region, model=model
    )
    if key is None:
        (account.config_dir / provider.ERGO_KEY_FILE).unlink()
    return account


def _kimi_slot() -> Any:
    account = core.create_account(core.AGENT)
    provider_slots.write_slot(
        account,
        "sk-kimi-test-0000-fake",
        provider=provider.KIMI,
        region="global",
        model=provider.DEFAULT_MODEL,
    )
    return account


def _settings(account: ClaudeAccount) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(sharing.settings_path(account).read_text())
    return loaded


def _absolute(path: Path) -> str:
    """``path`` as a Claude Code permission rule names an absolute path, by hand: ``//`` and
    its POSIX form, a Windows drive as ``/c``."""
    posix = path.as_posix()
    if sys.platform == "win32":
        drive, _, rest = posix.partition(":")
        posix = f"/{drive.lower()}{rest}"
    return "/" + posix


def _file_rules(config_dir: Path) -> list[str]:
    """The file-tool denies of an Ergo slot in ``config_dir``: its key file and its bridge's
    folder, as the folder is spelled and, where a link is on the way, as it really is."""
    rules: list[str] = []
    for each in (config_dir, Path(os.path.realpath(config_dir))):
        key = _absolute(each / provider.ERGO_KEY_FILE)
        bridged = _absolute(slot_files.folder(each))
        for rule in (f"Read({key})", f"Edit({key})", f"Read({bridged}/**)"):
            if rule not in rules:
                rules.append(rule)
    return rules


# --------------------------------------------------------------------- the table


def test_the_table_has_kimi_first_and_ergo_beside_it_with_kimis_row_as_it_was() -> None:
    assert list(provider.PROVIDERS) == [provider.KIMI, provider.ERGO]
    kimi = provider.PROVIDERS[provider.KIMI]
    assert (kimi.label, kimi.identity, kimi.key_file) == (
        "Claude Code on Kimi",
        "Claude Code on Kimi",
        "kimi-code.key",
    )
    assert kimi.base_url("global") == provider.REGIONS["global"]
    assert kimi.base_url("us-west-2") is None
    assert kimi.effort == provider.EFFORT and not kimi.extra_env and not kimi.denied
    assert not kimi.bridged and not kimi.priced

    ergo = provider.PROVIDERS[provider.ERGO]
    assert ergo.label == "Amazon Ergo" and "Bedrock" in ergo.identity
    assert ergo.base_url("us-west-2") == "https://bedrock-runtime.us-west-2.amazonaws.com"
    assert ergo.base_url("eu-central-1") == "https://bedrock-runtime.eu-central-1.amazonaws.com"
    assert ergo.base_url("global") is None and ergo.base_url("kimi.ai") is None
    assert ergo.bridged and ergo.priced
    assert set(ergo.models) == {GLOBAL_ID, US_ID}


def test_a_region_or_profile_that_cannot_serve_ergo_is_said_before_any_request() -> None:
    assert provider.ergo_misfit("us-west-2", "global") is None
    assert provider.ergo_misfit("eu-central-1", "global") is None
    assert provider.ergo_misfit("us-east-1", "us") is None
    us_only = provider.ergo_misfit("eu-central-1", "us")
    assert us_only is not None and "eu-central-1" in us_only
    assert provider.ergo_misfit("us west 2", "global") is not None
    assert provider.ergo_misfit("us-west-2", "eu") is not None


def test_each_slot_is_its_own_providers_and_the_plain_slot_is_nobodys(
    fake_home: Path, bridge: Bridge
) -> None:
    ergo, kimi = _slot(), _kimi_slot()
    plain = core.create_account(core.AGENT)
    assert provider.is_ergo(ergo) and provider.is_provided(ergo) and not provider.is_kimi(ergo)
    assert provider.is_kimi(kimi) and provider.is_provided(kimi) and not provider.is_ergo(kimi)
    assert not provider.is_provided(plain) and provider.provider_of(plain) is None
    found = provider.provider_of(ergo)
    assert found is not None
    assert (found.region, found.model, found.profile) == ("us-west-2", GLOBAL_ID, "global")
    assert found.key == "ergo@us-west-2/global"
    assert provider.provider_of(kimi).key == "kimi@global"  # type: ignore[union-attr]


def test_a_region_is_matched_whole() -> None:
    """Review nit 11: a Region with a newline after it is no Region (``fullmatch``, not ``$``)."""
    assert provider.bedrock_url("us-east-1") == "https://bedrock-runtime.us-east-1.amazonaws.com"
    assert provider.bedrock_url("us-east-1\n") is None
    assert provider.ergo_misfit("us-east-1\n", "global") is not None


def test_a_marker_naming_a_region_bedrock_has_no_spelling_for_is_no_ergo_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    provider.update_marker(
        account,
        lambda data: data[provider.MARKER_FIELD].update(region="not a region") or True,
    )
    assert provider.provider_of(account) is None


def test_a_hand_edited_marker_with_the_us_profile_outside_the_us_is_no_ergo_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's K16 on #146: the US-only profile is served from US Regions alone, so a
    marker edited to it in eu-central-1 reads as no Ergo slot, as the add refuses it."""
    account = _slot("eu-central-1")
    assert provider.provider_of(account) is not None
    provider.update_marker(
        account, lambda data: data[provider.MARKER_FIELD].update(model=US_ID) or True
    )
    assert provider.provider_of(account) is None


# --------------------------------------------------------------------- settings


def test_an_ergo_slots_env_pins_every_model_var_the_window_and_the_bridge_spec_vars() -> None:
    env = provider.settings_env(US_ID, BRIDGE_URL, provider=provider.ERGO)
    assert env[provider.BASE_URL_VAR] == BRIDGE_URL
    assert all(env[name] == US_ID for name in provider.MODEL_VARS)
    assert all(env[name] == "1000000" for name in provider.WINDOW_VARS)
    assert env["CLAUDE_CODE_ALWAYS_ENABLE_EFFORT"] == "1"
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "32000"
    assert env["CLAUDE_CODE_ATTRIBUTION_HEADER"] == "0"
    assert env["CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS"] == "1"
    # No pinned effort: /effort stays the person's, Ergo's own default (medium) holds.
    assert provider.EFFORT_VAR not in env and provider.ERGO_EFFORT == "medium"

    kimi = provider.settings_env(provider.DEFAULT_MODEL, provider.REGIONS["global"])
    assert kimi[provider.EFFORT_VAR] == provider.EFFORT
    assert "CLAUDE_CODE_ALWAYS_ENABLE_EFFORT" not in kimi


def test_an_ergo_slots_settings_are_its_bridges_and_deny_web_search(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    settings = _settings(account)
    assert settings["apiKeyHelper"] == "rlx-bridge-token-helper"
    assert settings["env"]["ANTHROPIC_BASE_URL"] == BRIDGE_URL
    assert settings["env"]["CLAUDE_CODE_API_KEY_HELPER_TTL_MS"] == "60000"
    assert "bedrock-runtime" not in json.dumps(settings)  # Claude Code talks to the bridge
    assert ERGO_KEY not in json.dumps(settings)  # the key is the bridge's to read
    assert settings["permissions"]["deny"] == ["WebSearch", *_file_rules(account.config_dir)]
    assert set(provider.board_rules()) <= set(settings["permissions"]["allow"])
    (slot,) = bridge.ensured
    assert (slot.region, slot.profile) == ("us-west-2", GLOBAL_ID)
    assert slot.key_path == account.config_dir / provider.ERGO_KEY_FILE


def test_a_bridged_providers_settings_are_refused_without_its_bridge(
    fake_home: Path, bridge: Bridge
) -> None:
    found = provider.provider_of(_slot())
    assert found is not None
    with pytest.raises(ValueError, match="bridge"):
        provider.apply_settings({}, found)
    with pytest.raises(ValueError, match="ANTHROPIC_BASE_URL"):
        provider.apply_settings({}, found, bridge={"apiKeyHelper": "x", "env": {}})


def test_a_deny_of_its_own_is_kept_beside_web_search(fake_home: Path, bridge: Bridge) -> None:
    account = _slot()
    found = provider.provider_of(account)
    assert found is not None
    merged = provider.apply_settings(
        {"permissions": {"deny": ["Bash(rm:*)"]}, "hooks": {"Stop": []}},
        found,
        bridge=Bridge().settings_for(None, SimpleNamespace(base_url=BRIDGE_URL)),
    )
    assert merged["permissions"]["deny"] == [
        "Bash(rm:*)",
        "WebSearch",
        *_file_rules(account.config_dir),
    ]
    assert merged["hooks"] == {"Stop": []}


def test_an_ergo_slot_denies_agents_file_tools_on_its_key_and_its_bridges_folder(
    fake_home: Path, bridge: Bridge
) -> None:
    """The key is long-term and the bridge alone reads it: the slot's settings deny Claude
    Code's file tools on the key file and on the bridge's folder (its token, config and log),
    by absolute paths (``//``: a single ``/`` would anchor at the settings file's folder). A
    Kimi slot's settings guard the same files, and keep its web search (test_key_denies.py)."""
    account = _slot()
    deny = _settings(account)["permissions"]["deny"]
    key = account.config_dir / provider.ERGO_KEY_FILE
    assert key.is_file()
    assert f"Read({_absolute(key)})" in deny and f"Edit({_absolute(key)})" in deny
    assert f"Read({_absolute(slot_files.folder(account.config_dir))}/**)" in deny
    assert all(rule.startswith(("WebSearch", "Read(//", "Edit(//")) for rule in deny), deny
    kimi = _settings(_kimi_slot())
    assert kimi["permissions"]["deny"] == _file_rules(account.config_dir), kimi


def test_a_re_key_writes_the_file_tool_denies_again_and_keeps_the_slots_own(
    fake_home: Path, bridge: Bridge
) -> None:
    """A slot whose denies are gone (made before them, or edited by hand) has them again at a
    re-key, its own rules kept."""
    account = _slot()
    target = sharing.settings_path(account)
    settings = _settings(account)
    settings["permissions"]["deny"] = ["Bash(rm:*)"]
    target.write_text(json.dumps(settings), encoding="utf-8")
    provider_slots.write_slot(
        account, ERGO_KEY, provider=provider.ERGO, region="us-east-1", model=GLOBAL_ID
    )  # re-keyed in place
    deny = _settings(account)["permissions"]["deny"]
    assert deny == ["Bash(rm:*)", "WebSearch", *_file_rules(account.config_dir)]


def test_a_moved_home_gets_the_file_tool_denies_for_its_new_place_at_the_next_launch(
    fake_home: Path, bridge: Bridge, tmp_path: Path
) -> None:
    """After a home move the slot's folder is elsewhere: the launch's bridge step writes the
    denies for the new place. The old place's stay: a deny is never dropped, and the old home
    stays a link to the new one for a release."""
    account = _slot()
    before = _file_rules(account.config_dir)
    moved_to = tmp_path / "moved-home" / account.config_dir.name
    moved_to.parent.mkdir()
    shutil.move(str(account.config_dir), str(moved_to))
    moved = account.model_copy(update={"config_dir": moved_to})
    routed = account_provider.of_account(moved)
    assert routed is not None and routed.provider.key_path.parent == moved_to
    account_provider.keep_bridge(routed)
    deny = _settings(moved)["permissions"]["deny"]
    assert deny == ["WebSearch", *before, *_file_rules(moved_to)]


def test_a_rule_names_an_absolute_path_as_claude_code_reads_one() -> None:
    """``//`` then the POSIX path; a Windows drive as Claude Code normalizes it; what a rule's
    gitignore-style match reads as a pattern escaped, so the path is matched as spelled."""
    assert provider.rule_path(PurePosixPath("/Users/a/s/k.key")) == "//Users/a/s/k.key"
    assert provider.rule_path(PureWindowsPath(r"C:\Users\a\s\k.key")) == "//c/Users/a/s/k.key"
    assert provider.rule_path(PurePosixPath("/h/a[1]/b*?")) == "//h/a\\[1]/b\\*\\?"


@pytest.mark.skipif(not can_symlink(), reason="this machine makes no symbolic links")
def test_a_slot_reached_through_a_link_denies_both_spellings(
    fake_home: Path, bridge: Bridge, tmp_path: Path
) -> None:
    account = _slot()
    link = tmp_path / "linked-slot"
    link.symlink_to(account.config_dir, target_is_directory=True)
    found = provider.provider_of(account.model_copy(update={"config_dir": link}))
    assert found is not None
    rules = provider.denied_rules(found)
    for each in (link, Path(os.path.realpath(link))):
        assert f"Read({_absolute(each / provider.ERGO_KEY_FILE)})" in rules, rules
        assert f"Read({_absolute(slot_files.folder(each))}/**)" in rules, rules


# --------------------------------------------------------------------- launch


def test_every_model_a_launch_names_is_the_slots_profile_and_effort_is_ergos_scale(
    fake_home: Path, bridge: Bridge
) -> None:
    found = provider.provider_of(_slot(model=US_ID))
    assert found is not None
    args, notes = provider.map_launch_args(
        ["--model", "opus", "--effort", "ultracode", "-p", "hi"],
        found,
        claude_ergo.RULES,
        slot=1,
    )
    assert args == ["--model", US_ID, "--effort", "max", "-p", "hi"]
    assert notes
    with pytest.raises(provider.ModelRefused, match="Ergo"):
        provider.map_launch_args(["--model", "k3.1-pro"], found, claude_ergo.RULES, slot=1)
    assert claude_provided.refusal(_slot(), ["gpt-5"]) is not None
    assert claude_provided.refusal(_slot(), ["sonnet", None]) is None


def test_the_launch_rewrite_onto_an_ergo_slot_pins_its_profile_and_keeps_thinking_on(
    fake_home: Path, bridge: Bridge
) -> None:
    """``account_provider.on_provider``, the one rewrite every launching seam calls, end to
    end on an Ergo slot (through ``claude_provided.launch_argv``): the shell's Anthropic login
    dropped, its bridge made sure of, the permission mode kept out of auto (whose check is
    Anthropic's server's), every ``--model`` the slot's profile, ``--effort`` on Ergo's scale,
    and a shell's ``MAX_THINKING_TOKENS=0`` dropped, as Ergo always reasons."""
    account = _slot(model=US_ID)
    routed = account_provider.of_account(account)
    assert routed is not None
    env = {"ANTHROPIC_API_KEY": "sk-ant-not-a-real-key", "MAX_THINKING_TOKENS": "0"}
    argv = ["claude", "--model", "opus", "--effort", "ultracode", "-p", "hi"]

    done = account_provider.on_provider(argv, env, routed, agent=core.AGENT)

    assert done.argv == [
        "claude",
        "--permission-mode",
        "acceptEdits",  # auto mode's check is Anthropic's own server's
        "--model",
        US_ID,
        "--effort",
        "max",
        "-p",
        "hi",
    ]
    assert env == {}
    said = " · ".join(done.notes)
    assert "ANTHROPIC_API_KEY" in said and "MAX_THINKING_TOKENS dropped" in said, said
    assert "sk-ant-not-a-real-key" not in said


def test_the_provided_seam_says_each_thing_in_ergos_words_on_an_ergo_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    """``claude_provided``'s one-line answers on an Ergo slot are Ergo's (its rules, its key's
    words, its re-key and what enabling did); on an account of Anthropic's, none."""
    found = provider.provider_of(_slot())
    assert found is not None
    assert claude_provided.rules(found) is claude_ergo.RULES
    assert claude_provided.no_key(found) == claude_ergo.NO_KEY
    assert claude_provided.key_file_reason(found) == claude_ergo.NO_KEY  # its file is whole
    assert "--ergo --slot 7" in claude_provided.rekey_fix(found, 7)
    assert claude_provided.enabled_note(_slot()) == (
        "it runs on Amazon Ergo, and is now in automatic selection"
    )
    plain = core.create_account(core.AGENT)
    assert claude_provided.plan_label(plain) is None
    assert claude_provided.enabled_note(plain) is None


def test_a_launch_already_on_the_slots_profile_and_scale_is_left_as_it_is(
    fake_home: Path, bridge: Bridge
) -> None:
    """The seam's rewrite says nothing of what needs no change: the slot's own profile as the
    model and the fallback, an effort already on Ergo's scale; an effort no scale knows is
    left for the caller to refuse, as on any slot."""
    found = provider.provider_of(_slot(model=US_ID))
    assert found is not None
    asked = ["--model", US_ID, "--fallback-model", US_ID, "--effort", "high", "--effort", "x"]
    args, chosen = provider.map_launch_args(asked, found, claude_ergo.RULES, slot=1)
    effort = ["--effort", "high"]  # every --effort is the one chosen (Claude Code reads the last)
    assert args == ["--model", US_ID, "--fallback-model", US_ID, *effort, *effort]
    assert (chosen.model, chosen.effort, chosen.notes) == (US_ID, "high", ())


def test_ergos_slot_settings_deny_web_search_and_leave_what_claude_code_cannot_read(
    fake_home: Path, bridge: Bridge
) -> None:
    """``permissions.deny`` gains WebSearch where it lacks it (only Anthropic's API runs it),
    once; a ``permissions`` or ``deny`` Claude Code would not read is left as it is. A marker
    for a Region no Bedrock host has is refused at its making."""
    found = provider.provider_of(_slot())
    assert found is not None
    rules = provider.denied_rules(found)
    denied = provider.with_denied({"permissions": {"deny": ["Bash(rm:*)"]}}, rules)
    assert denied["permissions"]["deny"] == ["Bash(rm:*)", *rules]
    assert provider.with_denied(denied, rules) is denied
    for unreadable in ({"permissions": "all"}, {"permissions": {"deny": "WebSearch"}}):
        assert provider.with_denied(unreadable, rules) is unreadable
    with pytest.raises(KeyError):
        provider.marker_record("not a region", GLOBAL_ID, provider=provider.ERGO)


def test_a_launch_onto_an_ergo_slot_makes_sure_of_its_bridge_first(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    bridge.ensured.clear()
    routed = account_provider.of_account(account)
    assert routed is not None
    account_provider.allow_board(routed)
    assert len(bridge.ensured) == 1


def test_a_bridge_that_will_not_start_stops_the_launch_before_anything_runs(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    bridge.fails = True
    routed = account_provider.of_account(account)
    assert routed is not None
    with pytest.raises(provider.ModelRefused, match="did not start"):
        account_provider.allow_board(routed)


def test_a_bridge_back_on_a_new_port_has_the_launch_rewrite_the_slots_settings(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's N5/R8 on #146: a bridge that exited idle comes back on another port, with a
    new token its fail-closed key helper hands only to settings naming that port. The next
    launch writes the new port over the old (and says so once); the provider's env, the TTL
    and what else the file holds are kept, and a launch with nothing changed writes nothing."""
    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    path = sharing.settings_path(account)
    held = _settings(account)
    held["hooks"] = {"Stop": []}
    path.write_text(json.dumps(held))
    started = len(bridge.ensured)  # the add's own start
    assert account_provider.keep_bridge(routed) == []  # same port: nothing to write
    bridge.port = 53299
    said = account_provider.keep_bridge(routed)
    after = _settings(account)
    assert said == [f"{routed.name} now reaches Amazon Ergo through rlx's Bedrock bridge"]
    assert after["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:53299"
    assert after["env"]["CLAUDE_CODE_API_KEY_HELPER_TTL_MS"] == str(provider.BRIDGE_TTL_MS)
    assert after["env"]["ANTHROPIC_MODEL"] == GLOBAL_ID and after["hooks"] == {"Stop": []}
    assert account_provider.keep_bridge(routed) == []  # written once
    assert len(bridge.ensured) == started + 3  # every launch asked the bridge to run


def test_settings_that_cannot_name_the_bridge_stop_the_launch_and_a_link_is_left_alone(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 6: the bridge's key helper fails closed, so a launch whose settings.json
    cannot be made to name the bridge stops before anything runs. A settings.json that is a
    link is refused, never unlinked: what it points to keeps what it holds."""
    from aisquare.core import atomic

    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    bridge.port = 53299  # a new port: the settings must be written again

    def refused(*args: Any, **kwargs: Any) -> None:
        raise PermissionError("read-only")

    with monkeypatch.context() as patched:
        patched.setattr(atomic, "write_replacing", refused)
        with pytest.raises(provider.ModelRefused, match="does not name its Bedrock bridge"):
            account_provider.allow_board(routed)

    if not can_symlink():  # pragma: no cover - a privilege CI holds and a laptop does not
        pytest.skip("this machine cannot create symlinks (needs privilege on Windows)")
    settings = sharing.settings_path(account)
    shared = fake_home / "shared-settings.json"
    shared.write_text('{"hooks": {"Stop": []}}\n')
    settings.unlink()
    settings.symlink_to(shared)
    with pytest.raises(provider.ModelRefused, match="a link") as linked:
        account_provider.allow_board(routed)
    assert settings.is_symlink() and shared.read_text() == '{"hooks": {"Stop": []}}\n'
    assert not _nested(str(linked.value)), str(linked.value)


# --------------------------------------------------------------------- refusals


def _ergo_marked(account: ClaudeAccount, region: str = "us-west-2") -> ClaudeAccount:
    """``account`` made Ergo-backed by its marker and key file alone, no bridge started (as
    ``tests/test_kimi_fleet.py``'s ``_kimi`` makes a Kimi slot)."""
    marker = account.config_dir / core.MARKER
    data = json.loads(marker.read_text(encoding="utf-8"))
    data[provider.MARKER_FIELD] = provider.marker_record(region, GLOBAL_ID, provider=provider.ERGO)
    marker.write_text(json.dumps(data, indent=2), encoding="utf-8")
    key = account.config_dir / provider.ERGO_KEY_FILE
    key.write_text(ERGO_KEY + "\n", encoding="utf-8")
    key.chmod(0o600)
    assert provider.is_ergo(account)
    return account


@pytest.mark.parametrize(
    "asked",
    [{"model": "claude-opus-5-5"}, {"agent_args": ["--model", "claude-opus-5-5"]}],
    ids=["--model", "the-agents-own-args"],
)
def test_a_spawn_onto_an_ergo_slot_refuses_an_anthropic_model_before_its_window_opens(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    asked: dict[str, Any],
) -> None:
    """The tester's S7b on #146 (only Kimi's was tested): an Anthropic id asked of an Ergo slot,
    as the spawn's model or in the agent's own arguments, is refused in Ergo's words before a
    window opens or a row is written."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet
    from aisquare.services.fleet import FleetError

    _two_slots_with_usage(monkeypatch, work=10, personal=10)
    ergo = _ergo_marked(next(one for one in core.managed_accounts() if one.slot == 2))
    spawned = len(tmux.spawned)
    with pytest.raises(FleetError) as refused:
        fleet.spawn(project, "coder", worktree=False, account=str(ergo.slot), **asked)
    said = str(refused.value)
    assert "Amazon Ergo" in said and "'claude-opus-5-5'" in said, said
    assert len(tmux.spawned) == spawned
    with store_session() as store:
        assert store.live_fleet_agents() == []


def _ergo_env() -> dict[str, str]:
    env = provider.settings_env(GLOBAL_ID, BRIDGE_URL, provider=provider.ERGO)
    env["ANTHROPIC_API_KEY"] = "sk-ant-not-a-real-key"
    return env


def test_every_kimi_refusal_applies_to_an_ergo_slot(fake_home: Path, bridge: Bridge) -> None:
    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    remote = account_provider.remote_control_refusal(routed)
    assert remote is not None and "Amazon Ergo" in remote and "Remote Control" in remote
    home_var = core.kind(core.AGENT).home_env
    traced = account_provider.tracing_refusal({home_var: str(account.config_dir)})
    assert traced is not None and "Amazon Ergo" in traced
    direct = account_provider.anthropic_api_refusal(_ergo_env())
    assert direct is not None and "Amazon Ergo" in direct
    assert "sk-ant-not-a-real-key" not in direct
    assert "carries an Amazon Ergo session's routing" in direct  # never "a Amazon" (N2)


def test_an_operators_own_loopback_gateway_is_no_ergo_session() -> None:
    env = {"ANTHROPIC_BASE_URL": "http://127.0.0.1:4000", "ANTHROPIC_MODEL": "claude-opus-4-5"}
    assert account_provider.routing_provider(env) is None
    assert account_provider.anthropic_api_refusal(env) is None


def test_only_a_loopback_base_url_beside_an_ergo_pin_reads_as_an_ergo_session() -> None:
    """The tester's R1 on #146: an Ergo slot's base URL is its bridge's, on loopback. An
    operator's own remote gateway with an Ergo id as its model alias is theirs, and keeps its
    base URL and logins; the same pin on loopback is an Ergo session's."""
    remote = {"ANTHROPIC_BASE_URL": "https://gateway.example.test", "ANTHROPIC_MODEL": GLOBAL_ID}
    assert account_provider.routing_provider(remote) is None
    assert account_provider.inherited_routing(remote) == ()
    local = {**remote, "ANTHROPIC_BASE_URL": BRIDGE_URL}
    assert account_provider.routing_provider(local) is provider.ERGO_ROW


def test_ergo_pins_a_tmux_server_kept_without_their_base_url_still_read_as_ergos() -> None:
    """The tester's R2 on #146: a tmux server first started from an Ergo pane holds its pins
    with the base URL stripped (``core.spawn.tmux_client_env``). Its windows' environment is
    still an Ergo session's: no Anthropic API call is made from it."""
    env = _ergo_env()
    del env[provider.BASE_URL_VAR]
    assert account_provider.routing_provider(env) is provider.ERGO_ROW
    refused = account_provider.anthropic_api_refusal(env)
    assert refused is not None and "Amazon Ergo" in refused


def test_a_launch_from_an_ergo_pane_onto_an_anthropic_account_drops_the_whole_block() -> None:
    """The tester's R3/R4 on #146: what an Ergo session hands its children is its settings'
    whole env, its own extra variables and the key helper's TTL among them. A launch onto an
    Anthropic account from its pane drops every one, or that session would run with Ergo's
    output cap, no attribution header, no betas and a one-minute key helper."""
    env = _ergo_env()
    env[provider.BRIDGE_TTL_VAR] = str(provider.BRIDGE_TTL_MS)
    env["PATH"] = "/usr/bin"
    names = account_provider.inherited_routing(env)
    for name in (*provider.ERGO_ENV, provider.BRIDGE_TTL_VAR, "ANTHROPIC_API_KEY"):
        assert name in names, name
    dropped = account_provider.scrub(env, None)
    assert set(dropped) >= {*provider.ERGO_ENV, provider.BRIDGE_TTL_VAR, "ANTHROPIC_API_KEY"}
    assert env == {"PATH": "/usr/bin"}


def test_a_launch_onto_an_ergo_slot_drops_the_shells_anthropic_login(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's S2 on #146: Claude Code prefers an inherited ``ANTHROPIC_API_KEY`` to the
    slot's key helper, so it would send that key to the bridge in place of the bridge's token
    (and the bridge refuses it). A launch onto an Ergo slot drops every such login."""
    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    assert set(provider.LOGIN_OVERRIDES) <= set(provider.launch_drops(account))
    assert "ANTHROPIC_API_KEY" in provider.LOGIN_OVERRIDES
    env = {"ANTHROPIC_API_KEY": "sk-ant-not-a-real-key", "PATH": "/usr/bin"}
    assert "ANTHROPIC_API_KEY" in account_provider.scrub(env, routed)
    assert env == {"PATH": "/usr/bin"}


# --------------------------------------------------------------------- crossing


def _nested(words: str) -> bool:
    """Whether ``words`` hold a parenthesis inside another, or two side by side: ``(Bedrock)
    (account 2)`` (the tester's T5 on #146)."""
    depth = 0
    for char in words:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth > 1:
            return True
    return ") (" in words


def test_a_session_never_moves_between_kimi_ergo_or_two_ergo_routes(
    fake_home: Path, bridge: Bridge
) -> None:
    west = _slot("us-west-2")
    east = _slot("us-east-1")
    west_too = _slot("us-west-2")
    kimi = _kimi_slot()
    agent = core.AGENT
    refused = account_provider.crossing(agent, west.slot, kimi)
    assert refused is not None and "Amazon Ergo" in refused and "a Kimi account" in refused
    assert account_provider.crossing(agent, kimi.slot, west) is not None
    assert account_provider.crossing(agent, west.slot, east) is not None
    assert account_provider.crossing(agent, west.slot, west_too) is None
    plain = core.create_account(agent)
    assert account_provider.crossing(agent, plain.slot, west) is not None


def test_a_refusal_between_two_routes_of_one_provider_names_both_routes(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's N1 on #146: an Ergo session refused another Region's or profile's account,
    and a Kimi China session a global one, read "between model providers … another Amazon Ergo
    account" with an Amazon Ergo account as the target. Each names both routes instead, says a
    session stays on its own, and offers an account on it; a restart's note says the same."""
    agent = core.AGENT
    west, west_us = _slot("us-west-2"), _slot("us-west-2", US_ID)
    china = core.create_account(core.AGENT)
    provider_slots.write_slot(
        china,
        "sk-kimi-test-0000-fake",
        provider=provider.KIMI,
        region="china",
        model=provider.DEFAULT_MODEL,
    )
    kimi = _kimi_slot()  # global
    said = {
        "ergo": account_provider.crossing(agent, west.slot, west_us),
        "kimi": account_provider.crossing(agent, china.slot, kimi),
    }
    routes = {
        "ergo": (
            "Amazon Ergo · us-west-2 · global profile (Bedrock)",
            "Amazon Ergo · us-west-2 · us profile (Bedrock)",
        ),
        "kimi": ("Kimi · China (kimi.com)", "Kimi · global (kimi.ai)"),
    }
    for name, refused in said.items():
        source, target = routes[name]
        assert refused is not None and "between model providers" not in refused, refused
        assert f"runs on {source}" in refused and f"runs on {target}" in refused, refused
        assert f"another account on {source}" in refused, refused
        assert not _nested(refused), refused
    note = account_provider.crossing_note(agent, west.slot, west_us)
    assert "between model providers" not in note
    assert routes["ergo"][0] in note and routes["ergo"][1] in note
    # Two providers still read as two providers.
    across = account_provider.crossing(agent, west.slot, kimi)
    assert across is not None and "between model providers" in across
    assert f"it runs on Amazon Ergo (account {west.slot}) and" in across, across


def test_a_session_keeps_the_route_it_ran_on_after_a_rekey_moves_its_slot(
    fake_home: Path, bridge: Bridge
) -> None:
    """Review nit 12: the launch spec records an Ergo session's route, not the name alone, so
    a re-key that moves its slot to another Region leaves the session on the route that wrote
    its thinking. Kimi's still records its bare name, as every Kimi spec on disk says it."""
    agent = core.AGENT
    west, east = _slot("us-west-2"), _slot("us-east-1")
    ran = account_provider.recorded(agent, account_provider.of_account(west))
    assert ran == f"{provider.ERGO}@us-west-2/global"
    assert provider.provider_named(ran) == provider.ERGO
    kimi_ran = account_provider.recorded(agent, account_provider.of_account(_kimi_slot()))
    assert kimi_ran == provider.KIMI
    provider_slots.write_slot(
        west, ERGO_KEY, provider=provider.ERGO, region="us-east-1", model=GLOBAL_ID
    )  # re-keyed in place: the slot now calls us-east-1
    assert account_provider.crossing(agent, west.slot, east, ran_on=ran) is not None
    assert account_provider.crossing(agent, west.slot, east) is None  # a session from now on


def test_a_slot_re_keyed_to_another_route_since_is_said_re_keyed_not_removed(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's T2 on #146 (round 2): a session recorded on its slot's route, the slot
    re-keyed to another Region since, was refused as on "slot 2, since removed", and the slot
    is there. Each refusal says the slot was re-keyed and to which route, with no parenthesis
    inside or beside another (T5). A restart's note onto that slot says its account was
    re-keyed; onto another account, where that one runs."""
    agent = core.AGENT
    west, east = _slot("us-west-2"), _slot("us-east-1")
    ran = account_provider.recorded(agent, account_provider.of_account(west))
    provider_slots.write_slot(
        west, ERGO_KEY, provider=provider.ERGO, region="us-east-1", model=GLOBAL_ID
    )
    west_route = "Amazon Ergo · us-west-2 · global profile (Bedrock)"
    east_route = "Amazon Ergo · us-east-1 · global profile (Bedrock)"
    rekeyed = f"account {west.slot}, re-keyed since to {east_route}"
    said = {
        "one-provider": account_provider.crossing(agent, west.slot, east, ran_on=ran),
        "two-providers": account_provider.crossing(agent, west.slot, _kimi_slot(), ran_on=ran),
    }
    for refused in said.values():
        assert refused is not None and rekeyed in refused, refused
        assert "since removed" not in refused and not _nested(refused), refused
    assert f"it runs on {west_route}, through {rekeyed}, and account {east.slot} runs on " in str(
        said["one-provider"]
    )
    assert f"it runs on Amazon Ergo, through {rekeyed}, and account" in str(said["two-providers"])

    restart = account_provider.crossing_note(agent, west.slot, west, ran_on=ran)
    assert f"ran on {west_route} and its account was re-keyed since to {east_route}:" in restart
    onto = account_provider.crossing_note(agent, west.slot, east, ran_on=ran)
    assert f"ran on {west_route} and the account it moves to runs on {east_route}:" in onto


# --------------------------------------------------------------------- limits


def test_a_bedrock_throttle_is_a_per_minute_limit_on_that_slot_alone() -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    said = "ThrottlingException: Too many tokens, please wait before trying again."
    assert claude_ergo.limit_window(said) == claude_ergo.THROTTLED
    notice = core.ergo_limit_notice(said, now=now)
    assert notice is not None and notice.resets_at == now + timedelta(minutes=1)
    assert claude_ergo.limit_window("AccessDeniedException: not authorized") is None
    assert claude_kimi.limit_window(said) is None  # Kimi's reading is Kimi's
    assert not hasattr(claude_ergo, "failure_words")  # no words nothing reads (review 8)
    assert "busy" in claude_ergo.BUSY and "quota" in claude_ergo.BUSY  # the feed line's


def test_a_kimi_slots_429_never_reads_as_bedrocks_one_minute_throttle(
    fake_home: Path, bridge: Bridge
) -> None:
    """``parse_limit_notice`` with the slot in hand: Bedrock's throttle on an Ergo slot, Kimi's
    reading alone on a Kimi slot (review 10). "Too many requests" is in Bedrock's words."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    said = "API Error: Request rejected (429) · Too many requests"
    on_ergo = core.parse_limit_notice(said, account=_slot(), now=now)
    assert on_ergo is not None and on_ergo.window == claude_ergo.THROTTLED
    on_kimi = core.parse_limit_notice(said, account=_kimi_slot(), now=now)
    assert on_kimi is None or on_kimi.window != claude_ergo.THROTTLED


THROTTLE = (
    "API Error: Request rejected (429) · ThrottlingException: Too many tokens, please wait "
    "before trying again."
)


def test_the_slots_own_notice_reads_bedrocks_throttle_on_an_ergo_slot_alone(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's U12 on #146: the store side (``provider_limit_notice``, what the hook asks
    with the session's slot) reads Bedrock's throttle as a one-minute notice on an Ergo slot,
    and as nothing on a Kimi slot, an Anthropic one or a slot that is gone."""
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    ergo, kimi, anthropic = _slot(), _kimi_slot(), core.create_account(core.AGENT)
    notice = service.provider_limit_notice(ergo.slot, THROTTLE, now=now)
    assert notice is not None and notice.window == claude_ergo.THROTTLED
    assert notice.resets_at == now + timedelta(minutes=1)
    for slot in (kimi.slot, anthropic.slot, 99, None):
        assert service.provider_limit_notice(slot, THROTTLE, now=now) is None, slot


def test_a_bedrock_throttle_parks_an_ergo_row_a_minute_and_says_busy_through_stop_failure(
    fake_home: Path, bridge: Bridge, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's U5 and U6 on #146: Claude Code's ``StopFailure`` with Bedrock's throttle,
    on a fleet row on an Ergo slot. The hook reads it with the slot (``hooks._provider_notice``),
    so the row is limited for a minute, the slot is marked for that window, and the feed line
    says Bedrock is busy or the quota spent, never a plan's limit."""
    from typer.testing import CliRunner

    from aisquare.cli.app import app
    from aisquare.core.orchestrator import team_project
    from aisquare.core.store import store_session
    from aisquare.services import hooks as hooks_service
    from aisquare.services import team as team_service
    from tests.test_usage_aware_accounts import _events, _fleet_row, _session, _state

    monkeypatch.setattr(team_service, "_nudge_manager", lambda project_id, *, reason, board: None)
    monkeypatch.setattr(hooks_service, "_detach", lambda argv: None)
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    work = team_project(root)
    with store_session() as store:
        store.onboard_project(work)
    ergo = _slot()
    _session(work, "sess-ergo")
    _fleet_row(work, "agt_ergo", "coder-ergo", "sess-ergo")
    with store_session() as store:
        row = store.fleet_agent_for_session("sess-ergo")
        assert row is not None
        store.upsert_fleet_agent(row.model_copy(update={"account_slot": ergo.slot}))
    before = datetime.now(tz=UTC)  # the hook's clock
    payload = {
        "hook_event_name": "StopFailure",
        "error": "rate_limit",
        "session_id": "sess-ergo",
        "cwd": str(work.root),
        "last_assistant_message": THROTTLE,
    }

    result = CliRunner().invoke(app, ["hook", "stop-failure"], input=json.dumps(payload))

    assert result.exit_code == 0, result.output
    state, resets = _state("sess-ergo")
    assert state == "limited" and resets is not None
    assert before + timedelta(seconds=55) <= resets <= datetime.now(tz=UTC) + timedelta(minutes=1)
    marks = service.limit_marks(now=before).get(service.account_key(ergo), [])
    assert [mark.window for mark in marks] == [claude_ergo.THROTTLED]
    limited = [text for kind, text in _events(work) if kind == "limited"]
    assert len(limited) == 1 and f"coder-ergo is throttled: {claude_ergo.BUSY}" in limited[0]
    assert "hit its" not in limited[0]


# --------------------------------------------------------------------- price and spend


def test_ergo_is_priced_as_bedrock_lists_it_never_as_anthropics() -> None:
    tokens = pricing.RequestTokens(input=1_000_000, output=1_000_000)
    assert pricing.cost_usd(GLOBAL_ID, tokens) == pytest.approx(4.0)
    assert pricing.cost_usd(US_ID, tokens) == pytest.approx(4.4)
    cached = pricing.RequestTokens(cache_read=1_000_000)
    assert pricing.cost_usd(GLOBAL_ID, cached) == pytest.approx(0.03)
    assert pricing.cost_usd(f"{GLOBAL_ID}[1m]", tokens) == pytest.approx(4.0)


def test_a_summary_of_ergo_turns_cites_bedrocks_list_and_claudes_still_anthropics() -> None:
    """Review finding 2: Ergo's dollars are Bedrock's, so the list a summary prints under them
    is Bedrock's and its date, while Claude turns keep Anthropic's (``metrics._price_lists``,
    what ``metrics stats`` and the token summary print)."""
    bedrock = {
        "agent": "Amazon Ergo",
        "as_of": pricing.ERGO_PRICES_AS_OF,
        "source": pricing.ERGO_PRICES_SOURCE,
    }
    assert metrics._price_lists([GLOBAL_ID]) == [bedrock]
    assert metrics._price_lists([f"{US_ID}[1m]"]) == [bedrock]
    [anthropic] = metrics._price_lists(["claude-opus-5-5"])
    assert (anthropic["agent"], anthropic["source"]) == ("Claude Code", pricing.PRICES_SOURCE)
    both = metrics.price_lists_with_cost({"claude-opus-5-5": 2.0, GLOBAL_ID: 1.0})
    assert [(listed["agent"], cost) for listed, cost in both] == [
        ("Claude Code", 2.0),
        ("Amazon Ergo", 1.0),
    ]


def _turn(ident: str, stamp: str, model: str, *, out: int, cache_read: int = 0) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": stamp,
            "message": {
                "id": ident,
                "model": model,
                "usage": {
                    "input_tokens": 1_000_000,
                    "output_tokens": out,
                    "cache_read_input_tokens": cache_read,
                },
            },
        }
    )


def test_spend_prices_each_request_once_by_local_day_and_month(tmp_path: Path) -> None:
    zone = timezone(timedelta(hours=-8))
    folder = tmp_path / "projects" / "work"
    folder.mkdir(parents=True)
    lines = [
        # Today (local): one request written as two blocks, the larger usage counts.
        _turn("msg_1", "2026-12-13T18:00:00Z", GLOBAL_ID, out=0),
        _turn("msg_1", "2026-12-13T18:00:01Z", GLOBAL_ID, out=1_000_000),
        # 07:30 UTC on the 13th is still the 12th at UTC-8: this month, not today.
        _turn("msg_2", "2026-12-13T07:30:00Z", US_ID, out=0),
        # Last month: neither.
        _turn("msg_3", "2026-11-30T12:00:00Z", GLOBAL_ID, out=1_000_000),
    ]
    (folder / "session.jsonl").write_text("\n".join(lines) + "\n")
    now = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)
    spent = claude_ergo.spend_of(tmp_path, profile=GLOBAL_ID, now=now, tz=zone)
    assert spent.today_usd == pytest.approx(4.0)
    assert spent.month_usd == pytest.approx(4.0 + 1.1)
    assert spent.unpriced == 0
    assert spent.said == "$4.00 today · $5.10 this month"
    assert "estimate" in spent.basis


def test_a_torn_transcript_is_priced_for_what_it_can_be_read_and_read_once(
    tmp_path: Path,
) -> None:
    """The spend reader never raises on a line: a torn write, a line that is no turn, one with
    no usage or no time are skipped; a cache write counted from either of Claude Code's
    spellings. A file read once is not read again until it changes, and one removed since
    is forgotten."""
    folder = tmp_path / "projects" / "work"
    folder.mkdir(parents=True)
    written = json.loads(_turn("msg_2", "2026-12-10T12:00:00Z", GLOBAL_ID, out=0))
    written["message"]["usage"] = {
        "input_tokens": 0,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000},
    }
    lines = [
        _turn("msg_1", "2026-12-10T12:00:00Z", GLOBAL_ID, out=0),  # $1.00
        json.dumps(written),  # a 5-minute cache write of 1M: $1.25
        '{"type": "assistant", "message": {"usage": ',  # torn mid-write
        json.dumps(["assistant", "usage"]),  # no object
        json.dumps({"type": "user", "message": {"usage": {}}, "x": "assistant"}),
        json.dumps({"type": "assistant", "message": {"id": "msg_3"}, "usage": 1}),
        json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 9}}}),  # no time
        json.dumps(
            {
                "type": "assistant",
                "timestamp": "not a time",
                "message": {"usage": {"output_tokens": 1}},
            }
        ),
    ]
    session = folder / "session.jsonl"
    session.write_text("\n".join(lines) + "\n")
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    first = claude_ergo.spend_of(tmp_path, profile=GLOBAL_ID, now=now, tz=UTC)
    assert first.month_usd == pytest.approx(1.0 + 1.25) and first.unpriced == 0
    again = claude_ergo.spend_of(tmp_path, profile=GLOBAL_ID, now=now, tz=UTC)
    assert again == first  # from the file's own memo: unchanged, not read again
    session.unlink()
    assert claude_ergo.spend_of(tmp_path, profile=GLOBAL_ID, now=now, tz=UTC).month_usd == 0.0


def test_every_request_in_an_ergo_slot_is_priced_at_the_profile_it_ran_on(
    fake_home: Path, bridge: Bridge
) -> None:
    """The tester's N4 on #146: the bridge runs every request on the slot's profile and echoes
    the id Claude Code asked for, so an in-session ``/model claude-opus-5-5`` (or any id) is
    Ergo's price, never Opus's. A request recorded on an Ergo profile keeps that one's, so a
    re-key to the other profile reprices nothing already spent."""
    account = _slot(model=US_ID)
    folder = account.config_dir / "projects" / "work"
    folder.mkdir(parents=True)
    lines = [
        _turn("msg_1", "2026-12-10T12:00:00Z", GLOBAL_ID, out=0),  # before a re-key: $1.00
        _turn("msg_2", "2026-12-10T12:01:00Z", "claude-opus-5-5", out=0),  # /model: $1.10
        _turn("msg_3", "2026-12-10T12:02:00Z", "mystery-model", out=0),  # any id: $1.10
        _turn("msg_4", "2026-12-10T12:03:00Z", US_ID, out=0),  # $1.10
    ]
    (folder / "session.jsonl").write_text("\n".join(lines) + "\n")
    read = claude_ergo.account_usage(account, now=datetime(2026, 12, 13, 12, 0, tzinfo=UTC))
    assert read is not None and read.spend is not None
    assert read.spend.month_usd == pytest.approx(1.0 + 3 * 1.1)  # never Opus's $5.00
    assert read.spend.unpriced == 0


def test_an_ergo_slot_reads_its_spend_as_room_and_says_pay_per_token(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    reading = claude_provided.usage(account, now=datetime(2026, 12, 13, tzinfo=UTC), fetch=None)  # type: ignore[arg-type]
    assert reading is not None and reading.available and reading.spend is not None
    assert claude_provided.plan_label(account) == "Amazon Ergo · pay per token"
    missing = _slot(key=None)
    none = claude_provided.usage(missing, now=datetime(2026, 12, 13, tzinfo=UTC), fetch=None)  # type: ignore[arg-type]
    assert none is not None and not none.available


def test_the_fleet_line_says_a_pay_per_token_slot_is_one_not_that_it_went_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Ergo slot has no allowance, so the share left is over the others: the line says so
    (``1 pay per token``), not ``2 read``, which read as the Ergo slot left unread."""
    monkeypatch.setattr(service, "counts_in_fleet", lambda account: True)

    def status(slot: int, name: str | None) -> ClaudeAccountStatus:
        listed = None
        if name is not None:
            listed = AccountProvider(name=name, region="us-west-2", base_url="", model=GLOBAL_ID)
        account = ClaudeAccount(slot=slot, config_dir=Path(f"/nowhere/{slot}"), managed=True)
        return ClaudeAccountStatus(account=account, label=str(slot), provider=listed)

    three = [status(1, None), status(2, None), status(9, provider.ERGO)]
    assert service.counted_words(three, 2) == "All 3 accounts, 1 pay per token"
    assert service.counted_words(three, 1) == "All 3 accounts, 1 pay per token, 1 read"
    assert service.counted_words(three[:2], 2) == "All 2 Claude Code accounts"
    kimi = [status(1, None), status(4, provider.KIMI)]
    assert service.counted_words(kimi, 1) == "All 2 accounts, 1 read"  # Kimi has an allowance


def test_a_cached_read_and_a_launch_pick_keep_an_ergo_slots_spend(
    fake_home: Path, bridge: Bridge
) -> None:
    """Review finding 1: the five-minute cache kept windows alone, so the second read of an Ergo
    slot had no dollars and a launch pick within the minute passed both slots over as unread.
    A pay-per-token reading is a local scan, never cached: every read has its spend."""
    first, second = _slot(), _slot()
    for account in (first, second):
        claude_kimi.set_auto(account, True)  # opted in: an automatic pick may take them
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    for _ in range(2):
        read = service.cached_usage([first], now=now, max_age=60)[first.slot]
        assert read.available and read.spend is not None, read
    shown = service.cached_usage_with_trends([first], now=now)
    assert all(reading.spend is not None for reading, _ in shown.values()), shown
    for _ in range(2):
        picked = service.choose(spread=True, max_age=60)
        assert picked.account is not None and picked.account.slot in (first.slot, second.slot)
        assert not any("no reading" in note for note in picked.notes), picked.notes


def test_a_reading_with_no_spend_serialises_as_it_always_did() -> None:
    from aisquare.models import ClaudeUsage

    assert "spend" not in ClaudeUsage(available=True).model_dump(mode="json")
    spent = ClaudeUsage(available=True, spend=UsageSpend(today_usd=0.004, month_usd=3.1, basis="b"))
    assert spent.model_dump(mode="json")["spend"]["month_usd"] == 3.1
    assert spent.spend is not None and spent.spend.today_said == "<$0.01 today"


# --------------------------------------------------------------------- the doctor


def test_the_doctor_has_an_ergo_row_with_its_key_and_route(fake_home: Path, bridge: Bridge) -> None:
    """The slot's row: its key file and its route. A running bridge is the bridge's own row's
    to say, with its port and pid (``bedrock_bridge.doctor``): said once (round 2, nit 6)."""
    account = _slot("us-east-1", US_ID)
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    row = rows[f"ergo-slot-{account.slot}"]
    assert row.status == "ok", row
    for said in ("key file", "us-east-1", "us profile", US_ID):
        assert said in row.detail, (said, row.detail)
    assert "bridge" not in row.detail and "53211" not in row.detail, row.detail
    assert ERGO_KEY not in row.detail

    (account.config_dir / provider.ERGO_KEY_FILE).unlink()
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    broken = rows[f"ergo-slot-{account.slot}"]
    assert broken.status != "ok" and "--ergo --slot" in (broken.fix or "")


@pytest.mark.parametrize("state", ["running", "stopped", "unresponsive", "never"])
def test_the_slots_row_says_the_bridge_only_where_its_own_row_is_silent(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Round 2, nit 6: the bridge's own row (EG1's ``ergo-bridge-slot-<n>``) says a running,
    stopped or unresponsive bridge, and fails the unresponsive one. It has no row for a slot
    that has had no bridge (``never``): only then does the slot's row say it, "not started
    yet", which is no problem."""
    found = Bridge(state=state)
    monkeypatch.setattr(provider_bridge, "bridge", lambda: found)
    account = _slot()
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    row = rows[f"ergo-slot-{account.slot}"]
    assert row.status == "ok", row
    if state == "never":
        assert f"bridge ✓ {claude_ergo.NOT_STARTED}" in row.detail
    else:
        assert "bridge" not in row.detail, row.detail


def test_on_the_merge_the_doctor_says_a_running_bridge_once(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, nit 6, with EG1 in the tree: the Doctor had the bridge's state in two rows,
    ``ergo-slot-<n>`` (bridge running on 127.0.0.1:<port>) and EG1's ``ergo-bridge-slot-<n>``
    (running on 127.0.0.1:<port> (pid ...)). The bridge's row keeps it; the slot's row keeps
    the key and the route. Runs once EG1 is in the tree."""
    bridge_doctor = pytest.importorskip("aisquare.services.bedrock_bridge.doctor")
    account = _slot()
    running = "running on 127.0.0.1:53211"

    def row(config_dir: Path, slot: int | None) -> Any:
        if config_dir != account.config_dir:
            return None
        detail = f"slot {slot} · Amazon Ergo bridge · global in us-west-2: {running} (pid 4242)"
        return bridge_doctor.Row(bridge_doctor.NAME.format(slot=slot), True, detail)

    monkeypatch.setattr(bridge_doctor, "row", row)
    rows = diagnostics._provider_slot_checks(live=False)
    saying = [found.name for found in rows if running in found.detail]
    assert saying == [f"ergo-bridge-slot-{account.slot}"], [(r.name, r.detail) for r in rows]
    assert f"ergo-slot-{account.slot}" in {found.name for found in rows}


def test_a_bridge_that_could_not_be_asked_fails_the_slots_row(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's U11 on #146: a bridge whose status cannot be read (its state file torn, the
    bridge module missing) leaves the slot's row not ok, saying so, never "ok" with no bridge
    state in it."""
    account = _slot()

    def unreadable(config_dir: Path) -> None:
        raise OSError("the bridge's state could not be read")

    monkeypatch.setattr(bridge, "status", unreadable)
    rows = {row.name: row for row in diagnostics._provider_slot_checks(live=False)}
    row = rows[f"ergo-slot-{account.slot}"]
    assert row.status != "ok" and f"bridge ✗ {claude_ergo.UNASKED}" in row.detail
    assert claude_ergo.UNASKED == "rlx's Bedrock bridge could not be asked"


def test_removing_a_live_ergo_slot_names_amazon_ergo_not_kimi(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review finding 5: a slot fleet agents still run on is refused in its own provider's
    name."""
    account = _slot()
    monkeypatch.setattr(service, "_live_on", lambda account: [SimpleNamespace(label="coder-1")])
    monkeypatch.setattr(service, "_stop_or_reap", lambda live: "stop coder-1")
    with pytest.raises(service.LiveOnSlot) as refused:
        service.remove(account)
    assert "runs on Amazon Ergo" in str(refused.value)
    assert "Kimi" not in str(refused.value)


def test_the_slots_key_helper_ttl_is_the_bridges_own() -> None:
    """Review nit 14: :data:`claude_provider.BRIDGE_TTL_MS` is the bridge's ``HELPER_TTL_MS``
    (EG1's lifecycle), which the provider side spells for it. Runs once EG1 is in the tree."""
    lifecycle = pytest.importorskip("aisquare.services.bedrock_bridge.lifecycle")
    assert lifecycle.HELPER_TTL_MS == provider.BRIDGE_TTL_MS


def test_removing_an_ergo_slot_forgets_its_bridge_and_its_key(
    fake_home: Path, bridge: Bridge
) -> None:
    account = _slot()
    key = account.config_dir / provider.ERGO_KEY_FILE
    service.remove(account)
    assert bridge.forgotten == [account.config_dir]
    assert not key.exists()


def test_an_ergo_only_machine_leaves_an_ergo_key_bedrock_refused_out_of_automatic_choice(
    fake_home: Path, bridge: Bridge
) -> None:
    """``auto_pickable`` skips its store read on a machine with no provider-backed slot, and
    asks ``is_provided``, Ergo's too: asked ``is_kimi`` (a mutant that survived the test of
    #993, NIT-2), a machine whose only provider-backed slot is Ergo's returned before the read,
    and a key Bedrock refused stayed in every automatic pick."""
    from aisquare.core.store import store_session
    from aisquare.models import ClaudeUsage, UsageCause

    claude = core.create_account(core.AGENT)
    ergo = _slot()
    claude_kimi.set_auto(ergo, True)  # opted in: only its refused key keeps it out
    assert not provider.is_kimi(ergo) and provider.is_provided(ergo)
    assert service.auto_pickable([claude, ergo]) == [claude, ergo]  # the control
    with store_session() as store:
        refused = ClaudeUsage(available=False, cause=UsageCause.key_refused)
        service._remember_refusals(store, [ergo], {ergo.slot: refused})
    assert service.auto_pickable([claude, ergo]) == [claude]
    assert service.auto_pickable([ergo]) == []


def test_an_ergo_slot_with_no_reading_now_keeps_its_place_as_a_kimi_one_does(
    fake_home: Path, bridge: Bridge
) -> None:
    """NIT-5 of the test of #993: the "unread, but room" rule of ``headroom_decision``
    (``_UNREAD_ROOM``) asks ``is_provided``, not ``is_kimi``. An Ergo slot's limits come from
    the errors its sessions hit, as a Kimi one's (its throttles are limit marks, passed over
    before the rule), so a reading that fails to come is no reason to pass it over. Ergo's own
    reader is a local scan that yields no such cause today, so nothing told the two apart:
    this reading is injected."""
    from aisquare.models import ClaudeUsage, UsageCause

    ergo = _slot()
    claude_kimi.set_auto(ergo, True)
    unread = ClaudeUsage(available=False, cause=UsageCause.unreachable, reason="no network")
    decision = service.headroom_decision(
        [ergo], switch_at=80, known={service.account_key(ergo): unread}, least_bad=False
    )
    assert decision.account is not None and decision.account.slot == ergo.slot, decision.notes
    assert any("no limit mark: counted as having room" in note for note in decision.notes)


@pytest.mark.parametrize("sessions", [1, 2])
def test_removing_an_ergo_slot_claude_code_sessions_run_on_is_refused_unless_forced(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch, sessions: int
) -> None:
    """No fleet agent runs on the slot, but Claude Code sessions do (started outside the
    fleet), by the bridge's own check: the removal would stop the bridge they send to and
    delete the key, so it is refused, in words without a command in the app; forced, it
    goes on and says so."""
    account = _slot()
    key = account.config_dir / provider.ERGO_KEY_FILE
    bridge.sessions = sessions
    monkeypatch.setattr(service, "_live_on", lambda account: [])
    with pytest.raises(service.SessionsOnSlot) as refused:
        service.remove(account)
    as_json = CliRunner().invoke(app, ["--json", "accounts", "remove", str(account.slot)])
    assert as_json.exit_code == 1 and '"sessions_on_slot"' in as_json.output, as_json.output
    said = str(refused.value)
    one = sessions == 1
    run = "1 Claude Code session still runs" if one else "2 Claude Code sessions still run"
    assert f"runs on Amazon Ergo and {run} on it" in said, said
    assert "stops its bridge and deletes its key" in said and said.endswith("--force"), said
    assert bridge.forgotten == [] and key.exists()  # nothing stopped, nothing deleted
    program.enter_app()
    try:
        with pytest.raises(service.LiveOnSlot) as in_app:
            service.remove(account)
    finally:
        program.leave_app()
    assert "--force" not in str(in_app.value)
    assert str(in_app.value).endswith(f"quit {'it' if sessions == 1 else 'them'} first")
    notes: list[str] = []
    service.remove(account, notes=notes, force=True)
    assert bridge.forgotten == [account.config_dir] and not key.exists()
    ran = "1 Claude Code session ran" if sessions == 1 else "2 Claude Code sessions ran"
    assert f"removed while {ran} on it: " in " · ".join(notes), notes


def test_a_bridge_kept_under_its_sessions_is_not_said_not_to_have_started(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = _slot()
    routed = account_provider.of_account(account)
    assert routed is not None
    words = lifecycle.kept_unanswering(1)

    def kept(slot: Any) -> None:
        raise lifecycle.BridgeKept(words)

    monkeypatch.setattr(bridge, "ensure_running", kept)
    with pytest.raises(provider_bridge.BridgeDown) as down:
        account_provider.keep_bridge(routed)
    assert str(down.value) == f"slot {account.slot}: {words}"


def test_removing_an_ergo_slot_no_session_runs_on_asks_the_bridges_check(
    fake_home: Path, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = _slot()
    asked: list[Path] = []

    def counted(config_dir: Path) -> int:
        asked.append(config_dir)
        return 0

    monkeypatch.setattr(bridge, "running_sessions", counted)
    service.remove(account)
    assert asked == [account.config_dir] and bridge.forgotten == [account.config_dir]
