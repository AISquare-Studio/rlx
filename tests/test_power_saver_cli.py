"""PS1: ``rlx power-saver on|off|status``, the tray's *Power saver* check item, and the service's
power saver part: each turns, or shows, the one switch App settings turns
(``[power_saver] enabled``).

The tray hands its click to a detached ``rlx power-saver on`` or ``off``, as it hands
*Restart* to ``rlx service restart``: the tray never writes the config itself. Every tick
here is a stub; no test reads this machine's processes or changes one's priority.
"""

from __future__ import annotations

import functools
import json
import sys
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths
from aisquare.core.config import PowerSaverSettings, held_keys, load_config
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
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

    def tick(*, by: str) -> ps.Report:
        assert by == ps.CLI_TICK, "the CLI's own tick says so: status never counts it"
        on = load_config().power_saver.enabled
        seen.append(on)
        return ps.Report(ps.State(on=on), ("turned on",) if on else ("turned off",))

    monkeypatch.setattr(ps, "tick_power_saver", tick)
    monkeypatch.setattr(ps, "this_machine", lambda: MAC)
    return seen


def _rlx(*args: str) -> Any:
    return CliRunner().invoke(app, list(args), catch_exceptions=False)


def _ticked(*switches: bool) -> list[bool]:
    """What :func:`ticks` records on this platform for ``on``/``off`` runs that found the switch
    as ``switches`` say: one tick each, and none on Windows, where no step applies and the CLI
    takes no tick (``power_saver.ticks_here``; status's steps line says so)."""
    return list(switches) if ps.ticks_here() else []


# --- the CLI ---------------------------------------------------------------------------------


def test_on_saves_the_switch_and_its_limits_takes_a_tick_and_says_a_clamp(
    ticks: list[bool],
) -> None:
    result = _rlx("power-saver", "on", "--cpu", "95", "--memory", "40")
    assert result.exit_code == 0, result.output
    saved = load_config().power_saver
    assert (saved.enabled, saved.cpu_percent, saved.memory_percent) == (True, 80, 40)
    assert ticks == _ticked(True), "one tick at once, so on takes effect now"
    assert "note: cpu_percent is 10 to 80 in steps of 5: 95 was moved to 80" in result.stderr
    assert "Power saver is on: rlx keeps its agents to 80% CPU and 40% memory" in result.stdout
    nows = [line for line in result.stdout.splitlines() if line.startswith("Now: ")]
    if ps.ticks_here():
        [now] = nows
        assert "turned on" in now, "what the tick did"
    else:
        assert nows == [], "Windows: no tick, so no Now line"


def test_off_saves_the_switch_and_takes_a_tick(ticks: list[bool]) -> None:
    settings_service.set_power_saver(True)
    result = _rlx("power-saver", "off")
    assert result.exit_code == 0, result.output
    assert load_config().power_saver.enabled is False
    assert ticks == _ticked(False)
    assert result.stdout.startswith("Power saver is off")


def test_on_linux_on_says_before_anything_is_lowered_that_nice_19_lasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Printed before the first tick, which is what lowers anything: its stand-in prints a mark,
    and the note comes first in what the person sees. Each platform as it is, on every CI leg:
    its before-on note and whether the CLI ticks there (``ticks_here``) both. The CLI has no
    width to keep to, so its note is the whole sentence, why included, not the section's line."""
    said, ticks_on = ps.before_on_said, ps.ticks_here
    assert said("linux", why=True) == ps.LINUX_KEPT_LOW_WHY != ps.LINUX_KEPT_LOW
    assert said("darwin", why=True) is None and ticks_on("linux")

    def tick(*, by: str) -> ps.Report:
        typer.echo("the first tick lowers", err=True)
        return ps.Report(ps.State(on=True), ("turned on",))

    monkeypatch.setattr(ps, "tick_power_saver", tick)
    monkeypatch.setattr(ps, "before_on_said", functools.partial(said, "darwin"))
    monkeypatch.setattr(ps, "ticks_here", lambda: ticks_on("darwin"))
    mac = _rlx("power-saver", "on").output
    assert "note:" not in mac and "the first tick lowers" in mac, "the control: macOS says nothing"
    monkeypatch.setattr(ps, "before_on_said", functools.partial(said, "linux"))
    monkeypatch.setattr(ps, "ticks_here", lambda: ticks_on("linux"))

    seen = _rlx("power-saver", "on").output
    assert seen.index(f"note: {ps.LINUX_KEPT_LOW_WHY}") < seen.index("the first tick lowers")
    assert ps.LINUX_KEPT_LOW not in seen, "the whole sentence, not the section's short line"
    on = json.loads(_rlx("--json", "power-saver", "on").stdout)
    assert on["note"] == ps.LINUX_KEPT_LOW_WHY
    assert "nice 19" not in _rlx("power-saver", "off").output, "said before on, not at off"


def test_off_claims_normal_priority_only_when_nothing_keeps_a_lower_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On Windows the CLI takes no tick, and nothing was ever lowered there: normal priority,
    as the control says, whatever a tick would have found."""
    settings_service.set_power_saver(True)
    assert "agents run at normal priority" in _rlx("power-saver", "off").stdout, "the control"
    left = ps.State(kept_low={5: datetime.now(UTC)})
    monkeypatch.setattr(ps, "tick_power_saver", lambda *, by: ps.Report(left, ("turned off",)))
    settings_service.set_power_saver(True)
    said = _rlx("power-saver", "off").stdout
    if ps.ticks_here():
        assert said.startswith("Power saver is off: nothing is held for it")
        assert "agents run at normal priority" not in said and ps.kept_low_said(1) in said
    else:
        assert said.startswith("Power saver is off: agents run at normal priority")
        assert "Now:" not in said


def test_off_while_another_rlx_holds_the_tick_says_that_rlx_puts_agents_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The lock held elsewhere, the CLI's tick puts nothing back, and the state it reads is still
    the running rlx's, on, with what it lowered. So the off line never says agents are back at
    normal priority: the running rlx puts them back at its next tick, and on Linux what it
    lowered keeps nice 19. On Windows no tick is taken: the plain line, as the control says."""
    started = datetime.now(UTC)
    held = ps.State(on=True, lowered={5: started, 6: started})
    monkeypatch.setattr(
        ps, "tick_power_saver", lambda *, by: ps.Report(held, skipped=ps.ENFORCED_ELSEWHERE)
    )
    settings_service.set_power_saver(True)
    said = _rlx("power-saver", "off").stdout
    if ps.ticks_here():
        assert said.splitlines()[0] == ps.off_elsewhere_said()
        assert "normal priority" not in said and "said below" not in said
        assert f"Now: {ps.ENFORCED_ELSEWHERE}." in said
    else:
        assert said.startswith("Power saver is off: agents run at normal priority")
    linux, mac = ps.off_elsewhere_said("linux"), ps.off_elsewhere_said("darwin")
    assert "puts agents back at its next tick" in mac and "nice 19" not in mac
    assert linux.startswith(mac[:-1]) and "keeps nice 19 until it ends" in linux


def test_on_windows_the_cli_takes_no_tick_to_find_ps_unread(
    monkeypatch: pytest.MonkeyPatch, ticks: list[bool]
) -> None:
    monkeypatch.setattr(ps, "ticks_here", lambda: False)
    on = _rlx("power-saver", "on")
    off = _rlx("power-saver", "off")
    assert on.exit_code == off.exit_code == 0, on.output + off.output
    assert ticks == [], "no step applies there: status's steps line says so"
    assert "Now:" not in on.stdout + off.stdout and "first tick failed" not in on.stderr


def test_on_with_a_config_that_will_not_read_fails_and_turns_nothing_on(
    ticks: list[bool],
) -> None:
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text("[power_saver\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["--json", "power-saver", "on"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"] == "config_unwritable"
    assert ticks == []


def _seed_over(by: str = "service") -> None:
    settings_service.set_power_saver(True)
    now = datetime.now(UTC)
    ps.write_state(
        ps.State(
            on=True,
            since=now,
            measured_at=now,
            usage=ps.Usage(41.0, 9.0, "normal", 6, 140),
            over_cpu=True,
            lowered={5: now, 6: now, 7: now},
            paused=(ps.Paused("agt_x", "prj_a", "coder-2", now),),
            ticked_by=by,
        )
    )


@pytest.mark.parametrize(("by", "running"), [("service", True), ("asq", True), ("cli", False)])
def test_status_never_counts_the_clis_own_tick_as_a_running_rlx(by: str, running: bool) -> None:
    """``rlx power-saver on`` takes a tick and ends: a moment later status must not say a
    running rlx keeps to it. Only a tick of the service's or an asq's does."""
    _seed_over(by)
    lines = _rlx("power-saver", "status").stdout.splitlines()
    enforced = next(line for line in lines if line.startswith("  Enforced:"))
    assert ("kept to by a running rlx" in enforced) is running, enforced
    assert json.loads(_rlx("--json", "power-saver", "status").stdout)["ticking"] is running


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


def test_off_with_a_resume_that_failed_status_and_json_say_what_is_left() -> None:
    """Off is not "off" while something it did is not undone: the status says what is left and
    the last problem, and ``--json`` says ``left_to_undo``."""
    now = datetime.now(UTC)
    ps.write_state(
        ps.State(
            measured_at=now,
            usage=ps.Usage(3.0, 2.0),
            paused=(ps.Paused("agt_x", "prj_a", "coder-2", now),),
            lowered={5: now},
            problem="resume coder-2: FleetError: coder-2 would not start",
            tried_at=now,
        )
    )
    lines = _rlx("power-saver", "status").stdout.splitlines()
    assert lines[0] == "Power saver is off, with some of it not yet undone."
    assert "  Still paused:  coder-2 (its resume failed)" in lines
    assert (
        "  Retried:       tried again every 1 min while rlx runs (the service, or an open asq)"
        in lines
    ), "only a running rlx tries again"
    assert any(line.startswith("  Still lowered: 1 process(es)") for line in lines)
    assert "  Last problem:  resume coder-2: FleetError: coder-2 would not start" in lines
    found = json.loads(_rlx("--json", "power-saver", "status").stdout)
    assert found["left_to_undo"] is True and found["problem"].startswith("resume coder-2")


def test_off_with_processes_kept_low_status_and_json_say_them_until_they_end() -> None:
    """Off with processes this user may not raise again: not a bare "off", in words or in
    ``--json``."""
    now = datetime.now(UTC)
    ps.write_state(ps.State(measured_at=now, kept_low={5: now, 6: now}, tried_at=now))
    lines = _rlx("power-saver", "status").stdout.splitlines()
    assert lines[0] == "Power saver is off, with some of it not yet undone."
    assert f"  Kept low:      {ps.kept_low_said(2)}" in lines
    assert f"  Retried:       {ps.retry_said()}" in lines
    found = json.loads(_rlx("--json", "power-saver", "status").stdout)
    assert found["kept_low"] == 2 and found["left_to_undo"] is True


def test_off_says_on_its_now_line_what_it_could_not_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_service.set_power_saver(True)
    now = datetime.now(UTC)
    left = ps.State(
        paused=(ps.Paused("agt_x", "prj_a", "coder-2", now),),
        problem="resume coder-2: FleetError: coder-2 would not start",
        tried_at=now,
    )
    monkeypatch.setattr(ps, "tick_power_saver", lambda **_: ps.Report(left, ("turned off",)))
    said = _rlx("power-saver", "off").stdout
    if ps.ticks_here():
        assert "Now: turned off; rlx not measured; not done: resume coder-2: FleetError" in said
        assert f"still paused: coder-2; {ps.retry_said()}." in said
    else:  # Windows: no tick, and rlx runs no fleet there to pause
        assert "Now:" not in said and "still paused" not in said


@pytest.mark.parametrize(
    "argv",
    [
        ["power-saver", "off"],
        ["power-saver", "on", "--cpu", "40"],
        ["config", "set", "power_saver.memory_percent", "50"],
        ["config", "set", "power_saver.enabled", "false"],
        ["config", "unset", "power_saver.enabled"],
        ["config", "unset", "power_saver.cpu_percent"],
    ],
)
def test_from_a_fleet_agents_shell_the_switch_and_its_limits_are_refused(
    argv: list[str], ticks: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch is the person's: from an agent's environment ``on``, ``off`` and a limit
    refuse, as ending a pause does, and nothing is written or ticked. The control: the same
    from the person's shell is taken (the other tests)."""
    settings_service.set_power_saver(True)
    before = paths.config_path().read_bytes()
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx("--json", *argv)
    assert result.exit_code == 1, result.output
    said = json.loads(result.stdout)
    assert said["error"] == "owner_only"
    assert "power saver is the owner's switch, and only the owner" in said["detail"]
    assert said["detail"].endswith("nothing was changed")
    assert paths.config_path().read_bytes() == before and ticks == []


def test_from_a_fleet_agents_shell_a_config_reset_keeps_power_saver_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reset run from an agent's environment puts every other setting back and leaves the
    owner's switch and limits; the owner's own reset resets them too (the control)."""
    settings_service.set_power_saver(True)
    settings_service.set_power_saver_limit("cpu_percent", 40)
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx("config", "reset", "--yes")
    assert result.exit_code == 0, result.output
    assert f"note: {settings_service.POWER_SAVER_KEPT}" in result.stdout
    after = load_config()
    assert (after.power_saver.enabled, after.power_saver.cpu_percent) == (True, 40)
    assert after.ui.confirm_stop is True, "every other setting is reset"

    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    said = json.loads(_rlx("--json", "config", "reset", "--yes").stdout)
    assert said["reset"] is True and said["power_saver_kept"] is True

    monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
    owners = _rlx("config", "reset", "--yes")
    assert settings_service.POWER_SAVER_KEPT not in owners.stdout
    assert load_config().power_saver.enabled is False, "the owner's reset resets it"


def test_the_owners_config_unset_of_a_power_saver_key_takes_it_out() -> None:
    settings_service.set_power_saver_limit("cpu_percent", 40)
    result = _rlx("config", "unset", "power_saver.cpu_percent")
    assert result.exit_code == 0, result.output
    assert ("power_saver", "cpu_percent") not in held_keys()
    assert load_config().power_saver.cpu_percent == PowerSaverSettings().cpu_percent


def test_power_saver_keys_set_at_the_default_are_yours_and_an_agents_reset_keeps_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CF1: the switch and each limit write their key even at the default's own value, and an
    agent's ``init --reinit`` or ``config reset`` keeps every key the file held, and says so,
    so none goes back to not set."""
    settings_service.set_power_saver(False)
    settings_service.set_power_saver_limit("cpu_percent", PowerSaverSettings().cpu_percent)
    keys = {("power_saver", "enabled"), ("power_saver", "cpu_percent")}
    assert keys <= held_keys() and not load_config().power_saver.enabled
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")

    reinit = _rlx("init", "--reinit", "--yes")
    assert reinit.exit_code == 0, reinit.output
    assert settings_service.POWER_SAVER_KEPT in reinit.output
    assert keys <= held_keys(), "carried as the person's"
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    reset = _rlx("config", "reset", "--yes")
    assert reset.exit_code == 0, reset.output
    assert f"note: {settings_service.POWER_SAVER_KEPT}" in reset.stdout
    assert keys <= held_keys() and ("ui", "confirm_stop") not in held_keys()


def test_an_agents_reinit_says_power_saver_is_kept_only_when_the_file_held_some_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _rlx("config", "set", "ui.confirm_stop", "false").exit_code == 0
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx("init", "--reinit", "--yes")
    assert result.exit_code == 0, result.output
    assert settings_service.POWER_SAVER_KEPT not in result.output, "no key of it: nothing kept"
    assert settings_service.power_saver_held(held_keys()) == []


def test_from_a_fleet_agents_shell_init_reinit_keeps_power_saver_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_service.set_power_saver(True)
    settings_service.set_power_saver_limit("memory_percent", 50)
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx("init", "--reinit", "--yes")
    assert result.exit_code == 0, result.output
    assert settings_service.POWER_SAVER_KEPT in result.output
    after = load_config().power_saver
    assert (after.enabled, after.memory_percent) == (True, 50)

    monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
    assert _rlx("init", "--reinit", "--yes").exit_code == 0
    assert load_config().power_saver.enabled is False, "the owner's reinit resets it"


def test_from_a_fleet_agents_shell_status_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    result = _rlx("power-saver", "status")
    assert result.exit_code == 0 and result.stdout.startswith("Power saver is off.")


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
    assert ticks == _ticked(True, False)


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


def _inline(run: Callable[[], None]) -> None:
    """A part's tick run on the caller's thread: its health is the tick's at once."""
    run()


def test_the_service_hosts_a_power_saver_part_every_five_seconds() -> None:
    parts = [part for part in service_host.default_parts() if part.name == "power-saver"]
    assert len(parts) == 1 and parts[0].every == ps.TICK_SECONDS == 5.0


def test_the_service_ticks_power_saver_in_a_worker_that_never_holds_its_other_parts() -> None:
    """A tick held mid-way (a pause's grace, a turn-off's restarts): the host's loop still
    returns and ticks the other part; no second tick starts while it runs; once it ends, the
    health is its own; and the service's stop waits for a tick still running."""
    release, entered = threading.Event(), threading.Event()
    calls: list[str] = []

    def held() -> ps.Report:
        calls.append("tick")
        entered.set()
        assert release.wait(30), "the test released it"
        return ps.Report(ps.State(on=True), ("lowered 3 new process(es)",))

    class Other:
        name, first, every = "other", 0.0, 5.0
        ticked = 0

        def start_part(self) -> None: ...
        def stop_part(self) -> None: ...

        def tick_part(self) -> service_host.PartHealth:
            Other.ticked += 1
            return service_host.PartHealth("ok")

    part = service_host.PowerSaverPart(tick=held)
    now = [0.0]
    host = service_host.ServiceHost([part, Other()], clock=lambda: now[0])
    host.start_parts()
    host.tick_parts()
    assert entered.wait(30) and Other.ticked == 1, "the other part ticked with the tick held"
    assert host.health()["power-saver"].state == "waiting"
    now[0] += ps.TICK_SECONDS
    host.tick_parts()
    assert calls == ["tick"] and Other.ticked == 2, "no second tick while one runs"

    stopped = threading.Thread(target=part.stop_part)
    stopped.start()
    stopped.join(0.2)
    assert stopped.is_alive(), "the stop waits for the tick still running"
    release.set()
    stopped.join(30)
    assert not stopped.is_alive()
    health = part.tick_part()
    assert health.state == "ok" and "lowered 3 new process(es)" in (health.detail or "")
    assert calls == ["tick", "tick"], "the next tick starts once the held one ended"
    release.set()
    part.stop_part()


def test_a_tick_that_raises_in_the_worker_is_the_parts_error() -> None:
    calls: list[int] = []

    def tick() -> ps.Report:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("store locked")
        return ps.Report(ps.State(on=True))

    part = service_host.PowerSaverPart(tick=tick, start=_inline)
    assert part.tick_part() == service_host.PartHealth("error", "RuntimeError: store locked")
    assert part.tick_part().state == "ok", "the next tick runs: one that raised never sticks"


@pytest.mark.parametrize(
    ("report", "state", "detail"),
    [
        (ps.Report(ps.State(), skipped="off"), "off", "power saver is off"),
        (ps.Report(ps.State(on=True), ("lowered 3 new process(es)",)), "ok", None),
        (ps.Report(ps.State(on=True, problem="ps could not be read")), "error", None),
        (
            ps.Report(ps.State(paused=(ps.Paused("a", "p", "coder-1", datetime.now(UTC)),))),
            "error",
            None,
        ),
        (ps.Report(ps.State(), skipped="another rlx enforces power saver"), "ok", None),
        (
            ps.Report(ps.State(kept_low={5: datetime.now(UTC)}), ("tried again",)),
            "off",
            f"tried again; rlx not measured; {ps.kept_low_said(1)}; {ps.retry_said()}",
        ),
    ],
)
def test_the_parts_health_says_what_the_tick_did(
    report: ps.Report, state: str, detail: str | None
) -> None:
    health = service_host.PowerSaverPart(tick=lambda: report, start=_inline).tick_part()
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
    for on in ("1", '"yes"', '"on"'):
        config.write_text(f"[power_saver]\nenabled = {on}\n", encoding="utf-8")
        assert tray.power_saver_on(config) is True, f"on as the engine reads {on}"
        assert load_config(config).power_saver.enabled is True
    config.write_text('[power_saver]\nenabled = "maybe"\n', encoding="utf-8")
    assert tray.power_saver_on(config) is None, "a value the config refuses: no item"
    assert tray.power_saver_on(tmp_path / "missing.toml") is False
