"""What shared code takes from an adapter that no agent before it needed, with a made-up agent.

Each of these was one agent's alone, or assumed what every agent so far had: the experimental
switch was Kimi Code's by name, a first message was an agent's positional argument or typed, and a
login's files were all in the folder its home variable names.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import launch as launch_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import experimental
from aisquare.core.agent_adapters import (
    adapters,
    get_adapter,
    offered,
    register,
    registered,
    requested_adapter,
    switch_environment,
    unregister,
)
from aisquare.core.agent_adapters.types import AgentAdapter, AgentStart
from aisquare.core.config import ExperimentalSettings
from aisquare.core.experimental import AgentSwitch
from aisquare.services import delivery, diagnostics
from tests.fake_agent import FakeAccounts, FakeAgentAdapter

SWITCH = AgentSwitch("AISQUARE_EXPERIMENTAL_FOURTH", "the fourth agent")


# --- its experimental switch ---------------------------------------------------------------------


class Switched(FakeAgentAdapter):
    capabilities = replace(FakeAgentAdapter.capabilities, experimental=SWITCH)


@pytest.fixture
def switched(monkeypatch: pytest.MonkeyPatch) -> Iterator[Switched]:
    monkeypatch.delenv(SWITCH.env, raising=False)
    adapter = Switched()
    register(adapter)
    try:
        yield adapter
    finally:
        unregister(adapter.id)
        experimental._KEPT.clear()


def _configured(monkeypatch: pytest.MonkeyPatch, **keys: bool) -> None:
    """``[experimental]`` as a config with a field for each of ``keys`` would read it."""
    settings = SimpleNamespace(experimental=SimpleNamespace(**keys))
    monkeypatch.setattr(experimental, "load_config", lambda **_: settings)
    experimental._KEPT.clear()


def test_an_agent_behind_its_own_switch_is_offered_only_while_it_is_on(
    switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert switched.id not in {adapter.id for adapter in adapters()}
    assert not offered(switched.id)
    assert switched in registered() and get_adapter(switched.id) is switched, "what runs is its own"
    with pytest.raises(experimental.ExperimentalAgentOff) as refused:
        requested_adapter(switched.id)
    assert str(refused.value) == (
        "the fourth agent is experimental and off; turn it on with "
        "rlx config set experimental.fourth true, or AISQUARE_EXPERIMENTAL_FOURTH=1"
    )

    _configured(monkeypatch, fourth=True, opencode=False)
    assert switched.id in {adapter.id for adapter in adapters()}
    assert requested_adapter(switched.id) is switched
    monkeypatch.setenv(SWITCH.env, "0")
    assert not offered(switched.id), "the variable wins over the config"


def test_one_agents_switch_never_answers_for_anothers(
    switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(experimental.OPENCODE.env, raising=False)
    _configured(monkeypatch, fourth=True, opencode=False)
    both = (SWITCH, experimental.OPENCODE)
    asked = [tuple(experimental.agent_enabled(each) for each in both) for _ in range(3)]
    assert asked == [(True, False)] * 3, "each answer is kept under its own key"


def test_its_window_is_started_with_the_switch_as_this_process_has_it(
    switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert switch_environment(switched) == {}
    monkeypatch.setenv(SWITCH.env, "1")
    assert switch_environment(switched) == {SWITCH.env: "1"}
    assert switch_environment(get_adapter("codex")) == {}, "an agent with no switch has none"


def test_the_doctor_names_it_while_it_is_on(
    switched: Switched, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "fourth" not in diagnostics._experimental_check().detail
    monkeypatch.setenv(SWITCH.env, "1")
    assert f", fourth on ({SWITCH.env})" in diagnostics._experimental_check().detail


@pytest.mark.parametrize("adapter", registered(), ids=lambda adapter: adapter.id)
def test_every_switch_is_a_setting_that_ships_off(adapter: AgentAdapter) -> None:
    switch = adapter.capabilities.experimental
    if switch is not None:
        assert ExperimentalSettings.model_fields[switch.key].default is False


# --- its first message behind an option of its own -----------------------------------------------


class Flagged(FakeAgentAdapter):
    """Its positional argument is a folder, so its first message goes behind ``--ask``."""

    capabilities = replace(FakeAgentAdapter.capabilities, prompt_flag="--ask")

    def __init__(self) -> None:
        super().__init__()
        self.last_word: list[str] = []

    def launch_line(self, argv: list[str], env: dict[str, str], *, home: Path) -> AgentStart:
        self.last_word = argv
        return AgentStart(argv)


@pytest.fixture
def flagged() -> Iterator[Flagged]:
    adapter = Flagged()
    register(adapter)
    try:
        yield adapter
    finally:
        unregister(adapter.id)


def test_a_first_message_is_on_the_command_line_by_either_spelling() -> None:
    plain = FakeAgentAdapter.capabilities
    assert not plain.prompt_on_line, "typed"
    assert replace(plain, positional_prompt=True).prompt_on_line
    assert Flagged.capabilities.prompt_on_line
    assert delivery.first_prompt_way(on_line=True, setting="argv") == "argv"
    assert delivery.first_prompt_way(on_line=True, setting="type") == "typed", "the setting wins"


def test_a_first_message_behind_an_option_is_one_word_before_a_literal_double_dash() -> None:
    said = "-starts with a dash\nand has a second line"
    assert delivery.with_first_prompt(["bin", "--x"], said) == ["bin", "--x", "--", said]
    assert delivery.with_first_prompt(["bin", "--x"], said, flag="--ask") == [
        "bin",
        "--x",
        f"--ask={said}",
    ]
    assert delivery.with_first_prompt(["bin", "--", "folder"], said, flag="--ask") == [
        "bin",
        f"--ask={said}",
        "--",
        "folder",
    ]


def test_the_launcher_gives_the_agent_its_first_message_behind_that_option(
    flagged: Flagged, runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: dict[str, Any] = {}
    monkeypatch.setattr(launch_cli, "_exec", lambda _binary, argv, _env: started.update(argv=argv))
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/local/bin/{cmd}")
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    path = delivery.write_prompt_file("agt_launch", "-- read the board first")

    result = runner.invoke(
        app, ["launch", "coder", "--agent", flagged.id, delivery.FIRST_PROMPT_FLAG, str(path)]
    )

    assert result.exit_code == 0, result.output
    assert "--ask=-- read the board first" in started["argv"] and "--" not in started["argv"]
    assert flagged.last_word == started["argv"], "the agent may take it off its line again"
    assert not path.exists()


# --- an account whose files its home variable does not all move ----------------------------------


class SpreadAccounts(FakeAccounts):
    home_paths: Mapping[str, str] = {"FAKE_AGENT_DB": "agent.db", "FAKE_AGENT_STATE": "state"}
    plain_vars: Mapping[str, str] = {
        name: f"AISQUARE_PLAIN_{name}"
        for name in ("FAKE_AGENT_HOME", "FAKE_AGENT_DB", "FAKE_AGENT_STATE")
    }


class Spread(FakeAgentAdapter):
    accounts = SpreadAccounts()


@pytest.fixture
def spread() -> Iterator[Spread]:
    adapter = Spread()
    register(adapter)
    try:
        yield adapter
    finally:
        unregister(adapter.id)


def test_a_slots_launch_names_every_file_of_the_login_in_its_own_home(spread: Spread) -> None:
    account = accounts_core.create_account(spread.id)
    shell = {"FAKE_AGENT_DB": "/mine/agent.db", "PATH": "/bin"}

    env = accounts_core.apply_launch_env(dict(shell), account, shell=shell)

    assert env["FAKE_AGENT_HOME"] == str(account.config_dir)
    assert env["FAKE_AGENT_DB"] == str(account.config_dir / "agent.db")
    assert env["FAKE_AGENT_STATE"] == str(account.config_dir / "state")
    assert env["AISQUARE_PLAIN_FAKE_AGENT_DB"] == "/mine/agent.db", "the shell's own, kept"
    assert "AISQUARE_PLAIN_FAKE_AGENT_STATE" not in env, "one the shell did not have"


def test_the_plain_slot_gets_the_shells_own_files_back_from_a_slots_launch(spread: Spread) -> None:
    """Left behind, the plain agent would read its settings from its own home and its login
    from the slot's."""
    account = accounts_core.create_account(spread.id)
    shell = {"FAKE_AGENT_DB": "/mine/agent.db", "PATH": "/bin"}
    inside = accounts_core.apply_launch_env(dict(shell), account, shell=shell)
    plain = accounts_core.default_account(agent=spread.id)

    assert accounts_core.apply_launch_env(dict(inside), plain, shell=inside) == shell


@pytest.mark.parametrize("adapter", registered(), ids=lambda adapter: adapter.id)
def test_every_variable_an_account_is_has_a_place_for_the_shells_own(adapter: AgentAdapter) -> None:
    if adapter.accounts is not None:
        assert set(adapter.accounts.plain_vars) == set(accounts_core.account_vars(adapter.accounts))
