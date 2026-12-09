"""A Kimi slot made by tonight's earliest Kimi code upgrades to this release with no step of the
owner's (task #108, [KIMI][RR]).

The owner's machines hold Kimi slots made as ``rc/kimi`` made them on 2026-12-03, the owner's
slot 8 among them. ``tests/fixtures/kimi_homes/<commit>.json`` is one generation's slot: every
file that commit's ``services.kimi_slots.add`` wrote, in a throwaway home with a fake key, its key
check answered by a stand-in.

- **13e4186ca** (A1's branch) and **b17dd9042** (A1's merge, #742) wrote the same slot: the
  marker's ``provider`` with no opt-in, and a ``settings.json`` with no permissions at all.
- **2fc860db3** (#767's merge) allowed the whole ``task``, ``note``, ``board`` and ``team``
  groups under both spellings. #809 retired them: ``aisquare team:*`` let an agent run any
  program.

Built again here, with no manual step each slot must:

- read as a Kimi slot, out of automatic selection until ``accounts enable``, which keeps the rest
  of its marker;
- keep its key working. The helper it carries is the one this release writes, the key file is
  owner-only, and Kimi takes the key the helper reads;
- at its next launch, lose the retired rules and gain exactly the narrow board rules, with the
  rest of its settings kept. A second launch writes nothing;
- keep its own login and model through ``accounts settings --sync``.

Claude Code itself on such a slot, with no dialog at a board command:
``tests/test_claude_native_kimi_upgrade.py``.

To make a fixture again:

1. ``git worktree add --detach <dir> <commit>``.
2. With ``PYTHONPATH=<dir>/src``, and ``HOME`` and ``AISQUARE_HOME`` in a throwaway directory,
   call that code's ``kimi_slots.add(<fake key>, new=True, fetch=<a stand-in answering 200>)``.
3. Write the slot's files with the placeholders the fixture's ``how`` names.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agents
from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_kimi, claude_provider
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import fleet
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_kimi_fleet import launched  # noqa: F401 - fixture, by name
from tests.test_kimi_slots import _plain_settings
from tests.test_one_priority_order_across_agents import machine  # noqa: F401 - `launched`'s

FIXTURES = Path(__file__).parent / "fixtures" / "kimi_homes"
GENERATIONS = ("13e4186ca", "b17dd9042", "2fc860db3")
"""The commits whose slots the fixtures hold, oldest first."""
WIDE = "2fc860db3"
"""#767's merge: the generation that allowed the whole groups."""
WHOLE_GROUPS = [
    f"Bash({command} {group}:*)"
    for command in ("rlx", "aisquare")
    for group in ("task", "note", "board", "team")
]
"""What #767 allowed: of them, #809 retired ``task:*`` and ``team:*``
(``claude_provider.retired_board_rules``); ``note:*`` and ``board:*`` are board rules still."""
FAKE_KEY = "sk-kimi-test-upgrade-0000-not-a-key"
KIMI_GLOBAL = "https://api.kimi.ai/coding/"
"""The base URL every fixture's slot was made with (``claude_provider.REGIONS["global"]``)."""


def shape(commit: str) -> dict[str, Any]:
    """The files of the slot rlx at ``commit`` made, by name: ``{"mode", "json" | "text"}``."""
    loaded = json.loads((FIXTURES / f"{commit}.json").read_text(encoding="utf-8"))
    files: dict[str, Any] = loaded["files"]
    return files


def _filled(value: Any, values: dict[str, Any]) -> Any:
    """``value`` with every placeholder of ``values`` filled in, ``"{slot}"`` as a number."""
    if isinstance(value, str):
        if value == "{slot}":
            return values["{slot}"]
        for name, said in values.items():
            if name != "{slot}":
                value = value.replace(name, str(said))
        return value
    if isinstance(value, list):
        return [_filled(item, values) for item in value]
    if isinstance(value, dict):
        return {name: _filled(item, values) for name, item in value.items()}
    return value


def old_slot(
    commit: str,
    key: str,
    *,
    account: ClaudeAccount | None = None,
    base_url: str = KIMI_GLOBAL,
    rlx: str | None = None,
) -> ClaudeAccount:
    """A Kimi-backed slot as rlx at ``commit`` left it: every file of its fixture written into
    ``account``'s directory (a new managed slot by default) over what is there.

    - ``key`` is the slot's key. The key file is written by ``claude_provider.write_key``,
      unchanged since that commit, so it is owner-only as the add made it on every OS.
    - ``base_url`` is the URL ``claude_provider.REGIONS`` gave the add then: a stand-in's,
      where one plays Kimi.
    - rlx's hooks run ``rlx``, by default this rlx's own command."""
    account = account or core.create_account()
    config = account.config_dir
    key_path = config / claude_provider.KEY_FILE
    values: dict[str, Any] = {
        "{slot}": account.slot,
        "{key_file}": shlex.quote(key_path.as_posix()),
        "{key}": key,
        "{rlx}": rlx if rlx is not None else agents._aisquare_command(),
        KIMI_GLOBAL: base_url,
    }
    for name, file in shape(commit).items():
        path = config / name
        if name == claude_provider.KEY_FILE:
            assert file["text"] == "{key}\n", "the add wrote the key and a line end"
            claude_provider.write_key(path, key)
            continue
        if "json" in file:
            text = json.dumps(_filled(file["json"], values), indent=2) + "\n"
        else:
            text = _filled(file["text"], values)
        path.write_text(text, encoding="utf-8")
        path.chmod(int(file["mode"], 8))
    return account


def settings_of(account: ClaudeAccount) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(
        (account.config_dir / "settings.json").read_text(encoding="utf-8")
    )
    return loaded


def _rest(settings: dict[str, Any]) -> dict[str, Any]:
    """``settings`` but its permissions: what no upgrade step may change."""
    return {name: value for name, value in settings.items() if name != "permissions"}


def test_the_fixtures_are_the_generations_the_owner_has() -> None:
    """The A1 slots have no permissions; #767's allow exactly the retired whole groups. Every
    fixture names its key file by the helper and holds no real key."""
    for commit in GENERATIONS:
        files = shape(commit)
        settings = files["settings.json"]["json"]
        assert settings["apiKeyHelper"] == "cat {key_file}"
        assert files[core.MARKER]["json"]["provider"]["base_url"] == KIMI_GLOBAL
        assert claude_kimi.AUTO_FIELD not in files[core.MARKER]["json"]
        if commit == WIDE:
            assert settings["permissions"] == {"allow": WHOLE_GROUPS}
            assert set(claude_provider.retired_board_rules()) < set(WHOLE_GROUPS)
        else:
            assert "permissions" not in settings
        assert "sk-kimi" not in json.dumps(files)


@pytest.mark.parametrize("commit", GENERATIONS)
def test_an_old_kimi_slot_reads_as_kimis_and_waits_for_its_owners_opt_in(
    fake_home: Path, commit: str
) -> None:
    account = old_slot(commit, FAKE_KEY)
    provider = claude_provider.provider_of(account)
    assert provider is not None
    assert (provider.name, provider.region, provider.base_url, provider.model) == (
        claude_provider.KIMI,
        "global",
        KIMI_GLOBAL,
        claude_provider.DEFAULT_MODEL,
    )
    assert provider.key_path == account.config_dir / claude_provider.KEY_FILE

    # Made before the opt-in: out of every automatic pick until the owner enables it.
    assert not core.auto_selectable(account)
    listed = CliRunner().invoke(app, ["--json", "accounts", "list"])
    assert listed.exit_code == 0, listed.output
    (row,) = [
        r for r in json.loads(listed.output)["accounts"] if r["account"]["slot"] == account.slot
    ]
    assert row["provider"]["name"] == claude_provider.KIMI
    assert row["provider"]["automatic"] is False
    assert FAKE_KEY not in listed.output

    marker = account.config_dir / core.MARKER
    before = json.loads(marker.read_text(encoding="utf-8"))
    enabled = CliRunner().invoke(app, ["accounts", "enable", str(account.slot)])
    assert enabled.exit_code == 0, enabled.output
    assert core.auto_selectable(account)
    after = json.loads(marker.read_text(encoding="utf-8"))
    assert after == {**before, claude_kimi.AUTO_FIELD: True}


@pytest.mark.parametrize("commit", GENERATIONS)
def test_an_old_kimi_slots_key_keeps_working(fake_home: Path, commit: str) -> None:
    account = old_slot(commit, FAKE_KEY)
    key_path = account.config_dir / claude_provider.KEY_FILE
    # The helper Claude Code runs for the key is the one this release writes: the same file.
    assert settings_of(account)["apiKeyHelper"] == claude_provider.key_helper(key_path)
    if os.name != "nt":  # Git Bash runs it on Windows; no fixture slot was made there
        helper = settings_of(account)["apiKeyHelper"]
        printed = subprocess.run(["sh", "-c", helper], capture_output=True, text=True, check=True)
        assert printed.stdout.strip() == FAKE_KEY

    asked: list[tuple[str, str | None]] = []

    def kimi(url: str, headers: Any, timeout: float) -> tuple[int, bytes, dict[str, str]]:
        asked.append((url, headers.get("x-api-key")))
        return 200, json.dumps({"data": [{"id": claude_provider.DEFAULT_MODEL}]}).encode(), {}

    # The doctor's --live row: the key file there and owner-only, the endpoint answering, the
    # key it reads accepted, the pinned model listed.
    row = claude_kimi.doctor_row(account, fetch=kimi)
    assert row is not None and row.ok, row
    assert asked and {key for _url, key in asked} == {FAKE_KEY}
    assert all(url.startswith(KIMI_GLOBAL) for url, _key in asked), asked


def _next_launch(
    work: ProjectInfo, account: ClaudeAccount, server: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> str:
    """``fleet spawn coder --account <slot>``, then its window's own ``rlx launch`` run as the
    fleet wrote it, in the window's environment: the launch Claude Code starts from. What it
    said."""
    fleet.spawn(work, "coder", worktree=False, account=str(account.slot))
    window = server.spawned[-1]
    command, window_env = window["command"], window["env"]
    assert isinstance(command, list) and isinstance(window_env, dict)
    for name, value in window_env.items():
        monkeypatch.setenv(name, value)
    result = CliRunner().invoke(app, command[command.index("launch") :])
    said = str(result.output) + str(getattr(result, "stderr", ""))
    assert result.exit_code == 0, said
    return said


@pytest.mark.parametrize("commit", GENERATIONS)
def test_an_old_kimi_slots_next_launch_narrows_its_rules_and_keeps_the_rest(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    commit: str,
) -> None:
    """The launch-time rewrite (``account_provider.allow_board``): the next launch onto the
    slot takes the retired whole groups out and allows exactly the board rules. Its env, key
    helper, hooks and marker stay as they were, and the launch after writes nothing."""
    account = old_slot(commit, FAKE_KEY)
    before = settings_of(account)
    marker = (account.config_dir / core.MARKER).read_bytes()

    said = _next_launch(project, account, tmux, monkeypatch)

    _binary, _argv, env = launched.call_args.args
    assert env[core.CONFIG_DIR_VAR] == str(account.config_dir)
    after = settings_of(account)
    assert set(after["permissions"]) == {"allow"}, after["permissions"]
    allow = after["permissions"]["allow"]
    assert sorted(allow) == sorted(claude_provider.board_rules()), allow
    assert _rest(after) == _rest(before)
    assert (account.config_dir / core.MARKER).read_bytes() == marker
    assert "now allows rlx's board commands" in said, said
    assert ("taken out" in said) is (commit == WIDE), said
    assert FAKE_KEY not in said

    written = (account.config_dir / "settings.json").read_bytes()
    again = _next_launch(project, account, tmux, monkeypatch)
    assert (account.config_dir / "settings.json").read_bytes() == written
    assert "board commands" not in again, again


@pytest.mark.parametrize("commit", GENERATIONS)
def test_settings_sync_keeps_an_old_kimi_slots_own_login_and_model(
    fake_home: Path, commit: str
) -> None:
    """``accounts settings --sync`` merges the plain claude's permissions into the slot's own
    settings.json (a Kimi slot never links to it). Its key helper, Kimi's env and its hooks
    stay its own; the board rules are made sure of and the retired groups taken out."""
    _plain_settings(
        fake_home,
        {
            "model": "opus",
            "env": {"ANTHROPIC_MODEL": "claude-opus-4-5"},
            "permissions": {"allow": ["Bash(git status:*)"]},
        },
    )
    account = old_slot(commit, FAKE_KEY)
    before = settings_of(account)

    result = CliRunner().invoke(app, ["accounts", "settings", "--sync"])
    assert result.exit_code == 0, result.output

    path = account.config_dir / "settings.json"
    assert not path.is_symlink()
    after = settings_of(account)
    assert _rest(after) == _rest(before)
    allow = after["permissions"]["allow"]
    assert set(claude_provider.board_rules()) <= set(allow)
    assert "Bash(git status:*)" in allow
    assert not set(claude_provider.retired_board_rules()) & set(allow)
    assert claude_provider.provider_of(account) is not None
