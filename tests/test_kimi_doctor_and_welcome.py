"""Kimi Code's version floor in the doctor and on Welcome (KB3, #112).

rlx drives Kimi Code 2.9.0 or newer (``capabilities.least_version``): its screens, hooks and
modes were read and measured on that release. The doctor's ``kimi-version`` row reads the
installed release from its npm layout (no process started) and warns below the floor with
its install route; Welcome's step 2 says the same in asq's words (its page, no command:
R13). Installed and signed in are the rows every agent already has (the doctor's
``kimi`` row and Welcome's sign-in, read through the agent's accounts once KB2 gives Kimi
one). Claude Code and Codex name no floor: no row and no line for them.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.welcome import claude_text
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters import kimi as kimi_adapter
from aisquare.core.agent_adapters.types import older_than_least
from aisquare.core.config import RoleLaunchProfile, load_config, save_config
from aisquare.models import CheckStatus, DoctorCheck
from aisquare.services import diagnostics
from aisquare.services import settings as settings_service
from aisquare.services.first_run import ClaudeState

KIMI = get_adapter("kimi")


def _npm_install(root: Path, binary: str, version: str | None) -> str:
    """An npm install's layout: ``<package>/bin/<binary>`` beside its ``package.json``."""
    package = root / binary / "package"
    (package / "bin").mkdir(parents=True)
    if version is not None:
        (package / "package.json").write_text(json.dumps({"version": version}), "utf-8")
    found = package / "bin" / binary
    found.write_text("#!/bin/sh\n", "utf-8")
    return str(found)


def _installed(monkeypatch: pytest.MonkeyPatch, **found: str | None) -> None:
    """Which agents' binaries are on PATH, as the doctor asks (``agents.on_path``)."""
    monkeypatch.setattr(agent_core, "on_path", lambda name: found.get(name.replace("-", "_")))


def _version_rows() -> dict[str, DoctorCheck]:
    return {
        row.name: row for row in diagnostics._check_other_agents() if row.name.endswith("-version")
    }


@pytest.mark.parametrize("version", ["2.9.0", "2.10.1", "3.0.0"])
def test_a_kimi_at_or_past_its_floor_reads_ok_with_its_version(
    version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _npm_install(tmp_path, "kimi", version)
    _installed(monkeypatch, kimi=found)
    row = _version_rows()["kimi-version"]
    assert row.status is CheckStatus.ok
    assert row.detail == f"Kimi Code {version} at {found} (2.9.0 or newer)"


@pytest.mark.parametrize("version", ["2.8.9", "1.0.0", "2.8.0-beta.1"])
def test_a_kimi_older_than_its_floor_warns_with_its_install_route(
    version: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell's fix is the agent's own install command; asq's names its page (R13)."""
    claude_accounts.create_account("kimi")
    _installed(monkeypatch, kimi=_npm_install(tmp_path, "kimi", version))
    row = _version_rows()["kimi-version"]
    assert row.status is CheckStatus.warn
    assert row.detail.startswith(f"Kimi Code {version} is too old — rlx drives 2.9.0 or newer")
    assert row.fix == f"Upgrade it: {KIMI.install_hint}"
    assert row.ui_fix is not None and KIMI.install_page in row.ui_fix
    assert KIMI.install_hint not in row.ui_fix


@pytest.mark.parametrize("by", ["nothing", "an account", "the default", "a role", "a connection"])
def test_an_old_kimi_is_to_mend_only_where_this_home_uses_kimi_code(
    by: str, fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's own install, which nothing told rlx of, is theirs: said, and ok."""
    _installed(monkeypatch, kimi=_npm_install(tmp_path, "kimi", "2.8.0"))
    if by == "an account":
        claude_accounts.create_account("kimi")
    elif by == "the default":
        settings_service.set_value("agents.default", "kimi")
    elif by == "a role":
        config = load_config()
        config.team.profiles["tester"] = RoleLaunchProfile(agent="kimi")
        save_config(config)
    elif by == "a connection":
        (fake_home / ".kimi-code").mkdir()
        agent_core.set_connected("kimi", True, fake_home / ".kimi-code")
    row = _version_rows()["kimi-version"]
    assert row.detail.startswith("Kimi Code 2.8.0 is too old — rlx drives 2.9.0 or newer")
    if by == "nothing":
        assert row.status is CheckStatus.ok and row.detail.endswith("; nothing here runs on it")
    else:
        assert row.status is CheckStatus.warn, by


@pytest.mark.skipif(sys.platform == "win32", reason="install.sh is a POSIX shell script")
def test_an_old_kimi_rlx_was_never_told_of_does_not_end_the_installer_with_exit_2(
    isolated_home: Path, fake_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """install.sh's own end (its doctor step, its summary and its exit) over the doctor's own answer
    on such a machine, with what this machine itself is short of left out of both answers."""
    from tests.test_install_script_functions import base_path, sh, stub_dir

    def answer() -> dict[str, dict[str, str]]:
        said = CliRunner().invoke(app, ["--json", "doctor"])
        return {row["name"]: row for row in json.loads(said.stdout)}

    def ends(rows: dict[str, dict[str, str]], name: str) -> subprocess.CompletedProcess[str]:
        kept = [row for key, row in rows.items() if key not in short]
        said = tmp_path / f"{name}.json"
        said.write_text(json.dumps(kept), encoding="utf-8")
        stub = stub_dir(tmp_path, name, "aisquare", "rlx", body=f"cat '{said}'")
        return sh(
            "DRY_RUN=0; WANT_PROJECT=1; PROJECT_DIR=/p; UNEXPECTED=0; CHOSEN_EXTRAS=; "
            'run_doctor; summary; echo "UNEXPECTED=$UNEXPECTED"; handoff',
            path=f"{stub}:{base_path(tmp_path)}",
            no_terminal=True,
        )

    _installed(monkeypatch)
    short = {name for name, row in answer().items() if row["status"] != "ok"}
    assert "kimi-version" not in short
    own = fake_home / ".kimi-code"
    own.mkdir()
    (own / "config.toml").write_text('default_model = "theirs"\n', encoding="utf-8")
    _installed(monkeypatch, kimi=_npm_install(tmp_path, "kimi", "2.8.0"))

    rows = answer()
    assert {name for name, row in rows.items() if row["status"] != "ok"} <= short
    never_told = ends(rows, "never-told")
    assert never_told.returncode == 0, never_told.stdout + never_told.stderr
    assert "UNEXPECTED=0" in never_told.stdout and "kimi" not in never_told.stdout

    claude_accounts.create_account("kimi")
    used = ends(answer(), "used")
    assert used.returncode == 2 and "kimi-version" in used.stdout, used.stdout + used.stderr


def test_a_kimi_whose_version_cannot_be_read_is_not_called_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = _npm_install(tmp_path, "kimi", None)
    _installed(monkeypatch, kimi=found)
    row = _version_rows()["kimi-version"]
    assert row.status is CheckStatus.ok
    assert "version not readable" in row.detail and "2.9.0" in row.detail and found in row.detail


def test_no_version_row_without_kimi_installed_nor_for_an_agent_that_names_no_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex installed at a release older than any floor gets no ``codex-version`` row: it
    names none (Anthropic's and Codex's doctor unchanged). Kimi not on PATH: its ``kimi`` row
    says not detected, and no version row stands beside it."""
    _installed(monkeypatch, codex=_npm_install(tmp_path, "codex", "0.0.1"))
    assert _version_rows() == {}
    assert get_adapter("codex").capabilities.least_version is None
    assert get_adapter("claude-code").capabilities.least_version is None


def test_the_floor_compares_release_numbers_not_text() -> None:
    caps = KIMI.capabilities
    assert caps.least_version == kimi_adapter.LEAST_VERSION == "2.9.0"
    assert older_than_least(caps, "2.8.10") and older_than_least(caps, "v2.8.0")
    assert not older_than_least(caps, "2.10.0"), "2.10 is newer than 2.9, though it sorts first"
    assert not older_than_least(caps, None) and not older_than_least(caps, "unknown")
    # N3 on #855: semver orders a pre-release below its release; build metadata is none.
    assert older_than_least(caps, "2.9.0-beta.1") and older_than_least(caps, "2.9.0-rc.2")
    assert not older_than_least(caps, "2.9.0") and not older_than_least(caps, "2.9")
    assert not older_than_least(caps, "2.9.0+build.7") and not older_than_least(caps, "2.9.1-beta")


# --------------------------------------------------------------------------------- Welcome

KIMI_READY = ClaudeState(
    wanted="kimi",
    source="default",
    agent="kimi",
    home=Path("/home/dev/.kimi-code"),
    binary="/opt/bin/kimi",
    version="2.9.0",
    installed=("kimi",),
    inferred=True,
)


def _step_two(state: ClaudeState) -> str:
    return claude_text(state, platform=sys.platform).plain


def test_welcome_says_an_old_kimi_is_older_than_its_floor_and_names_its_page() -> None:
    text = _step_two(dataclasses.replace(KIMI_READY, version="2.8.0"))
    assert "✓ Kimi Code 2.8.0 · /opt/bin/kimi" in text
    assert "2.8.0 is older than 2.9.0, the oldest rlx drives" in text
    assert KIMI.install_page in text and KIMI.install_hint not in text  # a page (R13)


@pytest.mark.parametrize("version", ["2.9.0", "2.10.0", None])
def test_welcome_says_nothing_of_the_floor_for_a_current_or_unread_kimi(
    version: str | None,
) -> None:
    text = _step_two(dataclasses.replace(KIMI_READY, version=version))
    assert "oldest rlx drives" not in text


def test_welcome_says_nothing_of_a_floor_for_codex() -> None:
    codex = dataclasses.replace(
        KIMI_READY, wanted="codex", agent="codex", binary="/opt/bin/codex", version="0.0.1"
    )
    text = _step_two(codex)
    assert "✓ Codex 0.0.1" in text and "oldest rlx drives" not in text
