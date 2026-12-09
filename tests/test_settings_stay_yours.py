"""CF1: a setting the person set stays theirs; only what they never set follows the defaults.

Until CF1 a save wrote only what DIFFERED from today's default, so a choice equal to it (Outline
picked while Outline was the default, a switch turned off and back on, ``config set`` of the
default's own value) left no record, and moved the next time a release changed that default.
Now a save writes every key the file holds already and every key a setter names, even at the
default; a key leaves the file only when it is unset (``config unset``, ctrl+z of its first
change, Reset all). Untouched defaults are still never written.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import config as config_mod
from aisquare.core.config import (
    CONFIG_VERSION,
    AccountsSettings,
    AppConfig,
    UiSettings,
    holds_a_setting,
    load_config,
    save_config,
    system_defaults,
)
from aisquare.core.harness import PLAIN_ROLE
from aisquare.core.paths import config_path
from aisquare.models import RedactionLevel
from aisquare.services import settings as settings_service

#: The role tables every save writes whole, for builds before the layers.
_ROLES: dict[str, Any] = {
    role: table for role, table in system_defaults()["fleet"]["roles"].items() if role != PLAIN_ROLE
}


def _file(target: Path | None = None) -> dict[str, Any]:
    return tomllib.loads((target or config_path()).read_text(encoding="utf-8"))


@contextmanager
def _default_moved(model: type[BaseModel], field: str, value: object) -> Iterator[None]:
    """``model``'s default for ``field`` is ``value`` inside the block, as a release that moves
    it would have it: every layer reads the models' own defaults (``system_defaults``)."""
    info = model.model_fields[field]
    before = info.default
    info.default = value
    model.model_rebuild(force=True)
    config_mod._LAST_PARSE = None  # parsed under the old default: parse again
    try:
        yield
    finally:
        info.default = before
        model.model_rebuild(force=True)
        config_mod._LAST_PARSE = None


# --- a choice equal to the default is written ------------------------------------------------


def test_config_set_of_the_default_s_own_value_writes_the_key(runner: CliRunner) -> None:
    assert AccountsSettings().switch_at == 85
    result = runner.invoke(app, ["config", "set", "accounts.switch_at", "85"])
    assert result.exit_code == 0, result.output
    assert _file()["accounts"] == {"switch_at": 85}


def test_each_setter_writes_its_key_at_the_default_and_nothing_untouched() -> None:
    """App settings' Display switch and *Icons*, ``config redaction``: each picks the default's
    own value here, and each is written. Nothing else is: the file stays the person's."""
    settings_service.set_display_choice("bell", True)
    settings_service.set_icon_style(config_mod.DEFAULT_ICON_STYLE)
    settings_service.set_redaction(RedactionLevel.standard)
    assert _file() == {
        "config_version": CONFIG_VERSION,
        "redaction": {"level": "standard"},
        "fleet": {"roles": _ROLES},
        "ui": {"bell": True, "icons": config_mod.DEFAULT_ICON_STYLE},
    }


# --- the default then moves on ---------------------------------------------------------------


def test_a_pick_of_the_old_default_is_kept_and_a_home_that_never_set_it_follows_the_new(
    tmp_path: Path,
) -> None:
    """The owner's case: Outline picked while Outline was the default (0.10.3), then Symbols
    became the default (0.10.4). That home keeps Outline; one that never picked follows."""
    other = tmp_path / "other-home" / "config.toml"
    with _default_moved(UiSettings, "icons", "outline"):
        assert load_config().ui.icons == "outline"
        settings_service.set_icon_style("outline")  # the default's own set, picked
        never = load_config(other)
        never.ui.bell = False
        save_config(never, other)  # this home sets something else
    assert UiSettings().icons == "symbols"
    assert load_config().ui.icons == "outline", "the pick is theirs"
    assert load_config(other).ui.icons == "symbols", "never set: the new default"
    assert load_config(other).ui.bell is False


def test_a_config_set_of_the_default_survives_the_default_moving(tmp_path: Path) -> None:
    other = tmp_path / "other-home" / "config.toml"
    settings_service.set_value("accounts.switch_at", "85")  # today's default
    save_config(load_config(other), other)  # a home that set nothing
    with _default_moved(AccountsSettings, "switch_at", 90):
        assert load_config().accounts.switch_at == 85
        assert load_config(other).accounts.switch_at == 90


# --- what the file holds stays -----------------------------------------------------------------


def test_a_key_the_file_holds_at_the_default_survives_an_unrelated_save() -> None:
    target = config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"config_version = {CONFIG_VERSION}\n\n[ui]\nbell = true\n\n[accounts]\nswitch_at = 85\n",
        encoding="utf-8",
    )
    settings_service.set_value("fleet.escape_key", "f11")
    written = _file()
    assert written["ui"] == {"bell": True}
    assert written["accounts"] == {"switch_at": 85}
    assert written["fleet"]["escape_key"] == "f11"
    save_config(load_config())  # a save of nothing in particular
    assert _file()["ui"] == {"bell": True}


def test_a_held_key_set_back_to_the_default_stays_in_the_file() -> None:
    """A switch turned off and back on: still the person's, at its default."""
    settings_service.set_display_choice("show_usage", False)
    settings_service.set_display_choice("show_usage", True)
    assert _file()["ui"] == {"show_usage": True}


# --- a key leaves only when it is unset --------------------------------------------------------


def test_config_unset_takes_the_key_out_and_it_follows_the_default(runner: CliRunner) -> None:
    settings_service.set_value("ui.icons", "outline")
    settings_service.set_value("accounts.switch_at", "70")
    result = runner.invoke(app, ["config", "unset", "ui.icons"])
    assert result.exit_code == 0, result.output
    assert f"ui.icons = {config_mod.DEFAULT_ICON_STYLE}" in result.output
    assert "system default" in result.output
    written = _file()
    assert "ui" not in written, "no empty [ui] table left behind"
    assert written["accounts"] == {"switch_at": 70}, "the other key stays"
    assert load_config().ui.icons == config_mod.DEFAULT_ICON_STYLE
    with _default_moved(UiSettings, "icons", "bar"):
        assert load_config().ui.icons == "bar", "unset: it follows the default"
    as_json = runner.invoke(app, ["--json", "config", "unset", "accounts.switch_at"])
    assert as_json.exit_code == 0, as_json.output
    assert json.loads(as_json.output) == {"accounts.switch_at": "85"}
    assert "accounts" not in _file()


def test_config_unset_of_a_key_it_does_not_know_fails_and_writes_nothing(
    runner: CliRunner,
) -> None:
    settings_service.set_value("ui.bell", "false")
    before = config_path().read_bytes()
    for key in ("ui.nope", "team.profiles.coder.bin", "ui"):
        result = runner.invoke(app, ["config", "unset", key])
        assert result.exit_code == 1, (key, result.output)
        assert "unknown config key" in result.output
    assert config_path().read_bytes() == before


def test_reset_all_clears_every_key_one_at_its_default_included() -> None:
    """Reset all takes back what the person set, a choice of the default's value too: a file
    holding only that has something to reset."""
    settings_service.set_value("ui.bell", "true")
    settings_service.set_value("fleet.escape_key", "f12")
    assert config_mod.held_keys() >= {("ui", "bell"), ("fleet", "escape_key")}
    assert holds_a_setting() and settings_service.anything_to_reset()
    backup = settings_service.reset_settings()
    assert backup is not None
    assert tomllib.loads(backup.read_text(encoding="utf-8"))["ui"] == {"bell": True}
    assert not config_path().exists() or not holds_a_setting()
    assert config_mod.held_keys() == frozenset()


@pytest.mark.parametrize("key", ["ui.dont_ask", "ui.confirm_stop"])
def test_config_unset_of_either_half_of_stop_s_choice_takes_both_out(
    runner: CliRunner, key: str
) -> None:
    """Stop's choice is said twice (``confirm_stop = false`` and ``stop`` in ``dont_ask``):
    one left behind said it again, and the unset key read back as it was (tester of CF1)."""
    settings_service.set_value("ui.dont_ask", "stop")
    assert _file()["ui"] == {"confirm_stop": False, "dont_ask": ["stop"]}
    result = runner.invoke(app, ["config", "unset", key])
    assert result.exit_code == 0, result.output
    assert "ui" not in _file()
    ui = load_config().ui
    assert (ui.confirm_stop, ui.dont_ask) == (True, [])
    settings_service.set_value("accounts.switch_at", "70")  # an unrelated save after it
    assert "ui" not in _file()


def test_init_reinit_leaves_no_setting_held_but_what_it_carries(runner: CliRunner) -> None:
    """``init --reinit`` resets config.toml by writing the defaults over it. A key the file held
    is not kept there at the default, so after the reset none reads as the person's and each
    follows the defaults again; Remote's decided switch is carried, as before (tester of CF1)."""
    assert runner.invoke(app, ["init"], catch_exceptions=False).exit_code == 0
    for key, value in (
        ("ui.icons", "solid"),
        ("accounts.switch_at", "70"),
        ("ui.bell", "false"),
        ("fleet.escape_key", "f12"),  # one set at the default's own value
        ("experimental.remote", "false"),
    ):
        settings_service.set_value(key, value)
    reinit = runner.invoke(app, ["init", "--reinit"], catch_exceptions=False)
    assert reinit.exit_code == 0, reinit.output
    written = _file()
    assert "ui" not in written and "accounts" not in written
    assert "escape_key" not in written["fleet"]
    assert written["experimental"] == {"remote": False}, "carried across the reset"
    assert not holds_a_setting()
    assert settings_service.overrides() == {"experimental": {"remote": False}}
    with _default_moved(UiSettings, "icons", "bar"):
        assert load_config().ui.icons == "bar", "follows the default again"


def test_a_save_that_sets_nothing_still_holds_no_setting() -> None:
    """Every save writes the role tables whole for older builds: no one's choice, so not a
    setting (Reset all has nothing to do), and not yours."""
    save_config(load_config())
    assert ("fleet", "roles", "coder", "worktree") in config_mod.held_keys()
    assert not holds_a_setting()
    assert settings_service.overrides() == {}


# --- config list tells yours from the default's ------------------------------------------------


def test_config_list_names_what_is_yours(runner: CliRunner) -> None:
    settings_service.set_value("ui.icons", config_mod.DEFAULT_ICON_STYLE)
    settings_service.set_value("accounts.switch_at", "70")
    yours = runner.invoke(app, ["config", "list", "--overrides"])
    assert yours.exit_code == 0, yours.output
    assert tomllib.loads(yours.output) == {
        "accounts": {"switch_at": 70},
        "ui": {"icons": config_mod.DEFAULT_ICON_STYLE},
    }
    full = runner.invoke(app, ["config", "list"])
    assert full.exit_code == 0, full.output
    assert tomllib.loads(full.output)["accounts"]["pick"] == "headroom"  # still TOML, in full
    tail = full.output.rstrip().splitlines()[-2:]
    assert tail == [
        "# yours, set in your config file: accounts.switch_at, ui.icons",
        "# every other value is the system default",
    ]
    as_json = runner.invoke(app, ["--json", "config", "list"])
    assert as_json.exit_code == 0
    assert set(json.loads(as_json.output)) == set(AppConfig.model_fields), "its shape is kept"


def test_config_list_with_nothing_set_says_every_value_is_the_default(runner: CliRunner) -> None:
    full = runner.invoke(app, ["config", "list"])
    assert full.exit_code == 0, full.output
    tomllib.loads(full.output)
    assert full.output.rstrip().splitlines()[-1] == (
        "# every value is the system default: your config file sets none"
    )
