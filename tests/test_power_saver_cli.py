"""PS1: ``rlx power-saver on|off|status``, the tray's *Power saver* check item, and the service's
power saver part: each turns, or shows, the one switch App settings turns
(``[power_saver] enabled``).

The tray hands its click to a detached ``rlx power-saver on`` or ``off``, as it hands
*Restart* to ``rlx service restart``: the tray never writes the config itself. Every tick
here is a stub; no test reads this machine's processes or changes one's priority.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.config import load_config
from aisquare.services import power_saver as ps
from aisquare.services import service_host, tray, tray_linux
from aisquare.services import settings as settings_service
from aisquare.services.tray import POWER_SAVER, MenuItem, Tray
from tests import test_tray as tray_suite

#: This Mac's size, as the labels say it: 14 logical CPUs, 48 GiB.
MAC = ps.Machine(14, 48 * 1024 * 1024)


@pytest.fixture(autouse=True)
def ticks(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Each tick the CLI takes, recorded with the switch as it found it: none reads ``ps``."""
    seen: list[bool] = []

    def tick() -> ps.Report:
        on = load_config().power_saver.enabled
        seen.append(on)
        return ps.Report(ps.State(on=on), ("turned on",) if on else ("turned off",))

    monkeypatch.setattr(ps, "tick_power_saver", tick)
    monkeypatch.setattr(ps, "this_machine", lambda: MAC)
    return seen


def _rlx(*args: str) -> Any:
    return CliRunner().invoke(app, list(args), catch_exceptions=False)


# --- the CLI ---------------------------------------------------------------------------------


def test_on_saves_the_switch_and_its_limits_takes_a_tick_and_says_a_clamp(
    ticks: list[bool],
) -> None:
    result = _rlx("power-saver", "on", "--cpu", "95", "--memory", "40")
    assert result.exit_code == 0, result.output
    saved = load_config().power_saver
    assert (saved.enabled, saved.cpu_percent, saved.memory_percent) == (True, 80, 40)
    assert ticks == [True], "one tick at once, so on takes effect now"
    assert "note: cpu_percent is 10 to 80 in steps of 5: 95 was moved to 80" in result.stderr
    assert "Power saver is on: rlx keeps its agents to 80% CPU and 40% memory" in result.stdout
    [now] = [line for line in result.stdout.splitlines() if line.startswith("Now: ")]
    assert "turned on" in now, "what the tick did"


def test_off_saves_the_switch_and_takes_a_tick(ticks: list[bool]) -> None:
    settings_service.set_power_saver(True)
    result = _rlx("power-saver", "off")
    assert result.exit_code == 0, result.output
    assert load_config().power_saver.enabled is False
    assert ticks == [False]
    assert result.stdout.startswith("Power saver is off")


def test_on_with_a_config_that_will_not_read_fails_and_turns_nothing_on(
    ticks: list[bool],
) -> None:
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text("[power_saver\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["--json", "power-saver", "on"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "config_unwritable"
    assert ticks == []


def _seed_over() -> None:
    settings_service.set_power_saver(True)
    now = datetime.now(UTC)
    ps.write_state(
        ps.State(
            on=True,
            since=now,
            measured_at=now,
            usage=ps.Usage(41.0, 9.0, "normal", 6, 140),
            over_cpu=True,
            lowered=frozenset([5, 6, 7]),
            paused=(ps.Paused("agt_x", "prj_a", "coder-2", now),),
        )
    )


def test_status_says_the_limits_rlxs_share_and_what_is_held_lowered_and_paused() -> None:
    _seed_over()
    result = _rlx("power-saver", "status")
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0].startswith("Power saver is on, since ")
    assert "  CPU limit:     25% · about 3.5 of 14 cores" in lines
    assert "  Memory limit:  35% · about 17 of 48 GB" in lines
    assert "  rlx now:       41% CPU · 9% memory" in lines
    assert "  Over:          CPU 41% over 25%" in lines
    assert any(line.startswith("  Held:          new spawns") for line in lines)
    assert "  Lowered:       3 process(es) at background priority" in lines
    assert any(line.startswith("  Paused:        coder-2 (since ") for line in lines)
    assert any(line.startswith("  Enforced:      kept to by a running rlx") for line in lines)
    assert any(line.startswith("  On this machine: ") for line in lines)


def test_status_as_json_is_one_object() -> None:
    _seed_over()
    result = _rlx("--json", "power-saver", "status")
    found = json.loads(result.stdout)
    assert found["enabled"] is True
    assert (found["cpu_percent"], found["memory_percent"]) == (25, 35)
    assert found["usage"]["cpu_percent"] == 41.0
    assert found["over"] == {"cpu": True, "memory": False, "any": True}
    assert found["lowered"] == 3 and found["ticking"] is True
    assert [p["label"] for p in found["paused"]] == ["coder-2"]
    assert found["machine"] == {"cpus": 14, "memory_kb": 48 * 1024 * 1024}
    assert found["steps"] == ps.steps_here()


def test_status_while_off_says_how_to_turn_it_on() -> None:
    ps.write_state(ps.State(measured_at=datetime.now(UTC), usage=ps.Usage(3.0, 2.0)))
    result = _rlx("power-saver", "status")
    assert result.stdout.splitlines()[0] == "Power saver is off. Turn it on: rlx power-saver on"
    assert "Held" not in result.stdout and "Paused" not in result.stdout


# --- the tray --------------------------------------------------------------------------------


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_rlx", lambda args: seen.append(list(args)))
    return seen


def _tray() -> Tray:
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    return Tray(platform="linux", read_status=lambda: None, config=paths.config_path())


def _item(rows: list[MenuItem]) -> MenuItem | None:
    return next((row for row in rows if row.action == POWER_SAVER), None)


def test_the_tray_shows_power_saver_ticked_as_the_config_says() -> None:
    shown = _tray()
    item = _item(shown.items())
    assert item is not None and item.label == "Power saver" and item.checked is False
    settings_service.set_power_saver(True)
    item = _item(shown.items())
    assert item is not None and item.checked is True


def test_a_tray_with_no_config_or_one_that_will_not_read_shows_no_item() -> None:
    assert _item(Tray(platform="linux", read_status=lambda: None).items()) is None
    shown = _tray()
    paths.config_path().write_text("[power_saver\n", encoding="utf-8")
    assert _item(shown.items()) is None


def test_the_tray_and_the_cli_toggle_the_one_switch(
    spawned: list[list[str]], ticks: list[bool]
) -> None:
    """The tray's click hands ``rlx power-saver on`` (or ``off``) to a detached rlx: run here
    as that rlx would run it, it turns the switch App settings shows."""
    shown = _tray()
    shown.act(POWER_SAVER)
    assert spawned == [["power-saver", "on"]] and shown.error is None
    assert _rlx(*spawned[-1]).exit_code == 0
    assert load_config().power_saver.enabled is True
    item = _item(shown.items())
    assert item is not None and item.checked is True

    shown.act(POWER_SAVER)
    assert spawned[-1] == ["power-saver", "off"]
    _rlx(*spawned[-1])
    assert load_config().power_saver.enabled is False
    assert ticks == [True, False]


def test_a_click_with_a_config_that_will_not_read_is_said_on_the_menu(
    spawned: list[list[str]],
) -> None:
    shown = _tray()
    paths.config_path().write_text("[power_saver\n", encoding="utf-8")
    shown.act(POWER_SAVER)
    assert spawned == []
    assert shown.error is not None and "config would not read" in shown.error


def test_on_linux_the_item_is_a_dbusmenu_checkmark() -> None:
    settings_service.set_power_saver(True)
    item = tray_linux.Item(_tray())
    (reply,) = tray_suite._replies(
        item,
        tray_linux.MENU_PATH,
        tray_linux.MENU_INTERFACE,
        "GetLayout",
        "iias",
        (0, -1, []),
    )
    _, layout = reply.body
    props = [child[1] for _, child in layout[2] if child[1].get("label") == ("s", "Power saver")]
    assert props == [
        {
            "label": ("s", "Power saver"),
            "enabled": ("b", True),
            "toggle-type": ("s", "checkmark"),
            "toggle-state": ("i", 1),
        }
    ]


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit is macOS's")
def test_on_macos_the_item_is_a_menu_item_with_its_state() -> None:
    pytest.importorskip("AppKit")
    from aisquare.services import tray_macos

    on = tray_macos.menu_item(MenuItem("Power saver", POWER_SAVER, checked=True), None)
    off = tray_macos.menu_item(MenuItem("Power saver", POWER_SAVER, checked=False), None)
    plain = tray_macos.menu_item(MenuItem("Open rlx", tray.OPEN), None)
    assert (on.state(), off.state(), plain.state()) == (1, 0, 0)


# --- the service -------------------------------------------------------------------------------


def test_the_service_hosts_a_power_saver_part_every_five_seconds() -> None:
    parts = [part for part in service_host.default_parts() if part.name == "power-saver"]
    assert len(parts) == 1 and parts[0].every == ps.TICK_SECONDS == 5.0


@pytest.mark.parametrize(
    ("report", "state", "detail"),
    [
        (ps.Report(ps.State(), skipped="off"), "off", "power saver is off"),
        (ps.Report(ps.State(on=True), ("lowered 3 new process(es)",)), "ok", None),
        (ps.Report(ps.State(on=True, problem="ps could not be read")), "error", None),
        (ps.Report(ps.State(), skipped="another rlx enforces power saver"), "ok", None),
    ],
)
def test_the_parts_health_says_what_the_tick_did(
    report: ps.Report, state: str, detail: str | None
) -> None:
    health = service_host.PowerSaverPart(tick=lambda: report).tick_part()
    assert health.state == state
    if detail is not None:
        assert health.detail == detail


def test_the_cli_never_writes_the_config_from_the_tray_process(tmp_path: Path) -> None:
    """The tray reads ``[power_saver]`` with ``tomllib`` and writes nothing: a click is the
    CLI's to save."""
    config = tmp_path / "config.toml"
    config.write_text("[power_saver]\nenabled = true\n", encoding="utf-8")
    before = config.read_bytes()
    assert tray.power_saver_on(config) is True
    assert config.read_bytes() == before
    config.write_text("[power_saver]\nenabled = 1\n", encoding="utf-8")
    assert tray.power_saver_on(config) is False, "only true is on"
    assert tray.power_saver_on(tmp_path / "missing.toml") is False
