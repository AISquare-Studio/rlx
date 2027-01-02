"""The things rlx does by itself can each be turned off: three since 0.10.6 (KG1), one since 0.10.8.

``[fleet] revive_killed`` (``services.revive``), ``continue_after_outage``
(``services.net_back``), ``kill_guard`` (``core.kill_guard``) and ``close_teach_auto_mode``
(``services.teach_auto_mode``; its own tests). On by default, and so for a
config that says nothing of them. Off, rlx does none of it, and what it leaves undone is said as
the person's at once: no row promises what rlx will not do. (A role still tells its agent to stop
processes by PID.) Only the owner turns the kill guard off.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import harness, kill_guard, netcheck, paths
from aisquare.core.agent_adapters.claude_code import KILL_GUARD_WITHHELD
from aisquare.core.config import (
    FLEET_DENY_TOOLS,
    AppConfig,
    FleetSettings,
    load_config,
    save_config,
)
from aisquare.core.orchestrator import FLEET_AGENT_ENV_VAR
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import needs, net_back, revive, service_host
from aisquare.services import settings as settings_service
from aisquare.services import team as team_service
from tests import test_nr1_net_back as net_suite
from tests import test_revive as revive_suite
from tests.test_fleet_auto_admission import NOW, Machine
from tests.test_fleet_service import FakeTmux
from tests.test_kill_guard import _denied_in, _settings_of
from tests.test_kimi_fleet import _launch, launched
from tests.test_nr1_net_back import Counting, Panes, _agent, _fails, _mark, _read, _record, _row
from tests.test_one_priority_order_across_agents import _claude, _usage
from tests.test_revive import _at, _kill, _live_labels, _statuses, _transcribed

__all__ = ["launched"]  # a fixture, by name

tmux = revive_suite.tmux
claude_on_path = revive_suite.claude_on_path
repo = revive_suite.repo
project = revive_suite.project
machine = revive_suite.machine
nudges = revive_suite.nudges
now = revive_suite.now
board = net_suite.board
clock = net_suite.clock

SWITCHES = ["revive_killed", "continue_after_outage", "kill_guard", "close_teach_auto_mode"]


def _turn(key: str, on: bool) -> None:
    config = load_config()
    setattr(config.fleet, key, on)
    save_config(config)


def _run(*argv: str) -> Any:
    return CliRunner().invoke(app, list(argv))


# --- the config ---------------------------------------------------------------------------------


@pytest.mark.parametrize("key", SWITCHES)
def test_each_is_on_until_the_person_turns_it_off(key: str) -> None:
    assert getattr(FleetSettings(), key) is True
    said = _run("config", "set", f"fleet.{key}", "false")
    assert said.exit_code == 0, said.output
    assert getattr(load_config().fleet, key) is False
    assert [getattr(load_config().fleet, other) for other in SWITCHES if other != key] == [True] * 3
    back = _run("config", "unset", f"fleet.{key}")
    assert back.exit_code == 0 and getattr(load_config().fleet, key) is True


@pytest.mark.parametrize(
    "file",
    [
        "",
        "config_version = 3\n",
        "config_version = 3\n[fleet]\nauto_stop_finished = false\ndeny_tools = []\n",
        'config_version = 1\n[fleet]\nmax_agents_total = 4\n[ui]\nicons = "backslash"\n',
    ],
)
def test_an_older_config_that_says_nothing_of_them_reads_as_on(file: str) -> None:
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text(file, encoding="utf-8")
    fleet = load_config().fleet
    assert [getattr(fleet, key) for key in SWITCHES] == [True] * 4
    assert not (revive._revives_are_off() or net_back._outages_are_off())


def test_a_config_that_cannot_be_read_turns_nothing_off() -> None:
    paths.config_path().parent.mkdir(parents=True, exist_ok=True)
    paths.config_path().write_text("[fleet\nkill_guard = false", encoding="utf-8")
    assert not (revive._revives_are_off() or net_back._outages_are_off())
    assert fleet_service.settings().kill_guard is True


def test_turned_off_they_are_plain_lines_an_older_build_passes_over() -> None:
    """0.10.5 knows none of the four. It ignores a key it does not know and keeps it at a save
    (``config._keep_unknown``, its own tests), so the file must hold no more than that: the
    version it had, and each a plain value in a table 0.10.5 has."""
    version = _file_after_a_save().get("config_version")
    for key in SWITCHES:
        assert _run("config", "set", f"fleet.{key}", "false").exit_code == 0
    file = tomllib.loads(paths.config_path().read_text(encoding="utf-8"))
    assert file["config_version"] == version
    assert {key: file["fleet"][key] for key in SWITCHES} == dict.fromkeys(SWITCHES, False)
    assert set(file) == {"config_version", "fleet"} and set(file["fleet"]) == {*SWITCHES, "roles"}


def _file_after_a_save() -> dict[str, Any]:
    save_config(AppConfig())
    return tomllib.loads(paths.config_path().read_text(encoding="utf-8"))


@pytest.mark.parametrize("key", SWITCHES)
def test_turning_one_off_says_in_one_plain_line_what_that_means(key: str) -> None:
    line = settings_service.TURNED_OFF[f"fleet.{key}"]
    assert line.endswith(".") and line.count(". ") == 0 and "\n" not in line and "_" not in line
    said = " ".join(_run("config", "set", f"fleet.{key}", "false").output.split())
    assert line in said
    assert line not in " ".join(_run("config", "set", f"fleet.{key}", "true").output.split())
    assert set(settings_service.TURNED_OFF) == {f"fleet.{each}" for each in SWITCHES}


@pytest.mark.parametrize("back", [("set", "true"), ("unset",)])
@pytest.mark.parametrize("key", SWITCHES)
def test_the_guard_back_on_says_who_gets_it_when(key: str, back: tuple[str, ...]) -> None:
    """An agent started while it was off runs without it until it restarts; the other two
    switches reach every agent at once."""
    line = "Agents already running without it get it when they restart."
    off = _run("config", "set", f"fleet.{key}", "false")
    on = _run("config", back[0], f"fleet.{key}", *back[1:])
    assert on.exit_code == 0, on.output
    assert (line in " ".join(on.output.split())) is (key == "kill_guard")
    assert line not in " ".join(off.output.split())
    _run("config", "set", f"fleet.{key}", "false")
    machine = _run("--json", "config", back[0], f"fleet.{key}", *back[1:])
    assert machine.exit_code == 0 and line not in machine.output


# --- the kill guard -----------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["coder", "manager", "reviewer", "tester2", "agent"])
def test_off_a_launch_carries_neither_layer_and_every_other_denial(role: str) -> None:
    on = harness.tool_policy(role, binary="claude", args=[], fleet=FleetSettings())
    off = harness.tool_policy(role, binary="claude", args=[], fleet=FleetSettings(kill_guard=False))
    rules = set(kill_guard.DENY_RULES)
    assert rules <= set(on.denied) and set(off.denied) == set(on.denied) - rules
    assert set(FLEET_DENY_TOOLS) <= set(_denied_in(off.args))
    assert "kill_guard" in json.dumps(_settings_of(on.args))
    kept = _settings_of(off.args) if "--settings" in off.args else {}
    given = _settings_of(on.args)
    assert kept == {key: value for key, value in given.items() if key != "hooks"}
    assert ("--settings" in off.args) == bool(kept), "no empty settings are handed over"


def test_off_an_operators_own_settings_get_no_note_of_a_guard_withheld() -> None:
    args = ["--settings", "{}"]
    on = harness.tool_policy("coder", binary="claude", args=args, fleet=FleetSettings())
    fleet = FleetSettings(kill_guard=False)
    off = harness.tool_policy("coder", binary="claude", args=args, fleet=fleet)
    assert KILL_GUARD_WITHHELD in on.notes and KILL_GUARD_WITHHELD not in off.notes


def test_a_rule_the_operator_denies_themselves_stays_with_the_guard_off() -> None:
    fleet = FleetSettings(kill_guard=False, deny_tools=["Bash(pkill:*)"])
    assert "Bash(pkill:*)" in harness.denied_for("coder", fleet)[0]


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_the_next_agent_to_start_goes_by_the_switch(
    on: bool, launched: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``rlx launch``, as a fleet pane runs it: the switch as the file has it then."""
    _turn("kill_guard", on)
    account = _claude("one@example.com")
    _usage(monkeypatch, {account.slot: 10.0})
    result = _launch(account)
    assert result.exit_code == 0, result.output
    argv = launched.call_args.args[1]
    assert ("aisquare.core.kill_guard" in " ".join(argv)) is on
    assert (set(kill_guard.DENY_RULES) <= set(_denied_in(argv))) is on


@pytest.mark.parametrize("verb", [["set", "false"], ["set", "true"], ["unset"]])
def test_an_agent_cannot_change_its_guards_switch(
    verb: Sequence[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _turn("kill_guard", False)
    before = paths.config_path().read_bytes()
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    said = _run("--json", "config", verb[0], "fleet.kill_guard", *verb[1:])
    assert said.exit_code == 1, said.output
    refused = json.loads(said.stdout)
    assert refused["error"] == "owner_only"
    assert "the kill guard is the owner's switch, and only the owner" in refused["detail"]
    assert "power saver" not in refused["detail"]
    assert paths.config_path().read_bytes() == before, "nothing is written"
    monkeypatch.delenv(FLEET_AGENT_ENV_VAR)
    assert _run("config", verb[0], "fleet.kill_guard", *verb[1:]).exit_code == 0, "the control"


@pytest.mark.parametrize(
    "command",
    [
        "rlx config set fleet.kill_guard false",
        "aisquare --json config set fleet.kill_guard false",
        "rlx config unset fleet.kill_guard",
        "env -u AISQUARE_FLEET_AGENT rlx config set fleet.kill_guard false",
        "env -i HOME=$HOME /opt/bin/rlx config set fleet.kill_guard false",
        "bash -c 'unset AISQUARE_FLEET_AGENT; rlx config set fleet.kill_guard false'",
        "K=fleet.kill_guard; rlx config set $K false",
        "rlx --profile p config --json set fleet.kill_guard false",
        "rlx fleet gate -- rlx config set fleet.kill_guard false",
    ],
)
def test_a_running_agents_guard_refuses_a_command_that_turns_it(command: str) -> None:
    said = kill_guard.refusal(command)
    assert said is not None and "only the owner sets it" in said
    assert said.endswith(kill_guard.SAFE_WAY)


_LONG = " ".join(map(str, range(17)))


@pytest.mark.parametrize(
    "command",
    [
        "rlx config get fleet.kill_guard",
        "rlx config list",
        "rlx config set fleet.revive_killed false",
        "rlx note 'the owner may run: config set fleet.kill_guard false'",
        "grep -rn fleet.kill_guard src",
        "rlx config set display.name fleet.kill_guard",
        # no word of another command is filled in: these two have 289 ways, more than are read
        f'for a in {_LONG}; do for b in {_LONG}; do rlx note "cell $a-$b"; done; done',
        f"for a in {_LONG}; do for b in {_LONG}; do rlx config get $a.$b; done; done",
    ],
)
def test_reading_the_switch_or_naming_it_is_no_change(command: str) -> None:
    assert kill_guard.refusal(command) is None


def test_a_reset_from_an_agent_only_puts_the_guard_back_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _turn("kill_guard", False)
    monkeypatch.setenv(FLEET_AGENT_ENV_VAR, "agt_an_agent")
    assert _run("config", "reset", "--yes").exit_code == 0
    assert load_config().fleet.kill_guard is True


def test_an_agent_that_runs_keeps_its_guard_when_the_switch_is_turned(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Its hook is in its launch's own arguments, and reads no setting."""
    _turn("kill_guard", False)
    assert kill_guard.main(stdin=json.dumps({"tool_input": {"command": "pkill x"}})) == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_the_switch_has_one_name() -> None:
    assert settings_service.KILL_GUARD == kill_guard.SWITCH


# --- bringing back killed agents ----------------------------------------------------------------


def test_off_a_killed_agent_stays_down_and_is_the_persons_at_once(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _turn("revive_killed", False)
    _kill(tmux, project, agent)
    started = len(tmux.spawned)

    (status,) = _statuses(project).values()
    assert status.state == "exited" and not status.reviving
    assert needs.agent_need(status) == needs.CRASHED, "no wait for what will not come"

    for seconds in (5, 20, 60, 300):
        look = _at(now, NOW + timedelta(seconds=seconds))
        assert look.held == revive.OFF and look.revived == []
        assert not revive.worth_a_look(now[0]), "the app starts no look either"
        assert revive.service_look().held == revive.OFF
    assert len(tmux.spawned) == started and _live_labels(project) == []

    _turn("revive_killed", True)
    assert _at(now, NOW + timedelta(seconds=310)).back == 1, "on again, it comes back"
    assert _live_labels(project) == [agent.label]


def test_off_the_persons_own_restart_still_works(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agent = _transcribed(project, tmp_path)
    _turn("revive_killed", False)
    _kill(tmux, project, agent)
    fleet_service.restart(project, agent.label)
    assert _live_labels(project) == [agent.label]


def test_a_batch_under_way_stops_where_it_is_turned_off(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    machine: Machine,
    now: list[datetime],
    tmp_path: Path,
) -> None:
    agents = [_transcribed(project, tmp_path) for _ in range(2)]
    _kill(tmux, project, *agents)
    now[0] = NOW + timedelta(seconds=20)

    def restart(*args: Any, **kwargs: Any) -> Any:
        receipt = fleet_service.restart(*args, **kwargs)
        _turn("revive_killed", False)
        return receipt

    look = revive.look_for_killed(now=now[0], restart=restart)
    assert (look.back, look.held) == (1, revive.OFF)
    assert len(_live_labels(project)) == 1


def test_the_service_says_which_of_the_two_is_off() -> None:
    part = service_host.RevivePart()
    _turn("revive_killed", False)
    part.tick_part()
    part.stop_part()  # waits for the look
    health = part.tick_part()
    part.stop_part()
    assert (health.state, health.detail) == ("off", "bringing killed agents back is off")

    _turn("continue_after_outage", False)
    net = service_host.NetPart(start=lambda run: run())
    health = net.tick_part()
    assert (health.state, health.detail) == (
        "off",
        "continuing agents after a network outage is off",
    )
    assert health.extra["dns"] is None


# --- continuing after an outage -----------------------------------------------------------------


def _need_of(session: str) -> str | None:
    """The need of ``session``'s agent, its turn failed on the network, as the listing has it."""
    from aisquare.models import FleetAgentStatus

    waits = FleetAgentStatus(agent=_row(session), state="waiting")
    return needs.agent_need(fleet_service._with_net(waits, net_suite.NETWORK_FAILURES[0], _read()))


def test_off_nothing_is_checked_or_typed_and_the_turn_is_the_persons_at_once(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    _turn("continue_after_outage", False)
    session = _agent(board, 1)
    _fails(session)
    check = Counting(netcheck.OFFLINE, netcheck.OK)
    for _ in range(10):
        ticked = net_back.tick_net_back(check=check)
        assert ticked.off and ticked.told == []
        clock[0] += timedelta(seconds=31)
    assert check.calls == 0 and panes.typed == [] and _record() is None
    assert _need_of(session) == needs.FAILED, "its turn failed: open it to retry"

    _turn("continue_after_outage", True)
    net_back.tick_net_back(check=check)
    assert _need_of(session) is None, "on again: it waits for the network, and rlx follows it"
    clock[0] += timedelta(seconds=31)
    assert net_back.tick_net_back(check=check).told == ["coder-1"]


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_off_a_turn_that_timed_out_starts_no_check_either(
    on: bool, board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook's own look at the network as a turn times out (``net_back.found_down``)."""
    check = Counting(netcheck.OFFLINE)
    monkeypatch.setattr(net_back, "_check_host", check)
    _turn("continue_after_outage", on)
    session = _agent(board, 1)
    _fails(session, *net_suite.TIMED_OUT)
    line = net_suite._lines(board)[-1][1]
    assert check.calls == (1 if on else 0)
    assert (netcheck.FOUND_DOWN in line) is on and (_mark(session) is not None) is on
    if not on:
        assert _need_of(session) == needs.FAILED, "the person's, as any other failure"


def test_turned_off_during_an_outage_the_outage_ends_and_nothing_is_typed(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    net_back.tick_net_back(check=Counting(netcheck.OFFLINE))
    record = _record()
    assert record is not None and record.open and _need_of(session) is None

    _turn("continue_after_outage", False)
    assert _need_of(session) == needs.FAILED, "at once, before any tick"
    clock[0] += timedelta(seconds=31)
    check = Counting(netcheck.OK)
    net_back.tick_net_back(check=check)
    record = _record()
    assert record is not None and not record.open and not record.stale
    assert check.calls == 0 and panes.typed == []


def test_turned_off_between_two_agents_the_second_is_not_typed_into(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in (1, 2):
        _fails(_agent(board, number))
    clock[0] += timedelta(seconds=1)
    typed: list[str] = []

    def pick_up(one: net_back.Waiting) -> bool:
        typed.append(one.agent.label)
        _turn("continue_after_outage", False)
        return True

    net_back.tick_net_back(check=Counting(netcheck.OK), pick_up=pick_up)
    assert len(typed) == 1


def test_a_continue_left_in_a_box_when_it_is_turned_off_is_the_persons(
    board: str, clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row says to press Enter on it, until they do or clear the box; rlx presses nothing.
    One a ticker may still be typing is left to it."""
    panes = Panes(monkeypatch)
    session = _agent(board, 1)
    _fails(session)
    mark = _mark(session)
    assert mark is not None
    left = team_service.NetWait(mark.seq, 1, 1, 1, True, taken_at=clock[0])
    with store_session() as store:
        store.set_meta(team_service.NET_WAIT + session, left.dumps())
    _turn("continue_after_outage", False)
    assert net_back.row_net(_row(session), _read())[0] == netcheck.UNSENT
    panes.boxes["coder-1"] = ""
    net_back.tick_net_back(check=Counting(netcheck.OK))
    assert _mark(session) == left, "its typer's, meanwhile"
    clock[0] += timedelta(seconds=net_back.TYPING_SECONDS)
    net_back.tick_net_back(check=Counting(netcheck.OK))
    found = _mark(session)
    assert found is not None and not found.boxed and panes.typed == []
    assert net_back.row_net(_row(session), _read()) == (None, None)
