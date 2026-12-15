"""#88, review 1: what the two hosts may never do to each other's agents.

Nothing live is ever ended by the cleanup of the host the setting does not name, whatever
starts there while it looks. An agent on rlxd reaches every reader and writer with its own
handle, never an empty pane id. A replacement asks its agent's own host before anything stops,
and never the other's rules. A setting that cannot be read starts and ends nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Select
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import login_session, paths, responsible
from aisquare.core import tmux as tmux_core
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError, TmuxPartlyTyped, TmuxServer, TmuxTimedOut
from aisquare.models import CheckStatus, FleetAgent, ProjectInfo
from aisquare.services import (
    autostop,
    diagnostics,
    fleet_top,
    home_migration,
    lifecycle,
    remote_server,
    rlxd_host,
    upgrade_daemons,
)
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks as hooks_service
from aisquare.services.captain import actions as captain_actions
from aisquare.services.rlxd_host import RlxdUnreachable
from tests import captain_screens
from tests.test_fleet_host_choice import (  # noqa: F401 - fixtures, by name
    FakeRlxd,
    _spawn_coder,
    fake_rlxd,
)
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    _settings,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.ui_workers import settle_workers


@pytest.fixture
def on_rlxd(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> FleetAgent:
    """A live coder on rlxd, under a setting that names rlxd."""
    _settings(monkeypatch, host="rlxd")
    return _spawn_coder(project)


def _broken_config() -> None:
    path = paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[fleet\nhost = "rlxd"\n', encoding="utf-8")


def _live(info: ProjectInfo) -> list[FleetAgent]:
    with store_session() as store:
        return store.fleet_agents(info.id, live_only=True)


# --- 1: the cleanup never ends anything live ---------------------------------------------


def test_an_agent_that_starts_on_tmux_while_the_cleanup_looks_keeps_its_pane(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A restart on the agent's own host, in another rlx, right after the cleanup counted no
    live pane: its window is in the session the cleanup was about to end."""
    _settings(monkeypatch, host="tmux")
    first = _spawn_coder(project)
    tmux.die(first.pane_id, 0)
    looked = tmux.live_panes_or_raise
    started: list[FleetAgent] = []

    def look_then_start() -> dict[str, set[str]]:
        found = looked()
        if not started:
            started.append(fleet_service.spawn(project, "coder", worktree=False).agent)
        return found

    monkeypatch.setattr(tmux, "live_panes_or_raise", look_then_start)
    monkeypatch.setattr(fleet_service, "_WIND_DOWN_SECONDS", 0.0)
    config = fleet_service.settings().model_copy(update={"host": "rlxd"})

    wound = fleet_service.wind_down_other_host(config)

    assert started, "nothing raced the cleanup"
    assert started[0].pane_id in set().union(*looked().values())
    assert tmux.running and not tmux.server_killed and started[0].pane_id not in tmux.killed
    assert (wound.stopped, wound.kept) == (False, "the tmux server asq is in use again")


@pytest.mark.parametrize("landed", [False, True], ids=["tmux says it is gone", "no answer"])
def test_a_spawn_whose_session_the_cleanup_just_ended_opens_one_of_its_own(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    landed: bool,
) -> None:
    """The session held only an ended agent's dead pane, and went with it between the spawn's
    look and its window. Where tmux gives no answer the window may be there: no second one."""
    _settings(monkeypatch, host="tmux")
    tmux.die(_spawn_coder(project).pane_id, 0)
    found = fleet_service._session_to_join
    joined: list[object] = []

    def then_gone(*asked: Any) -> object:
        joined.append(found(*asked))
        tmux.kill_dead_panes()
        return joined[-1]

    monkeypatch.setattr(fleet_service, "_session_to_join", then_gone)
    opened = len(tmux.spawned)
    if landed:
        tries: list[str] = []

        def silent(session: str, **window: Any) -> None:
            tries.append(session)
            raise TmuxTimedOut("tmux did not answer within 30s")

        monkeypatch.setattr(tmux, "spawn_window", silent)
        with pytest.raises(fleet_service.FleetError, match="did not answer"):
            _spawn_coder(project)
        assert len(tries) == 1
        return
    agent = _spawn_coder(project)
    assert joined[0] is not None, "it had a session to join"
    assert len(tmux.spawned) == opened + 1
    assert agent.pane_id in set().union(*tmux.live_panes_or_raise().values())


@pytest.fixture
def private_tmux() -> Iterator[TmuxServer]:
    """A real tmux on a private socket, under the suite's private ``TMUX_TMPDIR``."""
    if shutil.which("tmux") is None:
        pytest.skip("tmux is not installed")
    server = TmuxServer(f"wind-{os.getpid()}")
    try:
        yield server
    finally:
        with contextlib.suppress(TmuxError):
            server.kill_server()


def _until(holds: Callable[[], bool], seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while not holds():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def test_real_tmux_ends_by_itself_once_its_dead_panes_are_removed(
    private_tmux: TmuxServer,
) -> None:
    """The cleanup's two steps on a real server: a dead pane goes and a live one stays, with the
    server; once the live one has ended too, the same two steps leave no server."""
    size: dict[str, Any] = {"cwd": Path("/tmp"), "width": 80, "height": 24}
    dead = private_tmux.spawn_window("one", name="d", command=["sleep", "300"], **size)
    private_tmux.run("set-option", "-g", "remain-on-exit", "on")
    live = private_tmux.spawn_window("two", name="l", command=["sleep", "300"], **size)
    pid = private_tmux.pane_pid(dead.pane_id)
    assert pid is not None
    os.kill(pid, 9)

    def ended(pane_id: str) -> bool:
        facts = private_tmux.pane_facts(pane_id)
        return facts is not None and facts.dead

    assert _until(lambda: ended(dead.pane_id)), "its pane was not kept dead"

    private_tmux.kill_dead_panes()
    private_tmux.end_when_empty()

    assert list(private_tmux.live_panes_or_raise().values()) == [{live.pane_id}]
    assert private_tmux.list_sessions() == ["two"], "a session goes with its last pane"

    pid = private_tmux.pane_pid(live.pane_id)
    assert pid is not None
    os.kill(pid, 9)
    assert _until(lambda: ended(live.pane_id))
    private_tmux.kill_dead_panes()
    private_tmux.end_when_empty()
    assert _until(private_tmux.server_absent), "an empty server ends by itself"


def test_real_tmux_finds_a_pane_dead_itself_as_it_kills_it(
    private_tmux: TmuxServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list is an earlier answer: a pane it calls dead, and tmux finds live, stays."""
    live = private_tmux.spawn_window(
        "one", name="l", cwd=Path("/tmp"), command=["sleep", "300"], width=80, height=24
    )
    asked = private_tmux.run

    def stale(*args: str) -> str:
        out = asked(*args)
        return f"{live.pane_id}{tmux_core._SEP}1\n" if args[0] == "list-panes" else out

    monkeypatch.setattr(private_tmux, "run", stale)
    private_tmux.kill_dead_panes()
    facts = private_tmux.pane_facts(live.pane_id)
    assert facts is not None and not facts.dead


def test_the_cleanup_of_rlxd_is_one_question_rlxd_itself_decides(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No look and then a stop: a PTY could start in between."""
    _settings(monkeypatch, host="tmux")
    assert fleet_service.wind_down_other_host().stopped
    assert fake_rlxd.asked == ["stop_if_idle"]


def test_a_spawn_rlxd_refused_as_it_was_stopping_starts_it_again(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another rlx's cleanup stopped the empty rlxd between this spawn's start of it and its
    PTY: rlxd says ``stopping``, with nothing started, and the spawn goes on."""
    _settings(monkeypatch, host="rlxd")
    monkeypatch.setattr(fleet_service, "_sleep", lambda seconds: None)
    answered = fake_rlxd.call
    refusals: list[str] = []

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "pty.spawn" and not refusals:
            refusals.append(method)
            fake_rlxd.running = False
            raise RlxdUnreachable("stopping: rlxd is stopping")
        return answered(method, params)

    monkeypatch.setattr(rlxd_host, "_call_rlxd", call)

    agent = _spawn_coder(project)

    assert refusals and fake_rlxd.serves == 1
    assert [pty["pty_id"] for pty in fake_rlxd.spawned] == [agent.pty_id], "one PTY, not two"
    assert fake_rlxd.spawned[0]["env"]["PATH"] == os.environ["PATH"]
    assert tmux.spawned == []


def test_a_spawn_that_failed_any_other_way_is_not_tried_again(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timeout may have started one: a second would be a second agent."""
    _settings(monkeypatch, host="rlxd")
    answered = fake_rlxd.call
    tries: list[str] = []

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method == "pty.spawn":
            tries.append(method)
            raise rlxd_host.RlxdTimedOut("unreachable: rlxd call pty.spawn -: timed out")
        return answered(method, params)

    monkeypatch.setattr(rlxd_host, "_call_rlxd", call)
    with pytest.raises(fleet_service.FleetError):
        _spawn_coder(project)
    assert tries == ["pty.spawn"]


# --- 2: every reader and writer gets an agent's own handle -------------------------------


def test_every_listing_of_an_rlxd_agent_gives_its_handle_never_an_empty_pane(
    on_rlxd: FleetAgent,
    project: ProjectInfo,  # noqa: F811
) -> None:
    with store_session() as store:
        read = {
            "get_fleet_agent": store.get_fleet_agent(on_rlxd.id),
            "fleet_agents": store.fleet_agents(project.id, live_only=True)[0],
            "by_label": store.fleet_agent_by_label(project.id, on_rlxd.label, live_only=True),
        }
    [listed] = fleet_service.list_agents(project)
    read["list_agents"] = listed.agent
    read["status_of"] = fleet_service.status_of(on_rlxd).agent
    assert {name: agent and agent.pane_id for name, agent in read.items()} == dict.fromkeys(
        read, on_rlxd.pty_id
    )
    assert on_rlxd.pty_id


def test_remote_shows_and_types_into_an_agent_on_rlxd(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    assert on_rlxd.pty_id is not None
    fake_rlxd.screens[on_rlxd.pty_id] = ["its screen"]
    for history in (0, 50):
        frame = remote_server._live_panes(on_rlxd.label, project.id, history)
        rows = frame["rows"]
        assert isinstance(rows, list) and rows[0] == "its screen", history
        assert frame["agent_id"] == on_rlxd.id
    assert remote_server._pane_width(on_rlxd) == fake_rlxd.ptys[on_rlxd.pty_id]["cols"]

    sent, _ = remote_server.live_writes().handlers["send-keys"](
        {"agent": on_rlxd.label, "project": project.id, "text": "yes", "enter": True}
    )
    assert sent["sent"] is True
    assert fake_rlxd.typed[-2:] == [
        (on_rlxd.pty_id, "text", "yes"),
        (on_rlxd.pty_id, "key", "Enter"),
    ]


def test_the_hooks_autostop_and_the_captain_read_an_rlxd_agents_own_screen(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
) -> None:
    """Each is asked of an idle prompt, which each must see: handed an empty pane id they read
    no screen, so a hand-over, a stop and the captain never came to such an agent."""
    assert on_rlxd.pty_id is not None
    fake_rlxd.ptys[on_rlxd.pty_id]["rows"] = len(captain_screens.REAL_IDLE)
    fake_rlxd.screens[on_rlxd.pty_id] = list(captain_screens.REAL_IDLE)

    assert hooks_service._pane_shows(on_rlxd) == "idle"
    assert autostop.pane_refusal(on_rlxd) is None
    tail = captain_actions._pane_tail(on_rlxd, 60)
    assert any(captain_screens.MARK in row for row in tail)


def test_fleet_top_roots_an_rlxd_agent_at_its_ptys_process(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    assert on_rlxd.pty_id is not None
    roots = fleet_top.agent_roots(_live(project))
    assert fake_rlxd.ptys[on_rlxd.pty_id]["pid"] in {pid for pid in _ints(roots)}


def _ints(value: object) -> Iterator[int]:
    """Every int anywhere in ``value``: the roots' shape is fleet_top's own."""
    if isinstance(value, bool):
        return
    if isinstance(value, int):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _ints(key)
            yield from _ints(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from _ints(item)
    elif hasattr(value, "__dict__"):
        yield from _ints(vars(value))


# --- 3: a replacement asks its agent's own host, before anything stops -------------------


def _moves(project_: ProjectInfo, label: str) -> dict[str, Callable[[], object]]:
    return {
        "switch": lambda: fleet_service.switch(project_, label, to="2"),
        "restart": lambda: fleet_service.restart(project_, label),
    }


@pytest.fixture
def two_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_fleet_service import _two_slots_with_usage

    _two_slots_with_usage(monkeypatch, work=10, personal=10)


@pytest.mark.parametrize("move", ["switch", "restart"])
def test_a_replacement_on_an_unusable_rlxd_leaves_the_agent_running(
    two_accounts: None,
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    move: str,
) -> None:
    """Its rlxd is there and answers no more as installed (taken away by an upgrade that
    failed): refused naming the agent, before a key is typed at it."""
    fake_rlxd.installed = False
    typed = list(fake_rlxd.typed)

    with pytest.raises(fleet_service.HostUnavailable) as refused:
        _moves(project, on_rlxd.label)[move]()

    assert refused.value.ref == on_rlxd.label, "pin (e)"
    assert fake_rlxd.killed == [] and fake_rlxd.typed == typed
    assert [agent.id for agent in _live(project)] == [on_rlxd.id]


@pytest.mark.parametrize("move", ["switch", "restart"])
def test_tmuxs_ssh_rule_is_never_asked_for_a_replacement_on_rlxd(
    two_accounts: None,
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    move: str,
) -> None:
    """From SSH with no tmux server up, an agent whose own rlxd runs was refused for the tmux
    server its replacement would never use."""
    monkeypatch.setattr(login_session, "remote_session", lambda: True)
    monkeypatch.setattr(fleet_service, "_keychain_login", lambda agent: True)
    monkeypatch.setattr(
        fleet_service,
        "_refuse_a_server_start_from_ssh",
        lambda *asked: pytest.fail("tmux's rule, asked for an agent on rlxd"),
    )
    if move == "restart":
        fleet_service.stop(project, on_rlxd.label, force=True)
    _moves(project, on_rlxd.label)[move]()
    [now] = _live(project)
    assert now.host == "rlxd" and now.id != on_rlxd.id


def test_rlxds_own_ssh_rule_refuses_a_start_whose_agent_could_not_log_in(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, host="rlxd")
    monkeypatch.setattr(login_session, "remote_session", lambda: True)
    monkeypatch.setattr(fleet_service, "_keychain_login", lambda agent: True)
    fake_rlxd.running = False

    with pytest.raises(fleet_service.FleetError) as refused:
        _spawn_coder(project)

    assert fleet_service.SSH_START_REFUSAL in str(refused.value)
    assert "No rlxd runs yet" in str(refused.value)
    assert fake_rlxd.serves == 0 and fake_rlxd.spawned == [] and tmux.spawned == []

    fake_rlxd.running = True  # one the Mac started is used from SSH as ever
    assert _spawn_coder(project).host == "rlxd"


def test_an_rlxd_started_over_ssh_is_given_no_agent_whose_login_is_in_the_keychain(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Started from SSH for an agent whose login is a file, and marked; then, at the Mac, an
    agent whose login is in the Keychain is told why it can't start there. The next rlxd, with
    another pid, is not the one marked."""
    _settings(monkeypatch, host="rlxd")
    keychain = False
    monkeypatch.setattr(login_session, "remote_session", lambda: not keychain)
    monkeypatch.setattr(fleet_service, "_keychain_login", lambda agent: keychain)
    fake_rlxd.running = False
    _spawn_coder(project)
    assert fake_rlxd.serves == 1 and rlxd_host.marked_over_ssh()

    keychain = True
    with pytest.raises(fleet_service.FleetError, match="rlxd was started from an SSH login"):
        _spawn_coder(project)
    assert len(fake_rlxd.spawned) == 1

    fake_rlxd.running = False
    _spawn_coder(project)
    assert fake_rlxd.serves == 2 and not rlxd_host.marked_over_ssh()


def test_a_switch_onto_an_rlxd_started_over_ssh_before_is_refused_before_the_stop(
    two_accounts: None,
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its replacement could not log in there, and the window's own refusal comes only after
    the agent was stopped."""
    rlxd_host.mark_over_ssh()
    monkeypatch.setattr(fleet_service, "_keychain_login", lambda agent: True)
    typed = list(fake_rlxd.typed)
    with pytest.raises(fleet_service.FleetError, match="rlxd was started from an SSH login"):
        fleet_service.switch(project, on_rlxd.label, to="2")
    assert fake_rlxd.killed == [] and fake_rlxd.typed == typed
    assert [agent.id for agent in _live(project)] == [on_rlxd.id]


# --- 4: a setting that cannot be read ----------------------------------------------------


def test_an_unreadable_config_starts_no_agent_on_the_default_host(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    runner: CliRunner,
) -> None:
    _broken_config()
    result = runner.invoke(app, ["--json", "fleet", "spawn", "coder", "-P", project.id])
    assert result.exit_code != 0
    said = json.loads(result.output.strip().splitlines()[-1])
    assert (said["error"], said["ref"]) == ("host_unavailable", "fleet.host"), said
    assert "config.toml" in said["hint"]
    assert tmux.spawned == [] and fake_rlxd.spawned == [], "started where no one chose"


def test_an_unreadable_config_ends_neither_host(
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The defaults say tmux, so an idle rlxd read as the unused host, chosen or not."""
    agent = _spawn_coder(project)
    tmux.die(agent.pane_id, 0)
    _broken_config()
    wound = fleet_service.wind_down_other_host()
    assert not wound.stopped and wound.kept is not None and "config.toml" in wound.kept
    assert fake_rlxd.asked == [] and tmux.sessions and not tmux.server_killed
    assert fleet_service.other_host_kept() is None


def test_a_restart_needs_no_setting_so_an_unreadable_one_does_not_stop_it(
    on_rlxd: FleetAgent,
    project: ProjectInfo,  # noqa: F811
) -> None:
    fleet_service.stop(project, on_rlxd.label, force=True)
    _broken_config()
    assert fleet_service.restart(project, on_rlxd.label).started.host == "rlxd"


# --- 5: an rlxd that is slow to start ----------------------------------------------------


def test_rlx_waits_longer_than_rlxds_own_start_may_take() -> None:
    """``serve --detach`` may take 15 s to have the home's lock and 35 s to answer."""
    assert rlxd_host.SERVE_SECONDS > 15 + 35


def test_an_rlxd_that_is_up_after_its_start_failed_is_used(
    fake_rlxd: FakeRlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_rlxd.running = False

    def slow() -> None:
        fake_rlxd.running = True  # up as the starter gave up on it
        raise RlxdUnreachable("rlxd did not start (unreachable: timed out)")

    monkeypatch.setattr(rlxd_host, "_serve_detached", slow)
    assert rlxd_host.ensure_running(hint="") is False, "not one this started"


def test_an_rlxd_that_is_stopping_is_waited_out_then_started(
    fake_rlxd: FakeRlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_rlxd.running = False
    holds = 3

    def serve() -> None:
        nonlocal holds
        if holds:
            holds -= 1
            raise RlxdUnreachable("already_running: an rlxd already runs for this home")
        fake_rlxd.serve()

    monkeypatch.setattr(rlxd_host, "_serve_detached", serve)
    assert rlxd_host.ensure_running(hint="") is True
    assert (holds, fake_rlxd.serves) == (0, 1)


# --- 6: what is typed, and what "absent" means -------------------------------------------


def test_what_an_agent_is_typed_is_on_rlxds_stdin_never_its_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran: list[tuple[list[str], str | None]] = []

    def run(argv: list[str], **given: Any) -> subprocess.CompletedProcess[str]:
        ran.append((argv, given.get("input")))
        return subprocess.CompletedProcess(argv, 0, '{"ok": true, "data": {}}', "")

    monkeypatch.setattr(subprocess, "run", run)
    rlxd = upgrade_daemons.Rlxd(("rlxd",))
    monkeypatch.setattr(upgrade_daemons, "find_rlxd", lambda *asked: rlxd)

    rlxd_host.RlxdHost("rlxd/pty").paste("a" * 32, "the owner's secret")

    [(argv, given)] = ran
    assert argv == ["rlxd", "call", "pty.write", "-"]
    assert given is not None and json.loads(given)["paste"] == "the owner's secret"


def test_a_long_text_is_typed_whole_in_pieces_rlxd_takes() -> None:
    written: list[str] = []

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        written.append(params["text"])
        return {}

    text = "é€😀x" * 60_000  # 600 kB, its characters of one to four bytes
    rlxd_host.RlxdHost("rlxd/pty", call).send_literal("p", text)
    assert "".join(written) == text and len(written) > 1
    assert max(len(part.encode("utf-8")) for part in written) <= rlxd_host.WRITE_BYTES


def test_a_piece_that_fails_after_the_first_says_the_text_is_partly_typed() -> None:
    written: list[str] = []

    def call(method: str, params: dict[str, Any]) -> dict[str, Any]:
        if written:
            raise RlxdUnreachable("unknown_pty: it ended")
        written.append(params["paste"])
        return {}

    with pytest.raises(TmuxPartlyTyped):
        rlxd_host.RlxdHost("rlxd/pty", call).paste("p", "x" * (rlxd_host.WRITE_BYTES + 1))


@pytest.fixture
def wedged(on_rlxd: FleetAgent, fake_rlxd: FakeRlxd) -> FleetAgent:  # noqa: F811
    """The agent's rlxd runs, and answers no one."""
    fake_rlxd.unanswering = "unreachable: rlxd call status: timed out after 30 seconds"
    return on_rlxd


def test_a_wedged_rlxd_is_not_an_absent_one(wedged: FleetAgent) -> None:
    srv = fleet_service.server_of(wedged)
    with pytest.raises(TmuxTimedOut):
        srv.reachable()
    assert srv.server_absent() is False
    assert srv.listener() == "unasked"
    assert fleet_service.server_state(wedged)[0] == "silent"


def test_reap_server_down_leaves_the_agents_of_a_wedged_rlxd(
    wedged: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
) -> None:
    assert fleet_service.reap(project, server_down=True).lost == []
    assert [agent.id for agent in _live(project)] == [wedged.id]

    fake_rlxd.unanswering, fake_rlxd.running = None, False  # now it says none runs
    assert [a.id for a in fleet_service.reap(project, server_down=True).lost] == [wedged.id]


def test_uninstall_counts_a_running_rlxd_agent_as_running(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
) -> None:
    """Its row's socket was asked of tmux, which has none by that name: nothing ran, by it."""
    answers = dict(lifecycle._fleet_answers()[0])
    assert set(answers.values()) == {"answers"} and len(answers) == 1
    fake_rlxd.unanswering = "unreachable: timed out"
    assert set(dict(lifecycle._fleet_answers()[0]).values()) == {"unasked"}
    fake_rlxd.unanswering, fake_rlxd.running = None, False
    assert lifecycle._fleet_answers()[0] == ()


# --- 7: no signal to a pid that may be another's -----------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="tmux's")
def test_a_server_slow_to_answer_is_never_signalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its pid may have been reaped, and be another process's by then."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    ticks = iter(range(10_000))
    monkeypatch.setattr(time, "monotonic", lambda: float(next(ticks)))
    monkeypatch.setattr(responsible, "find", lambda resolve=None: None)
    monkeypatch.setattr(responsible, "spawn_disclaimed", lambda *asked, **given: 4242)
    monkeypatch.setattr(TmuxServer, "server_absent", lambda self: True)
    monkeypatch.setattr(TmuxServer, "answers", lambda self: False)
    monkeypatch.setattr(TmuxServer, "version", lambda self: (3, 7))
    monkeypatch.setattr(TmuxServer, "binary", lambda self: "/usr/bin/false")
    monkeypatch.setattr(os, "kill", lambda pid, sig: pytest.fail(f"signalled {pid} with {sig}"))
    assert TmuxServer("slow").start_disclaimed() is True


# --- 8: the TUI's Settings ----------------------------------------------------------------


def test_settings_opens_on_a_tmux_written_by_hand_on_native_windows(
    native_windows_here: None,
    fake_rlxd: FakeRlxd,  # noqa: F811
) -> None:
    """Its picker offers rlxd alone there, and a select given a value it has not raises: the
    page would not open on that file. rlxd can be picked from it, and no ``tmux`` again."""
    from aisquare.cli.ui.views import app_settings
    from tests.test_ui_app_settings import AppHost, drive

    assert app_settings.fleet_host_choices("rlxd") == [("rlxd", "rlxd")]
    path = paths.config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[fleet]\nhost = "tmux"\n', encoding="utf-8")

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[object]:
        pick = host.query_one(f"#{app_settings.FLEET_HOST}", Select)
        seen: list[object] = [pick.value]
        for chosen in ("rlxd", "tmux"):
            pick.value = chosen
            await pilot.pause()
            await settle_workers(host)
            await pilot.pause()
            seen.append(fleet_service.settings().host)
        return seen

    assert drive(scenario) == ["tmux", "rlxd", "rlxd"]


def test_changing_the_host_in_settings_ends_the_host_it_left(
    both_hosts_here: None,
    tmux: FakeTmux,  # noqa: F811
    fake_rlxd: FakeRlxd,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As ``config set fleet.host`` does: to rlxd the empty asq server goes, and back to tmux
    the empty rlxd does. Off the page's thread, as either may take seconds to answer."""
    import threading

    from aisquare.cli.ui.views import app_settings
    from tests.test_ui_app_settings import AppHost, drive

    page = threading.get_ident()
    wound: list[tuple[str, bool]] = []
    wind_down = fleet_service.wind_down_other_host

    def recorded() -> fleet_service.WoundDown:
        done = wind_down()
        wound.append((done.host, threading.get_ident() == page))
        return done

    monkeypatch.setattr(fleet_service, "wind_down_other_host", recorded)

    async def scenario(pilot: Pilot[None], host: AppHost) -> list[str]:
        pick = host.query_one(f"#{app_settings.FLEET_HOST}", Select)
        for chosen in ("rlxd", "tmux"):
            pick.value = chosen
            for _ in range(200):
                await pilot.pause()
                if wound and wound[-1][0] != chosen:
                    break
                await asyncio.sleep(0.02)
            await settle_workers(host)
            await pilot.pause()
        return [message for message, _ in host.notices]

    notices = drive(scenario)
    assert wound == [("tmux", False), ("rlxd", False)]
    assert fake_rlxd.stops == 1
    assert "rlxd ended: it ran no agent" in notices


# --- beside the review: the other places that asked tmux for an agent on rlxd ------------


def test_the_doctor_asks_rlxd_about_its_agents(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
) -> None:
    check = diagnostics._check_fleet()
    assert check.status is CheckStatus.ok, check
    assert "1 live agent(s): 1 on rlxd" in check.detail

    fake_rlxd.running = False
    check = diagnostics._check_fleet()
    assert check.status is CheckStatus.warn and "rlxd is not running" in check.detail

    fake_rlxd.unanswering = "unreachable: timed out"
    check = diagnostics._check_fleet()
    assert check.status is CheckStatus.warn
    assert "rlxd does not answer, and may still run them" in check.detail


def test_the_homes_move_looks_for_an_rlxd_agent_on_rlxd(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The panes a move counts on rlx's tmux servers hold no PTY of rlxd's, which its own check
    covers; the process of an agent it pauses is the PTY's."""
    real = tmux_core.asking_server
    asked: list[str] = []

    def asking(socket: str) -> TmuxServer:
        asked.append(socket)
        return real(socket)

    monkeypatch.setattr(tmux_core, "asking_server", asking)
    assert home_migration._rlx_server_panes() == []
    assert asked and fleet_service.RLXD_SOCKET not in asked

    asked.clear()
    paused = home_migration.PausedAgent(
        agent_id=on_rlxd.id, project_id=project.id, project="rlx", label=on_rlxd.label, role="coder"
    )
    assert on_rlxd.pty_id is not None
    assert home_migration._pane_pids_of([paused]) == {fake_rlxd.ptys[on_rlxd.pty_id]["pid"]}
    assert asked == []


def test_a_fleet_on_rlxd_shuts_down_where_no_tmux_is(
    on_rlxd: FleetAgent,
    fake_rlxd: FakeRlxd,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    absent = TmuxServer("asq", binary=f"no-such-tmux-{os.getpid()}")
    monkeypatch.setattr(fleet_service, "server", lambda config=None: absent)
    plan = fleet_service.shutdown_plan(project)
    assert [agent.id for agent in plan.agents] == [on_rlxd.id] and plan.tmux_unusable is None
    report = fleet_service.shutdown(project, force=True, grace=0.0)
    assert [agent.id for agent in report.stopped] == [on_rlxd.id], report
    assert fake_rlxd.killed == [on_rlxd.pty_id] and _live(project) == []


@pytest.mark.needs_captain
def test_the_captain_on_rlxd_is_attached_by_its_pty(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from aisquare.cli import fleet as fleet_cli
    from aisquare.services.captain import brain

    row = FleetAgent(
        id="agt_c", project_id="prj_home", label="captain", role="captain",
        pane_id="f" * 32, pty_id="f" * 32, host="rlxd", tmux_socket="rlxd/pty",
        cwd=Path("/tmp"), created_at=datetime.now(tz=UTC) - timedelta(minutes=1),
    )  # fmt: skip
    attach = SimpleNamespace(argv=["rlxd", "attach", "f" * 32], env={"RLX_HOME": "/h"})
    ran: list[tuple[list[str], dict[str, str]]] = []
    monkeypatch.setattr(brain, "find", lambda: row)
    monkeypatch.setattr(fleet_cli, "interactive_terminal", lambda: True)
    monkeypatch.setattr(fleet_cli, "_exec_attach", lambda argv, env: ran.append((argv, env)))
    monkeypatch.setattr(fleet_service, "agent_attach", lambda info, label: attach)
    monkeypatch.setattr(
        fleet_service, "attach_argv", lambda info: pytest.fail("a tmux session's attach")
    )

    told = json.loads(runner.invoke(app, ["--json", "captain"]).stdout)
    assert (told["argv"], told["env"]) == (attach.argv, attach.env)
    assert told["agent"]["pane_id"] is None and told["agent"]["pty_id"] == "f" * 32
    assert runner.invoke(app, ["captain"]).exit_code == 0
    assert ran == [(attach.argv, attach.env)]
