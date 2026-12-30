"""The one model for every agent (UM1, ``[agents.one_model]``) is the person's choice, as power
saver is: no agent sets it, takes it out or resets it, however it asks. The captain does when the
person told it to."""

from __future__ import annotations

import json
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import experimental, paths
from aisquare.core.config import Key, OneModelSettings, held_keys, load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.role_names import OWN
from aisquare.services import fleet as fleet_service
from aisquare.services import settings as settings_service

CLAUDE = "claude-code"
CHOICE = OneModelSettings(on=True, model="opus", effort="high")


def _rlx(*argv: str) -> Result:
    return CliRunner().invoke(app, list(argv))


@pytest.fixture
def chosen() -> None:
    settings_service.set_one_model(CLAUDE, on=True, model="opus", effort="high")


@pytest.fixture
def in_an_agent(chosen: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")


def _held() -> OneModelSettings:
    return load_config().agents.one_model[CLAUDE]


@pytest.mark.parametrize(
    "argv",
    [
        ("set", f"agents.one_model.{CLAUDE}.on", "false"),
        ("set", f"agents.one_model.{CLAUDE}.model", "haiku"),
        ("set", f"agents.one_model.{CLAUDE}.effort", "low"),
        ("set", "agents.one_model.codex.on", "true"),
        ("set", "agents.one_model", "{}"),
        ("unset", f"agents.one_model.{CLAUDE}.model"),
        ("unset", f"agents.one_model.{CLAUDE}"),
        ("unset", "agents.one_model"),
    ],
)
def test_no_agent_sets_it_or_takes_it_out(in_an_agent: None, argv: tuple[str, ...]) -> None:
    before = paths.config_path().read_bytes()
    result = _rlx("--json", "config", *argv)
    assert result.exit_code == 1, result.output
    said = json.loads(result.output)
    assert said["error"] == "owner_only"
    assert "the one model for every agent is the owner's switch" in said["detail"]
    assert "Accounts page" in said["detail"]
    assert paths.config_path().read_bytes() == before


def test_nor_does_the_accounts_page_of_an_rlx_opened_in_an_agents_shell(in_an_agent: None) -> None:
    before = paths.config_path().read_bytes()
    with pytest.raises(settings_service.NotTheOwners, match="nothing was changed"):
        settings_service.set_one_model(CLAUDE, on=False, model="opus", effort="high")
    with pytest.raises(settings_service.NotTheOwners, match="nothing was changed"):
        settings_service.try_one_model_again(CLAUDE, 1)
    assert paths.config_path().read_bytes() == before


@pytest.mark.parametrize("argv", [("config", "reset", "--yes"), ("init", "--reinit", "--yes")])
def test_an_agents_reset_keeps_it_and_says_so(
    in_an_agent: None, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    """Every other setting goes back; the person's own reset takes this one too."""
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    result = _rlx(*argv)
    assert result.exit_code == 0, result.output
    assert settings_service.ONE_MODEL_KEPT in result.output
    assert settings_service.POWER_SAVER_KEPT not in result.output, "no key of it was held"
    assert _held() == CHOICE and load_config().ui.confirm_stop is True
    assert ("agents", "one_model", CLAUDE, "on") in held_keys()

    monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
    own = _rlx(*argv)
    assert own.exit_code == 0 and settings_service.ONE_MODEL_KEPT not in own.output
    assert load_config().agents.one_model == {}


def test_a_reset_says_under_json_what_it_kept(in_an_agent: None) -> None:
    said: dict[str, Any] = json.loads(_rlx("--json", "config", "reset", "--yes").stdout)
    assert said["reset"] is True and said["one_model_kept"] is True
    assert "power_saver_kept" not in said and _held() == CHOICE


ALL_KEPT = (
    settings_service.POWER_SAVER_KEPT,
    settings_service.ONE_MODEL_KEPT,
    settings_service.NAMES_KEPT,
)


def _all_three() -> tuple[bool, OneModelSettings | None, dict[str, str]]:
    held = load_config()
    shared = held.agents.one_model.get(CLAUDE)
    return held.power_saver.enabled, shared, dict(held.called.names)


def _their_keys() -> list[Key]:
    held = held_keys()
    return [
        *settings_service.power_saver_held(held),
        *settings_service.one_model_held(held),
        *settings_service.role_names_held(held),
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ("config", "reset", "--yes"),
        ("--json", "config", "reset", "--yes"),
        ("init", "--reinit", "--yes"),
    ],
)
def test_all_that_is_the_persons_is_kept_together(
    chosen: None, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    """Power saver, the one model and the names: an agent's reset keeps each and says each, the
    person's own keeps none."""
    settings_service.set_power_saver(True)
    settings_service.set_names(OWN, {"coder": "Bix"})
    keys = _their_keys()
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    theirs = (True, CHOICE, {"coder": "Bix"})
    assert _all_three() == theirs
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx(*argv)
    assert result.exit_code == 0, result.output
    if "--json" in argv:
        said = json.loads(result.stdout)
        assert [said[f"{one}_kept"] for one in ("power_saver", "one_model", "names")] == [True] * 3
    else:
        assert [one for one in ALL_KEPT if one in result.output] == list(ALL_KEPT)
    assert _all_three() == theirs and load_config().ui.confirm_stop is True
    assert keys and _their_keys() == keys, "each is the person's still, for the next reset too"

    monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
    own = _rlx(*argv)
    assert own.exit_code == 0 and "_kept" not in own.output
    assert not [one for one in ALL_KEPT if one in own.output]
    assert _all_three() == (False, None, {})


@pytest.mark.needs_captain
def test_the_captain_sets_it_on_the_persons_word(
    in_an_agent: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one caller in an agent's environment that acts on the person's words
    (``fleet.from_the_owner``)."""
    assert experimental.captain_enabled()
    monkeypatch.setattr(fleet_service, "_the_captains_row", lambda own, store=None: True)
    settings_service.set_one_model(CLAUDE, on=False, model="sonnet", effort=None)
    assert _held() == OneModelSettings(on=False, model="sonnet")


def test_the_person_sets_it_in_a_terminal(chosen: None) -> None:
    result = _rlx("config", "set", f"agents.one_model.{CLAUDE}.on", "false")
    assert result.exit_code == 0, result.output
    assert _held().on is False


def test_a_terminal_ticks_it_in_a_home_that_never_had_it() -> None:
    """The page writes the table as it saves it; until then its keys were "unknown"."""
    key = f"agents.one_model.{CLAUDE}.on"
    assert _rlx("config", "get", key).output.strip() == f"{key} = false"
    assert load_config().agents.one_model == {}, "asked for, it is not chosen"
    assert _rlx("config", "unset", key).exit_code == 0
    result = _rlx("config", "set", key, "true")
    assert result.exit_code == 0, result.output
    assert _held().on is True and ("agents", "one_model", CLAUDE, "model") not in held_keys()
    for unknown in ("agents.one_model.nobody.on", f"agents.one_model.{CLAUDE}.colour"):
        assert "unknown config key" in _rlx("config", "set", unknown, "true").output
