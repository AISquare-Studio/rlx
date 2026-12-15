"""Native Kimi Code ships behind ``experimental.kimi``, off by default."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.views.accounts import account_kinds
from aisquare.core import agents as agent_core
from aisquare.core import claude_accounts, experimental, kimi_accounts, paths, program
from aisquare.core.agent_adapters import (
    adapters,
    every_agent,
    get_adapter,
    recorded_adapter,
    registered,
    switch_environment,
)
from aisquare.core.config import load_config
from aisquare.models import ProjectInfo
from aisquare.services import agent_launch, diagnostics
from aisquare.services import fleet as fleet_service
from tests import fakebin
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)

ENV = "AISQUARE_EXPERIMENTAL_KIMI"
HINT = "rlx config set experimental.kimi true"


@pytest.fixture
def off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV, raising=False)


def test_native_kimi_is_off_by_default(off: None) -> None:
    assert load_config().experimental.kimi is False
    assert experimental.kimi_enabled() is False
    assert experimental.kimi_forced() is None
    assert "kimi" not in {adapter.id for adapter in adapters()}
    assert "kimi" not in claude_accounts.account_agents()
    with pytest.raises(ValueError, match=r"experimental\.kimi"):
        get_adapter("kimi")


def test_config_turns_native_kimi_on_and_off(off: None, runner: CliRunner) -> None:
    turned = runner.invoke(app, ["config", "set", "experimental.kimi", "true"])
    assert turned.exit_code == 0, turned.output
    assert experimental.kimi_enabled() is True
    assert get_adapter("kimi").id == "kimi"

    turned = runner.invoke(app, ["config", "set", "experimental.kimi", "false"])
    assert turned.exit_code == 0, turned.output
    assert experimental.kimi_enabled() is False


@pytest.mark.parametrize(
    ("configured", "variable", "on"),
    [(False, "1", True), (True, "0", False), (True, "typo", False), (True, "", True)],
)
def test_the_environment_wins_over_the_config(
    off: None,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    configured: bool,
    variable: str,
    on: bool,
) -> None:
    written = runner.invoke(app, ["config", "set", "experimental.kimi", str(configured)])
    assert written.exit_code == 0, written.output
    monkeypatch.setenv(ENV, variable)
    assert experimental.kimi_enabled() is on
    assert experimental.kimi_forced() is (on if variable else None)


def test_an_unreadable_config_does_not_opt_in(off: None, isolated_home: Path) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental\nkimi = true\n")
    assert experimental.kimi_enabled() is False


def test_explicit_agent_requests_refuse_off_with_the_hint(off: None, runner: CliRunner) -> None:
    with pytest.raises(ValueError) as refused:
        agent_launch.resolve(agent="kimi")
    assert HINT in str(refused.value)
    assert experimental.kimi_off() in str(refused.value)

    launched = runner.invoke(app, ["launch", "coder", "--agent", "kimi"])
    assert launched.exit_code != 0
    assert "experimental.kimi" in "".join(launched.output.split())

    added = runner.invoke(app, ["accounts", "add", "--agent", "kimi"])
    assert added.exit_code != 0
    assert "experimental.kimi" in "".join(added.output.split())


def test_explicit_agent_requests_work_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV, "1")
    assert agent_launch.resolve(agent="kimi").adapter.id == "kimi"


def test_claude_code_on_a_kimi_key_is_not_gated(off: None) -> None:
    kinds = account_kinds(None)
    assert "claude-code" in {kind.kind for kind in kinds}
    assert "kimi-key" in {kind.kind for kind in kinds}
    assert "kimi" not in {kind.kind for kind in kinds}


def test_doctor_says_whether_native_kimi_is_on(off: None, monkeypatch: pytest.MonkeyPatch) -> None:
    row = diagnostics._experimental_check()
    assert "kimi off" in row.detail
    assert HINT in row.detail

    monkeypatch.setenv(ENV, "1")
    row = diagnostics._experimental_check()
    assert "kimi on" in row.detail
    assert HINT not in row.detail


# --- what the registry's every ask costs ------------------------------------------------------


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Each time the switch loads the config, a ``1``."""
    seen: list[int] = []
    real = load_config  # what `experimental` imported, under its own name there

    def counted(*args: Any, **kwargs: Any) -> Any:
        seen.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(experimental, "load_config", counted)
    return seen


def test_the_config_is_read_once_while_it_stands_and_again_when_a_save_replaces_it(
    off: None, runner: CliRunner, reads: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The registry asks at every walk. Each ask found the home (eight stats) and read the
    config, or with no file built the defaults whole: now once, until the file moves."""
    at = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: at)  # no second passes here
    assert [experimental.kimi_enabled() for _ in range(200)] == [False] * 200
    assert len(reads) == 1, "no config file: asked once"

    assert runner.invoke(app, ["config", "set", "experimental.kimi", "true"]).exit_code == 0
    reads.clear()
    assert [len(adapters()) for _ in range(200)] == [len(registered())] * 200
    assert len(reads) == 1, "the save replaced the file: read again, once"

    assert runner.invoke(app, ["config", "set", "experimental.kimi", "false"]).exit_code == 0
    assert experimental.kimi_enabled() is False, "an off is read as soon as it is saved"


def test_an_edit_that_moves_no_stat_is_read_within_the_bound(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    config = isolated_home / "config.toml"
    config.write_text("[experimental]\nkimi = false\n", encoding="utf-8")
    before = config.stat()
    assert experimental.kimi_enabled() is False

    config.write_text("[experimental]\nkimi = true \n", encoding="utf-8")  # in place, same size
    os.utime(config, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = config.stat()
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns, before.st_size)
    assert experimental.kimi_enabled() is False, "no stat moved: what was read is kept"

    later = time.monotonic() + experimental.KIMI_READ_AGAIN_AFTER
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert experimental.kimi_enabled() is True, "and read again after the bound"


def test_an_ask_while_the_config_stands_finds_no_home_and_costs_one_stat(
    off: None, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding the home is eight stats, half a millisecond measured: kept with the answer."""
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental]\nkimi = true\n", encoding="utf-8")
    at = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: at)
    assert experimental.kimi_enabled() is True

    found: list[int] = []
    stats: list[Any] = []
    real_path, real_stat = paths.config_path, os.stat

    def find_the_home() -> Path:
        found.append(1)
        return real_path()

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        stats.append(path)
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(paths, "config_path", find_the_home)
    monkeypatch.setattr(os, "stat", stat)
    assert [experimental.kimi_enabled() for _ in range(50)] == [True] * 50
    assert found == [] and len(stats) == 50


def test_another_home_is_never_answered_with_this_ones(
    off: None, isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text("[experimental]\nkimi = true\n", encoding="utf-8")
    assert experimental.kimi_enabled() is True
    monkeypatch.setenv("AISQUARE_HOME", str(tmp_path / "another-home"))
    assert experimental.kimi_enabled() is False


# --- off is an install without it; only a removal looks past the switch ----------------------


def test_a_record_of_a_kimi_code_session_reads_as_an_agent_this_install_does_not_have(
    off: None,
) -> None:
    assert recorded_adapter("kimi") is None
    assert [adapter.id for adapter in registered()][-1] == "kimi", "the build still has it"
    with every_agent():
        assert get_adapter("kimi").id == "kimi"
        assert "kimi" in {adapter.id for adapter in adapters()}
    assert recorded_adapter("kimi") is None, "and off again once the removal is done"


def test_the_refusal_names_the_command_at_a_shell_and_the_configs_line_in_rlx(off: None) -> None:
    assert "rlx config set experimental.kimi true" in experimental.kimi_off()
    program.enter_app()
    try:
        said = experimental.kimi_off()
    finally:
        program.leave_app()
    assert "config set" not in said and ENV not in said  # R13: never a command in rlx
    assert said.endswith(experimental.KIMI_IN_CONFIG)


def test_a_hook_of_a_session_still_running_does_nothing_and_says_nothing(
    off: None, runner: CliRunner
) -> None:
    """Hooks connected while it was on fire at every event of a Kimi Code session. Off, each is
    a no-op that prints nothing: the "this native event was not recorded" line would be said
    into the agent at every tool call."""
    fired = runner.invoke(app, ["hook", "event", "--agent", "kimi", "--event", "Stop"], input="{}")
    assert fired.exit_code == 0
    assert fired.output == ""


@pytest.fixture
def connected_while_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Kimi Code home rlx connected while the switch was on, and the switch off since."""
    home = tmp_path / "kimi-code-home"
    home.mkdir()
    monkeypatch.setenv(kimi_accounts.HOME_VAR, str(home))
    monkeypatch.setenv(ENV, "1")
    assert agent_core.install_hooks("kimi", home)
    monkeypatch.delenv(ENV)
    assert "hook" in (home / "config.toml").read_text(encoding="utf-8")
    return home


def test_uninstall_takes_out_the_hooks_connected_while_it_was_on(
    connected_while_on: Path, runner: CliRunner
) -> None:
    """Left behind, each would call a program the uninstall removed."""
    planned = runner.invoke(app, ["--json", "uninstall", "--dry-run"])
    assert planned.exit_code == 0, planned.output
    sites = [site for site in json.loads(planned.output)["hooks"] if site["agent"] == "kimi"]
    assert [Path(site["config_dir"]) for site in sites] == [connected_while_on]
    assert recorded_adapter("kimi") is None, "the switch is off again after the command"


def test_disconnect_takes_out_the_hooks_connected_while_it_was_on(
    connected_while_on: Path, runner: CliRunner
) -> None:
    gone = runner.invoke(
        app, ["agents", "disconnect", "kimi", "--config-dir", str(connected_while_on)]
    )
    assert gone.exit_code == 0, gone.output
    assert "rlx" not in (connected_while_on / "config.toml").read_text(encoding="utf-8")
    refused = runner.invoke(
        app, ["agents", "connect", "kimi", "--config-dir", str(connected_while_on)]
    )
    assert refused.exit_code != 0, "connecting is an offer: refused while it is off"


@pytest.mark.parametrize("value", ["1", "0", "true"])
def test_a_kimi_code_window_is_started_with_the_switch_as_its_starter_has_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Set for one shell, the switch is not in the tmux server's environment, which a window's
    own ``launch`` reads: it refused the agent its spawn had just allowed. So a Kimi Code
    window carries the variable as it is, and no other agent's window gains one."""
    monkeypatch.setenv(ENV, value)
    with every_agent():
        by_id = {adapter.id: adapter for adapter in adapters()}
    assert switch_environment(by_id["kimi"]) == {ENV: value}
    assert switch_environment(by_id["claude-code"]) == {}
    assert switch_environment(by_id["codex"]) == {}
    monkeypatch.delenv(ENV)
    assert switch_environment(by_id["kimi"]) == {}, "unset here: the window reads the config"


def test_a_spawn_hands_the_switch_to_a_kimi_code_window_and_to_no_other(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(ENV, "1")  # for this shell alone: the config says nothing
    fleet_service.spawn(project, "coder", worktree=False)
    env = cast(dict[str, str], tmux.spawned[-1]["env"])
    assert ENV not in env, "Claude Code's window is as it was"

    fakebin.executable_fake(
        claude_on_path.parent, "kimi", posix="read line", windows="set /p line="
    )
    fleet_service.spawn(project, "coder", worktree=False, agent="kimi")
    assert cast(dict[str, str], tmux.spawned[-1]["env"])[ENV] == "1"
