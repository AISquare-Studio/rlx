"""opencode in the doctor, on Welcome and in ``agents list``: what is installed, that there is
nothing to connect, that it needs an account of rlx's, and a machine that keeps rlx's plugin out."""

from __future__ import annotations

import dataclasses
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.accounts import install_words
from aisquare.cli.ui.views.welcome import WelcomeView, claude_text
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts as core
from aisquare.core import experimental, paths
from aisquare.core.agent_adapters import (
    get_adapter,
    opencode_copy,
    opencode_launch,
    opencode_managed,
)
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import agents as agents_service
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import diagnostics, first_run
from tests.opencode_account import key, sign_in
from tests.test_ui_welcome import Host, Machine, card, hosted, visible

AGENT = "opencode"
PLUGIN = str(opencode_copy.PLUGIN)
DENY = {"action": "plugin.use", "resource": "*", "effect": "deny"}
ALLOW = {"action": "plugin.use", "resource": PLUGIN, "effect": "allow"}
REAL_VERSION = agent_core.hook_binary_version
REAL_REFRESH = accounts_service._token_refresh_command

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")


@pytest.fixture(autouse=True)
def managed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """opencode switched on, and an administrator's folder that is this test's own."""
    monkeypatch.setenv(experimental.OPENCODE.env, "1")
    folder = tmp_path / "managed"
    folder.mkdir()
    monkeypatch.setattr(opencode_managed, "SYSTEM", dict.fromkeys(("darwin", "linux"), folder))
    monkeypatch.setattr(opencode_managed, "PREFERENCES", tmp_path / "preferences")
    return folder


@pytest.fixture
def binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An opencode on PATH that says its version and, as the real one, makes its folders."""
    found = tmp_path / "bin" / AGENT
    found.parent.mkdir()
    found.write_text(
        "#!/bin/sh\n"
        'for at in "${XDG_CONFIG_HOME:-$HOME/.config}" "${XDG_DATA_HOME:-$HOME/.local/share}" '
        '"${XDG_STATE_HOME:-$HOME/.local/state}" "${XDG_CACHE_HOME:-$HOME/.cache}"; do\n'
        '  /bin/mkdir -p "$at/opencode"\ndone\necho "opencode v2.7.0"\n',
        encoding="utf-8",
    )
    found.chmod(0o755)
    monkeypatch.setenv("PATH", f"{found.parent}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(agent_core, "hook_binary_version", REAL_VERSION)
    return found


def rows() -> dict[str, DoctorCheck]:
    checks = [*diagnostics._check_other_agents(), *diagnostics._planned_agent_checks()]
    mine = [check for check in checks if check.name.startswith(AGENT)]
    assert len({check.name for check in mine}) == len(mine), "one row for each thing"
    return {check.name: check for check in mine}


def folders_of_the_persons() -> list[str]:
    home = Path.home()
    return [str(path) for path in home.glob(".*/**/opencode") if ".rlx" not in path.parts]


def test_the_doctor_reads_the_version_and_leaves_no_folder(binary: Path) -> None:
    found = rows()
    assert found["opencode-version"].status is CheckStatus.ok
    assert found["opencode-version"].detail == f"opencode 2.7.0 at {binary} (2.7.0 or newer)"
    assert folders_of_the_persons() == []


def test_the_doctor_says_an_old_opencode_is_too_old(binary: Path) -> None:
    binary.write_text("#!/bin/sh\necho 1.19.6\n", encoding="utf-8")
    row = rows()["opencode-version"]
    assert row.status is CheckStatus.warn and "1.19.6 is too old" in row.detail
    assert "2.7.0 or newer" in row.detail


def test_the_doctor_says_there_is_nothing_to_connect(binary: Path) -> None:
    row = rows()[AGENT]
    assert row.status is CheckStatus.ok and "nothing to connect" in row.detail
    assert "no rlx account yet" in row.detail and "can't connect" not in row.detail
    core.create_account(AGENT)
    assert "no rlx account yet" not in rows()[AGENT].detail


def test_without_opencode_the_doctor_has_one_quiet_row(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_core, "on_path", lambda name: None)
    assert [(name, row.status) for name, row in rows().items()] == [(AGENT, CheckStatus.ok)]
    assert rows()[AGENT].detail == "opencode not detected on this machine"


def test_the_accounts_row_speaks_of_rlx_accounts_alone() -> None:
    sign_in(core.create_account(AGENT).config_dir, "anthropic", key())
    (row,) = [c for c in diagnostics._agent_accounts_checks(AGENT) if c.name == "opencode-accounts"]
    assert row.detail.startswith("1 added: 2 "), row.detail


@pytest.mark.parametrize(
    ("holds", "blocked"),
    [
        ({"opencode.json": [DENY]}, True),
        ({"opencode.json": [ALLOW, DENY]}, True),  # the last line that fits
        ({"opencode.json": [DENY, ALLOW]}, False),
        ({"opencode.json": [DENY], "opencode.jsonc": [ALLOW]}, False),  # the .jsonc goes first
        ({"opencode.json": [ALLOW], "opencode.jsonc": [DENY]}, True),
        ({"opencode.json": [{**DENY, "resource": "/elsewhere/*"}]}, False),
        ({"opencode.json": [{**DENY, "resource": f"{Path(PLUGIN).parent}/*"}]}, True),
        ({"opencode.json": [{**DENY, "action": "integration.use"}]}, False),
        ({"opencode.json": [{**DENY, "action": "integration.use", "resource": "plugin:*"}]}, True),
        ({"opencode.json": [{**DENY, "action": "mcp.use"}]}, False),
        ({}, False),
    ],
)
def test_an_administrators_policy_is_read_as_opencode_reads_it(
    managed: Path, holds: dict[str, list[dict[str, str]]], blocked: bool
) -> None:
    for name, policies in holds.items():
        (managed / name).write_text(json.dumps({"policies": policies}), encoding="utf-8")
    found = opencode_managed.keeps_out(PLUGIN)
    assert (found is not None) is blocked
    if found is not None:
        assert found.path is not None and found.path.parent == managed


def test_the_guide_names_the_folder_an_administrator_allows(managed: Path) -> None:
    guide = (Path(__file__).parents[1] / "docs" / "opencode.md").read_text(encoding="utf-8")
    (named,) = re.findall(r"`…/\.rlx/([^`]*rlx-plugin[^`]*)`", guide)
    rules = [DENY, {**ALLOW, "resource": f"{paths.aisquare_home()}/{named}"}]
    (managed / "opencode.json").write_text(json.dumps({"policies": rules}), encoding="utf-8")
    for _ in range(2):
        home = core.create_account(AGENT).config_dir
        assert opencode_managed.keeps_out(str(opencode_copy.place(home))) is None
    assert opencode_managed.keeps_out(PLUGIN) is not None, "that folder alone"


def test_comments_and_a_file_that_cannot_be_read(managed: Path) -> None:
    file = managed / "opencode.jsonc"
    file.write_text(
        '{ // "ours"\n "$schema": "https://x.test/a", /* , */ "policies": ['
        + json.dumps(DENY)
        + ", // last\n ],\n}",
        encoding="utf-8",
    )
    assert opencode_managed.keeps_out(PLUGIN) is not None
    for broken in ("{", "[]", '{"policies": 3}', '{"policies": [3, {"action": "plugin.use"}]}'):
        file.write_text(broken, encoding="utf-8")
        assert opencode_managed.keeps_out(PLUGIN) is None


def test_managed_preferences_on_a_mac_have_the_last_word(managed: Path) -> None:
    (managed / "opencode.json").write_text(json.dumps({"policies": [ALLOW]}), encoding="utf-8")
    plist = opencode_managed.PREFERENCES / opencode_managed.PLIST
    plist.parent.mkdir()
    plist.write_bytes(plistlib.dumps({"PayloadVersion": 1, "policies": [DENY]}))
    found = opencode_managed.keeps_out(PLUGIN, "darwin")
    assert found is not None and found.path == plist
    assert opencode_managed.keeps_out(PLUGIN, "linux") is None
    plist.write_bytes(b"<plist><dict>")
    assert opencode_managed.keeps_out(PLUGIN, "darwin") is None


def test_a_machine_that_keeps_the_plugin_out_is_said_and_starts_nothing(
    binary: Path, managed: Path, tmp_path: Path
) -> None:
    (managed / "opencode.json").write_text(json.dumps({"policies": [DENY]}), encoding="utf-8")
    row = rows()[AGENT]
    assert row.status is CheckStatus.warn and str(managed) in row.detail
    assert agent_core.connected(AGENT) is False
    env = {"AISQUARE_ROLE": "coder"}
    with pytest.raises(ValueError, match="keeps rlx's plugin out"):
        opencode_launch.finish([AGENT], env, home=tmp_path / "account")
    assert not (tmp_path / "account").exists()


def test_agents_list_and_connect_know_it_needs_no_connecting(binary: Path) -> None:
    (info,) = agents_service.status(AGENT)
    assert (info.detected, info.connected, info.readiness) == (True, True, "configured")
    with pytest.raises(agents_service.UnsupportedAgentError, match="needs no connecting"):
        agents_service.connect(AGENT)


def probe() -> first_run.ClaudeState:
    return first_run._probe_agent(
        get_adapter(AGENT), sign_in=True, which=lambda name: str(name), cwd=None
    )


def test_welcome_asks_for_an_account_first(binary: Path) -> None:
    state = dataclasses.replace(probe(), binary=str(binary), installed=(AGENT,))
    assert (state.needs_account, state.signed_in, state.ready) == (True, False, False)
    text = claude_text(state, platform=sys.platform).plain
    assert "no account yet" in text and "nothing to connect" in text
    assert "rlx's hooks" not in text and "accounts add" not in text
    assert folders_of_the_persons() == []


def test_welcome_is_done_with_a_signed_in_account(binary: Path) -> None:
    slot = core.create_account(AGENT)
    sign_in(slot.config_dir, "anthropic", key())
    accounts_service.set_disabled(str(slot.slot), False)
    state = probe()
    assert (state.needs_account, state.signed_in, state.ready) == (False, True, True)
    assert state.account_slot == slot.slot and state.problem is None


def test_on_windows_outside_wsl2_each_place_says_where_it_runs(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: True)
    why = agent_core.only_in_wsl(AGENT)
    assert why is not None and agent_core.only_in_wsl("codex") is None
    assert install_words(AGENT, accounts_service.install(AGENT)) == (False, why)
    row = diagnostics._joins_at_launch_check(get_adapter(AGENT))
    assert row.status is CheckStatus.ok and row.detail == f"opencode detected; {why}"
    assert diagnostics._least_version_check(get_adapter(AGENT)) is None, "nor to upgrade it"
    text = claude_text(probe(), platform=sys.platform).plain
    assert why in text and "nothing to connect" not in text and "no account yet" not in text


def test_on_windows_a_launch_says_so_before_it_misses_an_account(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: True)
    done = CliRunner().invoke(app, ["launch", "coder", "--agent", AGENT])
    assert done.exit_code != 0 and "runs inside WSL2" in done.output.replace("\n", " ")
    assert "no opencode account" not in done.output and not core.managed_accounts(AGENT)


def test_one_that_rlx_does_not_start_is_not_renewed(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert REAL_REFRESH(AGENT) == [str(binary), *core.kind(AGENT).refresh_args()]
    monkeypatch.setattr(agent_core, "too_old", lambda *_: "1.17.20 is too old")
    assert REAL_REFRESH(AGENT) is None


def test_on_windows_welcome_offers_no_sign_in_and_waits_for_wsl2(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def go(pilot: Pilot[None], page: WelcomeView, host: Host) -> tuple[bool, str]:
        return visible(page, "claude-sign-in"), card(page, "fleet-status")

    state = dataclasses.replace(probe(), binary=str(binary), installed=(AGENT,))
    offered, waits = hosted(Machine(claude=[state]), go)
    assert offered and "sign in to opencode (step 2)" in waits
    monkeypatch.setattr(agent_core, "_outside_wsl", lambda: True)
    offered, waits = hosted(Machine(claude=[state]), go)
    assert not offered and "sign in" not in waits
    assert "Your manager starts once you pick a repo (step 1) and start rlx inside WSL2" in waits


def test_a_version_is_asked_with_passing_folders(
    binary: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, str]] = []
    real = subprocess.run

    def run(argv: list[str], **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert agent_core.agent_version(AGENT, str(binary)) == "2.7.0"
    (env,) = seen
    made = {env[name] for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")}
    assert len(made) == 1 and not Path(made.pop()).exists()


def test_no_hook_is_ever_written_in_an_accounts_settings() -> None:
    """opencode has none: every way to install them leaves its settings file as it is."""
    slot = core.create_account(AGENT)
    held = slot.config_dir / "opencode.json"
    held.write_text('{"theme": "mine"} // and a comment, which opencode reads', encoding="utf-8")
    assert agent_core.install_hooks(AGENT, slot.config_dir) is False
    assert held.read_text(encoding="utf-8").startswith('{"theme": "mine"} //')
    assert agent_core.integration_readiness(AGENT, slot.config_dir)[0] != "unreadable"
