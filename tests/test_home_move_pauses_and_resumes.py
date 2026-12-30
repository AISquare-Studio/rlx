"""The home's move pauses everything that runs on it, moves it, and resumes it all (0.10.2.1).

The owner clicked Move on a busy home and was refused, four times, with seventeen lines naming
commands to type, some of them twice. Now one confirmation says what will pause, and the move
pauses the fleet's agents of every project, the watcher, Remote, the other rlx windows and the
service, moves the home by its journaled steps (unchanged), and resumes everything: each agent
under its own label, role, task, account and worktree, its session resumed from the NEW home,
given one message saying it was paused.

Every test runs in a user home of its own laid out before 0.10.2 (``test_home_migration``'s
``old_home``), with the fleet on the in-memory tmux and a ``claude`` that is a script
(``test_fleet_pause_resume``'s ``tmux``), a fake ``security``, and stand-ins for the watcher,
the service and the Remote it serves. Nothing here reads or writes this machine's home, fleet,
tmux or Keychain.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli import home as home_cli
from aisquare.cli.app import app
from aisquare.core import claude_accounts as accounts_core
from aisquare.core import claude_sharing, locking, paths, selfcli
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamTask
from aisquare.services import fleet as fleet_service
from aisquare.services import home_migration, lifecycle, service_host, watch
from aisquare.services.home_migration import AgentWas, PausedAgent, WhatPauses
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_asq_names_no_command import GUARD
from tests.test_codex_account_switch import codex_on_path  # noqa: F401
from tests.test_fleet_pause_resume import _claim, _project, _states, _task, tmux  # noqa: F401
from tests.test_fleet_service import (
    FakeTmux,
    _add_task,
    _first_lines,
    _flag,
    _git,
    _with_transcript,
)
from tests.test_home_migration import (  # noqa: F401
    FakeSecurity,
    Installed,
    installed,
    keychain,
    old_home,
    user_home,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the fake `security` is a POSIX script, as the real one is"
)

LIMIT_RESETS = datetime.now(UTC).replace(microsecond=0) + timedelta(hours=3)

# --- Claude Code's real screens, as the pause reads them before it stops an agent --------------

_SCREENS: dict[str, list[dict[str, Any]]] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "claude-code.json").read_text(
        encoding="utf-8"
    )
)
IDLE = "Claude Code 2.1.327 idle in a fleet window at 120x40 after a turn"
"""Its idle, empty prompt: the one screen the pause types ``/exit`` into."""
MID_TURN = "a real box drawn mid-turn"
PERMISSION = "Claude Code 2.1.318's permission chooser in a fleet window, 120 columns"
MODEL_PICKER = "Claude Code 2.1.327's /model picker in a fleet window at 120x40"
RESUME_PICKER = "Claude Code 2.1.327's /resume picker in a fleet window at 120x40"
DRAFT = "Claude Code 2.1.318 idle in a fleet window with a draft in its box"
Y_N = "a [y/N] line"
"""A ``[y/N]`` line at the bottom of Claude Code's pane (a command it ran asks): no dialog of
its own, so the fleet's reading says only that it is not idle at its prompt."""


def _capture(what: str) -> list[str]:
    """The real capture (``tests/fixtures/agent_screens/claude-code.json``) ``what`` begins."""
    [rows] = [
        shown["rows"]
        for kind in ("dialogs", "not_dialogs")
        for shown in _SCREENS[kind]
        if shown["what"].startswith(what)
    ]
    return list(rows)


def _draw(tmux: FakeTmux, agent: FleetAgent, what: str) -> None:  # noqa: F811
    """``agent``'s pane runs Claude Code, showing the real screen ``what`` names."""
    tmux.set_command(agent.pane_id, "claude")
    tmux.screens[agent.pane_id] = _capture(what)


def _typed(tmux: FakeTmux, agent: FleetAgent) -> list[tuple[str, str]]:  # noqa: F811
    """Every keystroke that reached ``agent``'s pane: ``(kind, text)``."""
    return [(kind, text) for pane, kind, text in tmux.typed if pane == agent.pane_id]


EXITED = [("literal", "/exit"), ("key", "Enter")]
"""What the pause types into an idle, empty prompt: Claude Code's exit command and its Enter."""


# --- the stand-ins: the watcher, the service, and the Remote it serves -------------------------


class Watcher:
    """The watcher as the move meets it: its lock held while it runs, as ``watch.run`` holds
    it; stopped and started again only through ``watch``'s own stop and detach."""

    def __init__(self) -> None:
        self.fd: int | None = None
        self.calls: list[str] = []

    def start(self) -> int:
        self.calls.append("start")
        watch.watch_dir().mkdir(parents=True, exist_ok=True)
        self.fd = locking.open_lock_file(watch.lock_path())
        locking.acquire(self.fd, wait_s=0)
        watch.pid_path().write_text("4242", encoding="utf-8")
        return 4242

    def stop(self) -> int | None:
        self.calls.append("stop")
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        return 4242

    @property
    def running(self) -> bool:
        return watch.running_pid() is not None


SERVICE_ID = "5e7c1ce0beef"


@dataclass
class Service:
    """The rlx service: an instance of kind ``service`` on the roll while it runs, as the real
    one registers, serving Remote while Remote's switch is on."""

    remote: bool = True
    calls: list[str] = field(default_factory=list)

    def register(self) -> None:
        folder = paths.instances_dir()
        folder.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC).isoformat()
        record = {
            "id": SERVICE_ID,
            "pid": 4321,
            "host": "another-mac",
            "version": "0.10.2",
            "schema": 1,
            "kind": "service",
            "tty": None,
            "started_at": now,
            "heartbeat": now,
        }
        (folder / f"{SERVICE_ID}.json").write_text(json.dumps(record), encoding="utf-8")

    @property
    def running(self) -> bool:
        return (paths.instances_dir() / f"{SERVICE_ID}.json").is_file()

    def stop(self, *, timeout: float = 0) -> bool:
        self.calls.append("stop")
        ran = self.running
        (paths.instances_dir() / f"{SERVICE_ID}.json").unlink(missing_ok=True)
        return ran

    def start(self, *, timeout: float = 0, argv: Any = None) -> Any:
        self.calls.append("start")
        self.register()
        return SimpleNamespace(pid=4321)

    def served(self) -> str | None:
        return "rlx's service on port 8765, process 4321" if self.running and self.remote else None


# --- the home and its fleet ---------------------------------------------------------------------


@dataclass
class Home:
    user: Path
    old: Path
    tmux: FakeTmux
    alpha: ProjectInfo
    beta: ProjectInfo
    agents: dict[str, FleetAgent]
    """``alpha/manager``, ``alpha/coder-1`` (paused before the move), ``beta/manager``,
    ``beta/coder-1`` (at its usage limit)."""
    tasks: dict[str, TeamTask]
    watcher: Watcher
    service: Service
    keychain: FakeSecurity
    seen_during: dict[str, Any] = field(default_factory=dict)
    """What ran on the home as the move's first step began (:func:`_watching_the_steps`)."""
    events: list[str] = field(default_factory=list)
    """In order: ``recorded`` (the pause's record, as the first stop found it), ``keychain``
    (the move's step that copies the logins), ``resume <label>`` (with its login there)."""
    clock: list[float] = field(default_factory=lambda: [0.0])
    """The pause's clock (``home_migration._clock``), which only its sleeps move."""

    @property
    def new(self) -> Path:
        return self.user / ".rlx"


def _transcript(agent: FleetAgent) -> Path:
    """The agent's transcript where Claude Code keeps it: in its account's config dir, which
    the move moves."""
    assert agent.account_slot is not None and agent.session_id is not None
    config = accounts_core._managed(agent.account_slot).config_dir
    folder = claude_sharing.memory_key(agent.cwd)  # Claude Code's own folder for the cwd
    path = config / "projects" / folder / f"{agent.session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"type":"user"}\n', encoding="utf-8")
    return path


@pytest.fixture
def home(
    old_home: Path,  # noqa: F811
    user_home: Path,  # noqa: F811
    keychain: FakeSecurity,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Home]:
    """An old home with two projects, each a manager and a coder in a worktree with a task,
    on accounts 2 and 4: ``alpha``'s manager idle at its prompt and its coder paused before
    the move, ``beta``'s manager in the middle of a step it never finishes and its coder at its
    usage limit; the watcher running, the service running and serving Remote. Each pane runs
    Claude Code and shows its real screen: the idle, empty prompt, or a turn under way."""
    keychain.in_process(monkeypatch)
    alpha, beta = _project(tmp_path, "alpha"), _project(tmp_path, "beta")
    agents: dict[str, FleetAgent] = {}
    tasks: dict[str, TeamTask] = {}
    for project, name, slot in ((alpha, "alpha", "2"), (beta, "beta", "4")):
        manager = fleet_service.spawn(project, "manager", account=slot).agent
        task = _add_task(project, f"{name}'s work")
        coder = fleet_service.spawn(
            project, "coder", label="coder-1", worktree=True, task_id=task.id, account=slot
        ).agent
        for agent in (manager, coder):
            _with_transcript(agent, _transcript(agent))
            assert agent.session_id is not None
            with store_session() as store:
                state = "waiting" if agent is manager and name == "alpha" else "working"
                store.touch_session(agent.session_id, state=state)
            _draw(tmux, agent, MID_TURN if agent is manager and name == "beta" else IDLE)
        _claim(coder, task)
        agents[f"{name}/manager"], agents[f"{name}/{coder.label}"] = manager, coder
        tasks[name] = task
    paused = agents["alpha/coder-1"]
    fleet_service.pause_agent(alpha, paused.label, agent_id=paused.id)
    limited = agents["beta/coder-1"]
    assert limited.session_id is not None
    with store_session() as store:
        store.mark_limited(limited.session_id, LIMIT_RESETS)
    assert _states(alpha) == {"manager": "waiting", "coder-1": "paused"}
    assert _states(beta) == {"manager": "working", "coder-1": "limited"}
    watcher = Watcher()
    watcher.start()
    monkeypatch.setattr(watch, "stop_detached", watcher.stop)
    monkeypatch.setattr(watch, "detach", watcher.start)
    service = Service()
    service.register()
    monkeypatch.setattr(service_host, "stop_service", service.stop)
    monkeypatch.setattr(service_host, "start_service", service.start)
    monkeypatch.setattr(lifecycle, "running_remote", service.served)
    built = Home(user_home, old_home, tmux, alpha, beta, agents, tasks, watcher, service, keychain)
    _watching_the_steps(built, monkeypatch)
    yield built
    watcher.stop()


def _watching_the_steps(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Note what runs on the home as the move's first step begins."""
    backup = home_migration._MOVE_STEPS["backup"]

    def seen(journal: home_migration.Journal) -> None:
        with store_session() as store:
            live = sorted(row.label for row in store.live_fleet_agents())
        home.seen_during.update(
            live=live,
            watcher=home.watcher.running,
            service=home.service.running,
            remote=lifecycle.running_remote(),
        )
        backup(journal)

    monkeypatch.setitem(home_migration._MOVE_STEPS, "backup", seen)

    def sleep(seconds: float) -> None:
        home.clock[0] += seconds

    monkeypatch.setattr(home_migration, "_sleep", sleep)
    monkeypatch.setattr(home_migration, "_clock", lambda: home.clock[0])
    copy_logins = home_migration._MOVE_STEPS["keychain"]

    def keychain_step(journal: home_migration.Journal) -> None:
        copy_logins(journal)
        home.events.append("keychain")

    monkeypatch.setitem(home_migration._MOVE_STEPS, "keychain", keychain_step)
    stop_the_watcher = home_migration._stop_the_watcher

    def first_stop() -> bool:
        record = home_migration._read_pause(paths.home_of()[0])
        if record is not None and all(agent.state != "paused" for agent in record.agents):
            home.events.append("recorded")
        return stop_the_watcher()

    monkeypatch.setattr(home_migration, "_stop_the_watcher", first_stop)
    resume_agent = home_migration._resume_agent

    def resume(agent: PausedAgent, line: str) -> str:
        assert agent.account_slot is not None
        login = accounts_core.keychain_service(accounts_core._managed(agent.account_slot))
        home.events.append(
            f"resume {agent.label}" + ("" if home.keychain.has(login) else " NO LOGIN")
        )
        return resume_agent(agent, line)

    monkeypatch.setattr(home_migration, "_resume_agent", resume)


def _rows(project: ProjectInfo) -> dict[str, FleetAgent]:
    """The newest row of each label of ``project``."""
    heads: dict[str, FleetAgent] = {}
    with store_session() as store:
        for row in store.fleet_agents(project.id):
            if row.label not in heads or row.created_at > heads[row.label].created_at:
                heads[row.label] = row
    return heads


def _launch(home: Home, row: FleetAgent) -> dict[str, Any]:
    """What the fleet's window for ``row`` was started with."""
    return next(spawned for spawned in home.tmux.spawned if spawned.get("pane_id") == row.pane_id)


RESUMED = ("alpha/manager", "beta/manager", "beta/coder-1")
"""The agents the move pauses and resumes; ``alpha/coder-1`` was paused before it."""


def _assert_all_back(
    home: Home, *, root: Path, cut: frozenset[str] = frozenset({"beta/manager"})
) -> None:
    """Every agent that ran runs again as it was, launched from the home at ``root`` and given
    the resume message once; the one paused before stays paused; the one at its limit is at it
    again; the watcher, the service and Remote run again; nothing is left to resume."""
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        before = home.agents[key]
        after = _rows(projects[name])[label]
        assert after.id != before.id and after.ended_at is None, key
        assert (after.label, after.role, after.task_id) == (label, before.role, before.task_id)
        assert after.account_slot == before.account_slot, key
        assert after.cwd == before.cwd and after.worktree == before.worktree, key
        assert after.session_id == before.session_id, f"{key}: its session resumed"
        launch = _launch(home, after)
        # Launched on its account, whose config dir `rlx launch` reads from the home as it is
        # now, its conversation resumed from the transcript where the move put it.
        command = launch["command"]
        assert _flag(command, "--account") == str(before.account_slot), (key, command)
        assert before.account_slot is not None
        config = accounts_core._managed(before.account_slot).config_dir
        assert config.is_relative_to(root), (key, config)
        resumed = _flag(command, "--resume")
        assert resumed is not None and Path(resumed).is_relative_to(config), (key, resumed)
        assert Path(resumed).is_file(), (key, resumed)
        [line] = _first_lines(home.tmux, after.pane_id)
        assert line.startswith(f"You are {label}: rlx paused you at "), line
        assert "to move its home" in line and "\n" not in line
        # Cut only where it was in the middle of a step when the wait ran out.
        assert ("in the middle of a step" in line) is (key in cut), (key, line)
        assert ("Nothing was cut" in line) is (key not in cut), (key, line)
    assert _states(home.alpha)["coder-1"] == "paused", "paused before the move, and after it"
    assert _rows(home.alpha)["coder-1"].id == home.agents["alpha/coder-1"].id, "not started"
    assert _states(home.alpha)["manager"] in fleet_service.PROCESS_STATES
    assert _states(home.beta)["manager"] in fleet_service.PROCESS_STATES
    assert _states(home.beta)["coder-1"] == "limited", "at its limit before the move, and after"
    assert home.watcher.running and home.service.running
    assert lifecycle.running_remote() is not None
    assert home_migration.pause_left() is None


# --- acceptance 1: the move of a busy home, end to end ----------------------------------------


def test_a_busy_home_is_paused_moved_and_resumed_with_every_agent_as_it_was(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails on 0.10.2, which refuses a busy home (and knows no ``--yes``)."""
    coder = home.agents["beta/coder-1"]
    git_dir = home_migration._git_dir(coder.cwd)
    assert git_dir is not None
    (git_dir / "index.lock").write_text("", encoding="utf-8")  # a git cut short, long gone
    monkeypatch.setattr(home_migration, "_lock_held", lambda lock: False)

    result = CliRunner().invoke(app, ["move-home", "--yes"])

    assert result.exit_code == 0, result.output
    assert home.seen_during == {"live": [], "watcher": False, "service": False, "remote": None}
    assert paths.home_of() == (home.new, paths.NEW)
    _assert_all_back(home, root=home.new)
    # Recorded before anything stopped; the logins in their new place before any agent came
    # back, each resumed with its login there; the managers last.
    assert home.events == [
        "recorded",
        "keychain",
        "resume coder-1",
        "resume manager",
        "resume manager",
    ]
    # The wait for beta's manager to finish its step ran out, and no longer.
    assert home_migration.TURN_WAIT_SECONDS <= home.clock[0] < home_migration.TURN_WAIT_SECONDS + 30
    assert home.watcher.calls == ["start", "stop", "start"]
    assert home.service.calls == ["stop", "start"]
    said = result.output
    assert "the home moved: ~/.aisquare → ~/.rlx" in said
    assert "resumed 3 agents: " in said
    assert "left paused, as before the move: coder-1 on alpha" in said
    assert "Remote comes back with rlx's service" in said
    assert not (git_dir / "index.lock").exists()
    assert "removed git's stale index.lock in coder-1's worktree on beta" in said.replace("\n", " ")
    # Each coder's claim stayed with its session through the pause and the resume.
    for name in ("alpha", "beta"):
        assert _task(home.tasks[name]).claimed_by == home.agents[f"{name}/coder-1"].session_id
    # `/exit` only where the screen was the idle, empty prompt: beta's manager, cut mid-turn,
    # was typed nothing (review of #758, MAJOR 1).
    assert _typed(home.tmux, home.agents["alpha/manager"]) == EXITED
    assert _typed(home.tmux, home.agents["beta/coder-1"]) == EXITED
    assert _typed(home.tmux, home.agents["beta/manager"]) == []


# --- the hub's (b): each agent paused at the end of its step, or cut when the wait runs out ----


@pytest.mark.parametrize(
    "finishes_after", [0, 3, None], ids=["idle-at-once", "finishes-in-the-wait", "never-cut"]
)
def test_each_agent_is_paused_at_the_end_of_its_step_or_cut_once_the_wait_runs_out(
    home: Home, finishes_after: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """beta's manager is in a step: between two at once, after three looks, or never. Each
    other agent is between two steps (idle, or at its limit) and is paused at once."""
    listing = home_migration._turn_states
    manager = home.agents["beta/manager"].id
    looks: list[str] = []

    def states(agents: Any) -> dict[str, str | None]:
        found = listing(agents)
        if manager in found:
            done = finishes_after is not None and len(looks) >= finishes_after
            looks.append("waiting" if done else "working")
            found[manager] = looks[-1]
            if done:  # its turn over, its screen is its idle, empty prompt again
                _draw(home.tmux, home.agents["beta/manager"], IDLE)
        return found

    monkeypatch.setattr(home_migration, "_turn_states", states)
    said: list[str] = []

    moved = home_migration.move_home(pause=True, say=said.append)

    assert moved is not None
    waited = "waiting for manager on beta to finish its step (up to 2 min)"
    if finishes_after is None:
        assert home.clock[0] >= home_migration.TURN_WAIT_SECONDS
        assert (
            said.count(waited) == 1 and "pausing manager on beta in the middle of its step" in said
        )
        _assert_all_back(home, root=home.new)
    else:
        assert home.clock[0] == finishes_after * home_migration.TURN_POLL_SECONDS
        assert said.count(waited) == (1 if finishes_after else 0)
        assert "pausing manager on beta" in said
        _assert_all_back(home, root=home.new, cut=frozenset())
    # Paused one after another, each the moment it was between two steps: never two looks at
    # an agent already between them.
    assert "pausing manager on alpha" in said and "pausing coder-1 on beta" in said


@pytest.mark.parametrize("idle_after", [2, None], ids=["idle-after-two-looks", "never-idle"])
def test_a_screen_still_in_its_step_after_its_stop_is_waited_for_as_a_step_is(
    home: Home, idle_after: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's MINOR 3 on #758, round 2: alpha's manager is between two steps by its
    hooks, but its screen still draws its turn (a spinner just after its Stop). 41cb3cf4 cut it
    at once, though the confirmation says each agent pauses once its step is over or after the
    wait. Now it is waited for as one in a step is: paused at its idle, empty prompt once its
    screen is (``/exit`` typed, nothing cut), or cut where it stands once the wait runs out."""
    manager = home.agents["alpha/manager"]
    _draw(home.tmux, manager, MID_TURN)
    listing = home_migration._turn_states
    looks: list[int] = []

    def states(agents: Any) -> dict[str, str | None]:
        found = listing(agents)
        if manager.id in found:
            assert found[manager.id] == "waiting", "between two steps by its hooks"
            looks.append(1)
            if idle_after is not None and len(looks) > idle_after:
                _draw(home.tmux, manager, IDLE)
        return found

    monkeypatch.setattr(home_migration, "_turn_states", states)
    said: list[str] = []

    moved = home_migration.move_home(pause=True, say=said.append)

    assert moved is not None and paths.home_of() == (home.new, paths.NEW)
    assert said.count("waiting for manager on alpha to finish its step (up to 2 min)") == 1, said
    typed = _typed(home.tmux, manager)
    if idle_after is None:
        assert home.clock[0] >= home_migration.TURN_WAIT_SECONDS
        assert "pausing manager on alpha in the middle of its step" in said, said
        assert typed == [], "cut where it stands: nothing typed"
        _assert_all_back(home, root=home.new, cut=frozenset({"alpha/manager", "beta/manager"}))
    else:
        assert "pausing manager on alpha" in said, said
        assert typed == EXITED, typed
        _assert_all_back(home, root=home.new)


# --- MAJOR 1 of #758's review: the pause never answers for the person --------------------------


@pytest.mark.parametrize(
    ("what", "waiting_on"),
    [
        (PERMISSION, "question"),
        (MODEL_PICKER, "question"),
        (RESUME_PICKER, "question"),
        (DRAFT, "draft"),
        (Y_N, "question"),
        (IDLE, None),
    ],
    ids=[
        "permission-prompt",
        "chooser",
        "picker-the-person-opened",
        "draft",
        "y-n-line",
        "idle-empty-prompt",
    ],
)
def test_only_an_idle_empty_prompt_is_typed_exit_and_a_question_or_a_draft_is_cut_untouched(
    home: Home, what: str, waiting_on: str | None
) -> None:
    """Fails at 49adad34 for all but the idle prompt: it typed ``/exit`` and its Enter into
    every pane. At a permission prompt or a chooser that Enter picks the highlighted answer
    (``1. Yes``) the person never gave, at a picker the person opened it resumes another
    conversation or switches the model, and a draft in the box is sent joined with ``/exit``.
    Now the pause reads each screen first (``fleet.quiet_prompt_refusal``) and anywhere but an
    idle, empty prompt types nothing, not even Esc: the window is killed, the agent paused all
    the same, its claim kept, and its first message after the resume says its step was cut
    and what was left (never "Nothing was cut"). alpha's manager is idle by its hooks and
    beta's coder at its usage limit: both are paused at once, as before."""
    held = ("alpha/manager", "beta/coder-1")
    for key in held:
        _draw(home.tmux, home.agents[key], what)
    said: list[str] = []

    moved = home_migration.move_home(pause=True, say=said.append)

    assert moved is not None and paths.home_of() == (home.new, paths.NEW)
    shown = {
        "question": " at a question on its screen, left unanswered: nothing typed",
        "draft": " with a draft in its box, not sent: nothing typed",
        None: "",
    }[waiting_on]
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in held:
        name, label = key.split("/")
        typed = _typed(home.tmux, home.agents[key])
        assert typed == ([] if waiting_on else EXITED), f"{key}: {typed}"  # [] : no Enter, no Esc
        assert f"pausing {label} on {name}{shown}" in said, said
        [line] = _first_lines(home.tmux, _rows(projects[name])[label].pane_id)
        if waiting_on is None:
            assert "Nothing was cut" in line, line
            continue
        assert "Nothing was cut" not in line and "That step was cut" in line, line
        if waiting_on == "question":
            assert "nobody answered it: rlx typed nothing into it" in line, line
        else:
            assert "rlx sent nothing" in line and "send their message again" in line, line
    cut = {"beta/manager", *(held if waiting_on else ())}
    _assert_all_back(home, root=home.new, cut=frozenset(cut))
    assert _task(home.tasks["beta"]).claimed_by == home.agents["beta/coder-1"].session_id


# --- MINOR 2 of #758's review: what the move cannot pause is found before it pauses anything ----


def test_a_window_no_agent_runs_in_on_rlx_s_server_refuses_the_move_with_nothing_paused(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails at 49adad34, which found such a window (a sign-in, an editor, another named home's
    agents on the shared server) only after the whole fleet was paused and beta's manager cut:
    then refused, and resumed it all. Now it is found first, as 0.10.2 found it, and nothing is
    paused. The agents' own windows are on rlx's server too: the move pauses those itself, and
    alone they refuse nothing."""
    from aisquare.core import tmux as tmux_module

    monkeypatch.setattr(tmux_module, "asking_server", lambda socket="asq": home.tmux)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    assert home_migration.what_pauses().blocked == (), "the agents' own windows refuse nothing"
    home.tmux.spawn_window(
        "sign-in", name="sign-in", cwd=home.user, command=["claude", "/login"], create=True
    )

    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)

    assert refused.value.reason == (
        "1 live pane that no agent the move pauses runs in (a sign-in, an editor, or another "
        "home's agents) on rlx's tmux server 'asq': close them"
    )
    assert GUARD.search(refused.value.reason) is None, "no command to type (R13)"
    assert paths.home_of() == (home.old, paths.OLD)
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        assert _typed(home.tmux, home.agents[key]) == [], f"{key}: nothing typed"
        assert _rows(projects[name])[label].id == home.agents[key].id, f"{key} never stopped"
    assert home.watcher.calls == ["start"] and home.service.calls == [], "nothing stopped"
    assert home.events == [], "no record of a pause: nothing was paused"
    assert home_migration.pause_left() is None


# --- round 2 (the tester's #7481 at 41cb3cf4): the watcher's window, the fleet's own launches -----


def _watcher_in_its_window(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """The watcher as ``watch --detach`` runs it, the owner's: in session ``asq-watch`` on rlx's
    tmux server, its stop killing that session as ``watch.stop_detached`` does, its start
    opening it again as ``watch.detach`` does."""

    def window() -> None:
        home.tmux.spawn_window(
            watch.DETACHED_SESSION, name="watch", cwd=home.user, command=["rlx", "watch"],
            create=True,
        )  # fmt: skip

    def start() -> int:
        pid = home.watcher.start()
        window()
        return pid

    def stop() -> int | None:
        pid = home.watcher.stop()
        home.tmux.kill_session(watch.DETACHED_SESSION)
        return pid

    window()
    monkeypatch.setattr(watch, "stop_detached", stop)
    monkeypatch.setattr(watch, "detach", start)


def _asking_the_fake(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every question to rlx's tmux servers answered by the home's in-memory tmux."""
    from aisquare.core import tmux as tmux_module

    monkeypatch.setattr(tmux_module, "asking_server", lambda socket="asq": home.tmux)
    monkeypatch.delenv("TMUX_PANE", raising=False)


def test_a_watcher_in_its_own_window_on_rlx_s_server_is_paused_not_a_pane_that_refuses(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails at 41cb3cf4, where the up-front pane check counted the watcher's own window: the
    owner's watcher runs as ``watch --detach`` does, in ``asq-watch`` on the fleet's server, so
    the dry run said both "the watcher" pauses and "1 live pane … close them", and every
    entry (move-home, the app's row, ``rlx upgrade``) refused with nothing paused. The move
    stops the watcher itself, and its stop kills that window: it is left out as the agents'
    windows are, and the move goes ahead, the watcher back in its window after it."""
    _asking_the_fake(home, monkeypatch)
    _watcher_in_its_window(home, monkeypatch)

    plan = home_migration.what_pauses()
    moved = home_migration.move_home(pause=True)

    assert plan.blocked == (), plan.blocked
    assert "· the watcher" in plan.said()
    assert moved is not None and paths.home_of() == (home.new, paths.NEW)
    _assert_all_back(home, root=home.new)
    assert home.watcher.calls == ["start", "stop", "start"]
    assert [w.name for w in home.tmux.list_windows(watch.DETACHED_SESSION)] == ["watch"]


def test_beside_the_watcher_s_window_a_window_no_agent_runs_in_still_refuses_the_move(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: only the watcher's own window is left out. A sign-in beside it on the
    same server is a pane the move cannot pause, and refuses it up front, nothing paused."""
    _asking_the_fake(home, monkeypatch)
    _watcher_in_its_window(home, monkeypatch)
    home.tmux.spawn_window(
        "sign-in", name="sign-in", cwd=home.user, command=["claude", "/login"], create=True
    )

    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)

    assert refused.value.reason == (
        "1 live pane that no agent the move pauses runs in (a sign-in, an editor, or another "
        "home's agents) on rlx's tmux server 'asq': close them"
    )
    assert home.watcher.calls == ["start"] and home.service.calls == [], "nothing stopped"
    assert paths.home_of() == (home.old, paths.OLD)


def _a_launch_that_became(pid: int) -> int:
    """An ``rlx launch`` that became its agent as process ``pid`` (``launchers.execing``): its
    record, and its lock, held here for that process. The descriptor, to close."""
    from aisquare.core import launchers

    folder = launchers.registry_dir()
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{pid:012x}"
    fd = locking.open_lock_file(folder / f"{stem}.lock")
    locking.acquire(fd, wait_s=0)
    body = {
        "pid": pid,
        "agent": "claude",
        "started_at": datetime.now(UTC).isoformat(),
        "exec": True,
        "command": "launch",
    }
    (folder / f"{stem}.json").write_text(json.dumps(body), encoding="utf-8")
    return fd


def test_the_fleet_s_own_launches_are_agents_it_pauses_never_sessions_it_ends(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails at 41cb3cf4, whose dialog listed every running fleet agent twice: under its
    project, and again as "N sessions rlx cannot resume: claude started in a terminal (pid …),
    which end". Every fleet window runs ``rlx launch``, which records itself as the agent it
    becomes, and those are the agents the move pauses and resumes. Told by the pid tmux
    started in each agent's pane; a ``claude`` started in a terminal is still said as one
    that ends. Read only: nothing here is paused, and no process is signalled."""
    from aisquare.core import procs

    _asking_the_fake(home, monkeypatch)
    fleet = {key: 81000 + n for n, key in enumerate(RESUMED)}
    for key, pid in fleet.items():
        home.tmux.pids[home.agents[key].pane_id] = pid
    terminal = 82000
    known = {*fleet.values(), terminal}
    alive = procs.alive
    monkeypatch.setattr(procs, "alive", lambda pid: pid in known or alive(pid))
    held = [_a_launch_that_became(pid) for pid in sorted(known)]
    try:
        plan = home_migration.what_pauses()
    finally:
        for fd in held:
            os.close(fd)

    assert plan.sessions == (f"claude started in a terminal (pid {terminal})",), plan.sessions
    said = plan.said()
    assert said[:2] == ["· 1 agent on alpha: manager", "· 2 agents on beta: manager, coder-1"]
    assert (
        f"· 1 session rlx cannot resume: claude started in a terminal (pid {terminal}), which end"
        in said
    ), said
    assert not [line for line in said for pid in fleet.values() if f"pid {pid}" in line], said


def test_a_later_release_s_process_holding_its_lock_on_the_home_refuses_it_with_nothing_paused(
    home: Home,
) -> None:
    """Fails at 49adad34, which never read ``<home>/daemons/``, where rc/0.11.0's rlxd and its
    kin register (review of #758, MINOR 7): it paused the fleet and moved the home under them.
    Now each held lock there is found before anything pauses, named in plain words from its
    record where one can be read, and the move refused; it neither stops nor starts such a
    process. A lock no process holds (one a crash left) refuses nothing."""
    folder = home.old / "daemons"
    folder.mkdir()
    record = {"id": "0123456789ab", "kind": "rlxd", "pid": 4343, "version": "0.11.0"}
    (folder / "0123456789ab.json").write_text(json.dumps(record), encoding="utf-8")
    (folder / "ba9876543210.lock").write_text("", encoding="utf-8")  # a crash's: free
    (folder / ".gate.lock").write_text("", encoding="utf-8")
    assert home_migration.what_pauses().blocked == (), "no process holds a lock there"
    holders = [
        locking.open_lock_file(folder / f"{name}.lock") for name in ("0123456789ab", "cdef01234567")
    ]
    try:
        for fd in holders:
            locking.acquire(fd, wait_s=0)  # as a running rlxd holds its own
        blocked = home_migration.what_pauses().blocked
        with pytest.raises(home_migration.MigrationRefused) as refused:
            home_migration.move_home(pause=True)
    finally:
        for fd in holders:
            os.close(fd)

    assert blocked == (
        "rlxd (pid 4343), an rlx process from rlx 0.11.0 this release does not know, runs on "
        "the home: quit it",
        "an rlx process this release does not know (it holds daemons/cdef01234567.lock) runs "
        "on the home: quit it",
    )
    assert refused.value.reason == blocked[0]
    assert all(GUARD.search(line) is None for line in blocked), "no command to type (R13)"
    assert paths.home_of() == (home.old, paths.OLD)
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        assert _typed(home.tmux, home.agents[key]) == [], f"{key}: nothing typed"
        assert _rows(projects[name])[label].id == home.agents[key].id, f"{key} never stopped"
    assert home.watcher.calls == ["start"] and home.service.calls == [], "nothing stopped"
    assert home_migration.pause_left() is None
    assert sorted(path.name for path in folder.iterdir()) == [
        ".gate.lock", "0123456789ab.json", "0123456789ab.lock", "ba9876543210.lock",
        "cdef01234567.lock",
    ], "its files as they were"  # fmt: skip


def test_a_later_release_s_process_that_starts_during_the_pause_refuses_the_move_after_it(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's NIT 5 on #758, round 2: 41cb3cf4 read ``<home>/daemons/`` only up front,
    so one that began to hold its lock between that read and the move (or a roll-back, or the
    cache's drop) was moved under. Now the check after the pause reads it too
    (``running_on_home``): the move is refused there, and everything it paused resumes."""
    folder = home.old / "daemons"
    folder.mkdir()
    record = {"id": "0123456789ab", "kind": "rlxd", "pid": 4343, "version": "0.11.0"}
    (folder / "0123456789ab.json").write_text(json.dumps(record), encoding="utf-8")
    holders: list[int] = []
    end_sessions = home_migration._end_sessions

    def starts_meanwhile() -> list[str]:
        fd = locking.open_lock_file(folder / "0123456789ab.lock")
        locking.acquire(fd, wait_s=0)  # as a running rlxd holds its own
        holders.append(fd)
        return end_sessions()

    monkeypatch.setattr(home_migration, "_end_sessions", starts_meanwhile)
    named = "rlxd (pid 4343), an rlx process from rlx 0.11.0 this release does not know, runs on "
    named += "the home"
    try:
        with pytest.raises(home_migration.MigrationRefused) as refused:
            home_migration.move_home(pause=True)
        running = home_migration.running_on_home()
    finally:
        for fd in holders:
            os.close(fd)

    assert refused.value.reason == (
        f"after the pause, this still runs on the home: {named}; "
        f"the {service_host.SERVICE} runs again (pid 4321)"
    )
    assert f"{named}: quit it" in running
    assert paths.home_of() == (home.old, paths.OLD)
    assert paths.unfinished_home_move() is None, "no move begun"
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        row = _rows(projects[name])[label]
        assert row.id != home.agents[key].id and row.ended_at is None, f"{key} runs again"
    assert home.watcher.running and home.service.running
    assert home_migration.pause_left() is None


# --- the tester's MAJOR on #758: a lost row is ended by the pause, never found after it --------


def test_a_lost_row_is_ended_by_the_pause_and_the_move_goes_ahead_cutting_nothing(
    home: Home,
) -> None:
    """The tester's repro: a fleet row whose window is gone (closed by hand, its pane killed)
    stays live until a reap. 49adad34 neither paused nor blocked it, but its check after the
    pause counted it as running: it paused every agent, cut beta's manager, refused, and
    resumed them all, on every try. Now the plan names it, the pause ends it as a reap ends it,
    nothing resumes it, and the move goes ahead. beta's manager is between two steps here, so
    nothing is cut."""
    tester = fleet_service.spawn(home.beta, "tester", label="tester-1").agent
    home.tmux.vanish(tester.pane_id)
    manager = home.agents["beta/manager"]
    assert manager.session_id is not None
    with store_session() as store:
        store.touch_session(manager.session_id, state="waiting")
    _draw(home.tmux, manager, IDLE)
    assert _states(home.beta)["tester-1"] == "lost"
    planned = home_migration.what_pauses()

    result = CliRunner().invoke(app, ["move-home", "--yes"])

    assert result.exit_code == 0, result.output
    assert paths.home_of() == (home.new, paths.NEW)
    _assert_all_back(home, root=home.new, cut=frozenset())
    with store_session() as store:
        ended = store.get_fleet_agent(tester.id)
        rows = [row for row in store.fleet_agents(home.beta.id) if row.label == "tester-1"]
    assert ended is not None and ended.ended_at is not None and ended.paused_at is None
    assert [row.id for row in rows] == [tester.id], "never resumed"
    said = result.output.replace("\n", " ")
    assert "ending tester-1 on beta: its window is gone, and it runs nothing" in said
    assert "ended tester-1 on beta, whose window was gone: it ran nothing" in said
    assert "in the middle of its step" not in said, "nothing cut"
    # The plan named it, as what the pause ends, and nothing it could not pause.
    assert planned.blocked == () and [agent.label for agent in planned.lost] == ["tester-1"]
    # Said before the press, of what the press does (the reviewer's NIT 6 on #758, round 2).
    ends = "These will be ended, as their windows are gone and they run nothing: tester-1 on beta."
    assert ends in planned.said()


def test_remote_served_by_a_process_the_pause_does_not_stop_refuses_with_nothing_paused(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's ruling on the tester's MAJOR: what the check after the pause would count
    is found before anything pauses. Remote served from a shell (its note names a process that
    is neither an rlx window nor the service) is not stopped by the pause: refused at once,
    nothing paused. Served by the service, it is paused with it, as before."""
    from aisquare.services import remote_server

    note = paths.remote_state_path().with_name(remote_server.SERVE_NOTE_NAME)
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(json.dumps({"pid": 4321, "by": "serve", "port": 8765}), encoding="utf-8")
    assert home_migration.what_pauses().blocked == (), "the service's own: paused with it"
    note.write_text(json.dumps({"pid": 5555, "by": "serve", "port": 8765}), encoding="utf-8")

    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)

    assert refused.value.reason.startswith("Remote, on in ")
    assert refused.value.reason.endswith(", which the move cannot pause: turn it off")
    assert GUARD.search(refused.value.reason) is None, "no command to type (R13)"
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        assert _rows(projects[name])[label].id == home.agents[key].id, f"{key} never stopped"
    assert home.watcher.calls == ["start"] and home.service.calls == [], "nothing stopped"


# --- MINOR 3 of #758's review: whatever raises after the first stop, nothing is left stopped ---


def _a_full_disk_under_the_agents(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    """The record cannot be written once the first agent was paused, and from then on: alpha's
    manager, paused first, is the one to resume."""
    save = home_migration._save_pause

    def full(root: Path, pause: home_migration.Pause) -> None:
        if any(agent.state == "paused" for agent in pause.agents):
            raise OSError(28, "No space left on device", str(root / "run"))
        save(root, pause)

    monkeypatch.setattr(home_migration, "_save_pause", full)
    return f"the pause stopped ({home.old / 'run'}: No space left on device)", 1


def _a_full_disk_after_the_agents(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    """The record cannot be written once every agent was paused (``_pause_everything``'s)."""
    save, clear = home_migration._save_pause, home_migration._clear_stale_index_locks
    full: list[bool] = []

    def clearing(paused: Any) -> list[str]:
        full.append(True)
        return clear(paused)

    def saving(root: Path, pause: home_migration.Pause) -> None:
        if full:
            raise OSError(28, "No space left on device", str(root / "run"))
        save(root, pause)

    monkeypatch.setattr(home_migration, "_clear_stale_index_locks", clearing)
    monkeypatch.setattr(home_migration, "_save_pause", saving)
    return f"the pause stopped ({home.old / 'run'}: No space left on device)", 3


def _a_watcher_whose_stop_raises(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    """The watcher is stopped before any agent: none was paused."""

    def raises() -> int | None:
        raise RuntimeError("its pid file could not be read")

    monkeypatch.setattr(watch, "stop_detached", raises)
    return "the pause stopped (its pid file could not be read)", 0


def _a_service_whose_stop_raises(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    """Not the ``ServiceError`` the move reads as "will not stop": anything else, once every
    agent was paused."""

    def raises(*, timeout: float = 0) -> bool:
        raise RuntimeError("its record could not be read")

    monkeypatch.setattr(service_host, "stop_service", raises)
    return "rlx's service did not stop (its record could not be read); ", 3


def _a_service_whose_stop_is_refused_by_the_os(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, int]:
    """The tester's probe on #758 (NIT 3): ``PermissionError``, which escaped the move."""

    def raises(*, timeout: float = 0) -> bool:
        raise PermissionError(1, "Operation not permitted", "service.lock")

    monkeypatch.setattr(service_host, "stop_service", raises)
    return "rlx's service did not stop (service.lock: Operation not permitted); ", 3


@pytest.mark.parametrize(
    "raising",
    [
        _a_full_disk_under_the_agents,
        _a_full_disk_after_the_agents,
        _a_watcher_whose_stop_raises,
        _a_service_whose_stop_raises,
        _a_service_whose_stop_is_refused_by_the_os,
    ],
    ids=[
        "save-under-the-agents",
        "save-after-the-agents",
        "watcher-stop",
        "service-stop",
        "service-stop-permission-error",
    ],
)
def test_whatever_raises_after_the_first_stop_resumes_everything_on_the_old_home(
    home: Home, raising: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fails at 49adad34, where only a pause that would not stop and a service ``ServiceError``
    led to a resume: anything else raised out of the move with the fleet left paused, until
    someone ran the move again. Now each refuses the move, nothing of the home moved, with
    everything it paused resumed where it was."""
    why, paused = raising(home, monkeypatch)

    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)

    assert refused.value.reason.startswith(why), refused.value.reason
    assert paths.home_of() == (home.old, paths.OLD)
    assert paths.unfinished_home_move() is None, "no move begun"
    projects = {"alpha": home.alpha, "beta": home.beta}
    resumed = []
    for key in RESUMED:
        name, label = key.split("/")
        row = _rows(projects[name])[label]
        assert row.ended_at is None, f"{key} runs again, or never stopped"
        if row.id != home.agents[key].id:  # paused, and resumed from the old home
            assert row.session_id == home.agents[key].session_id, key
            resumed.append(key)
    assert len(resumed) == paused, resumed
    assert _states(home.alpha)["coder-1"] == "paused", "paused before the move, and after it"
    assert _states(home.beta)["coder-1"] == "limited"
    assert home.watcher.running and home.service.running
    assert home_migration.pause_left() is None, "nothing is left to resume"


def _a_service_that_will_not_start(home: Home, monkeypatch: pytest.MonkeyPatch) -> str:
    """``start_service`` raising what it may beside ``ServiceError``: its log not opened."""

    def raises(*, timeout: float = 0, argv: Any = None) -> Any:
        home.service.calls.append("start")
        raise PermissionError(13, "Permission denied", "service.log")

    monkeypatch.setattr(service_host, "start_service", raises)
    return f"the {service_host.SERVICE} did not start again (service.log: Permission denied)"


def _its_stop_raised(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    _a_service_whose_stop_raises(home, monkeypatch)
    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)
    return home.old, [refused.value.reason]


def _a_step_failed(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    def fails(journal: home_migration.Journal) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", fails)
    with pytest.raises(home_migration.MigrationFailed) as failed:
        home_migration.move_home(pause=True)
    assert failed.value.rolled_back
    return home.old, [failed.value.reason]


def _refused_after_the_pause(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    still = "after the pause, this still runs on the home: rlx (pid 99)"
    monkeypatch.setattr(home_migration, "_what_still_runs", lambda: still)
    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)
    return home.old, [refused.value.reason]


def _moved(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    moved = home_migration.move_home(pause=True)
    assert moved is not None
    return home.new, moved.notes


def _resumed_by_the_next_run(home: Home, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    real = home_migration._resume_agent
    resumed: list[str] = []

    def killed_after_one(agent: PausedAgent, line: str) -> str:
        if resumed:
            raise Crash
        resumed.append(agent.label)
        return real(agent, line)

    with monkeypatch.context() as crash:
        crash.setattr(home_migration, "_resume_agent", killed_after_one)
        crash.setattr(service_host, "start_service", home.service.start)
        with pytest.raises(Crash):
            home_migration.move_home(pause=True)
    assert home_migration.pause_left() is not None
    moved = home_migration.move_home(pause=True)
    assert moved is not None and moved.finished_earlier
    return home.new, moved.notes


@pytest.mark.parametrize(
    "path",
    [_its_stop_raised, _a_step_failed, _refused_after_the_pause, _moved, _resumed_by_the_next_run],
    ids=[
        "its-stop-raised",
        "a-step-failed-rolled-back",
        "refused-after-the-pause",
        "moved",
        "resume-left-by-a-killed-run",
    ],
)
def test_a_service_that_will_not_start_again_never_leaves_the_fleet_paused(
    home: Home, path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reviewer's MINOR 2 on #758, round 2: each path starts the service again BEFORE it
    resumes the fleet, and 41cb3cf4 caught only ``ServiceError`` there. ``start_service`` also
    raises ``OSError`` (its log folder or file not made, its process not started): that raised
    out of the move, every agent it paused left paused, and on the success and resume-left
    paths every next press raised first again. Now it is said, and everything resumes."""
    did_not_start = _a_service_that_will_not_start(home, monkeypatch)

    root, said = path(home, monkeypatch)

    assert any(did_not_start in line for line in said), said
    assert "start" in home.service.calls
    projects = {"alpha": home.alpha, "beta": home.beta}
    for key in RESUMED:
        name, label = key.split("/")
        row = _rows(projects[name])[label]
        assert row.id != home.agents[key].id and row.ended_at is None, f"{key} runs again"
        assert row.session_id == home.agents[key].session_id, f"{key}: its session resumed"
        assert row.cwd == home.agents[key].cwd, key
        [line] = _first_lines(home.tmux, row.pane_id)
        assert line.startswith(f"You are {label}: rlx paused you at "), line
    assert _states(home.alpha)["coder-1"] == "paused", "paused before the move, and after it"
    assert home.watcher.running, "the watcher started again"
    assert home_migration.pause_left() is None, "nothing is left to resume"
    assert paths.home_of()[0] == root


def _worktree(repo: Path, name: str) -> Path:
    folder = repo / ".aisquare-worktrees" / name
    _git("worktree", "add", "-q", "-b", name, str(folder), cwd=repo)
    return folder


def test_a_stale_index_lock_is_removed_and_one_a_process_holds_is_kept(tmp_path: Path) -> None:
    """In the paused agents' own worktrees alone: git's lock that no process holds (a git the
    pause cut short) is removed; one a live process holds is kept; the project's own checkout,
    where no agent has a worktree of its own, is not looked at."""
    if sys.platform == "win32" or shutil.which("lsof") is None:
        pytest.skip("whether a process holds a file is asked of lsof")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
    stale_tree, held_tree = _worktree(repo, "coder-1"), _worktree(repo, "coder-2")
    locks = {}
    for folder in (stale_tree, held_tree, repo):
        git_dir = home_migration._git_dir(folder)
        assert git_dir is not None and git_dir.is_dir(), folder
        locks[folder] = git_dir / "index.lock"
        locks[folder].write_text("", encoding="utf-8")
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDS, str(locks[held_tree])], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "held"
        agents = [
            PausedAgent(
                project_id="prj_p",
                project="p",
                agent_id=f"agt-{folder.name}",
                label=folder.name,
                role="coder",
                worktree=str(folder),
                own_worktree=folder != repo,
            )
            for folder in (stale_tree, held_tree, repo)
        ]

        said = home_migration._clear_stale_index_locks(agents)
    finally:
        holder.kill()
        holder.wait()

    assert not locks[stale_tree].exists()
    assert locks[held_tree].exists() and locks[repo].exists()
    assert said == [
        "removed git's stale index.lock in coder-1's worktree on p, which no process held "
        f"({locks[stale_tree]})",
        "kept git's index.lock in coder-2's worktree on p: a process holds it "
        f"({locks[held_tree]})",
    ]


HOLDS = "import sys, time\nf = open(sys.argv[1], 'a')\nprint('held', flush=True)\ntime.sleep(60)\n"
"""A process that holds a file open, as git holds its lock while it writes."""


def test_a_lock_whose_holder_cannot_be_told_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(home_migration, "_lock_held", lambda lock: None)
    folder = tmp_path / "tree"
    (tmp_path / "gitdir").mkdir()
    folder.mkdir()
    (folder / ".git").write_text(f"gitdir: {tmp_path / 'gitdir'}\n", encoding="utf-8")
    lock = tmp_path / "gitdir" / "index.lock"
    lock.write_text("", encoding="utf-8")
    agent = PausedAgent(
        project_id="prj_p",
        project="p",
        agent_id="agt-1",
        label="coder-1",
        role="coder",
        worktree=str(folder),
        own_worktree=True,
    )

    said = home_migration._clear_stale_index_locks([agent])

    assert lock.exists()
    assert said == [
        "kept git's index.lock in coder-1's worktree on p: rlx could not tell whether a process "
        f"holds it ({lock})"
    ]


def test_the_confirmation_lists_what_pauses_once_each_in_rlx_s_words(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI says the list the app's dialog says, then asks; ``n`` changes nothing."""
    said = "\n".join(home_migration.what_pauses().said())
    assert said.splitlines() == [
        "· 1 agent on alpha: manager",
        "· 2 agents on beta: manager, coder-1",
        "· the watcher",
        "· Remote (rlx's service on port 8765, process 4321)",
        "· rlx's service",
        "Paused already, and left paused: coder-1 on alpha.",
        "Each agent pauses once it finishes the step it is on, or in the middle of it after "
        "2 min; one at a question or with a draft in its box pauses at once, nothing answered "
        "or sent. Its conversation resumes after the move, under its own name.",
    ]
    assert GUARD.search(said) is None, "no command to type (R13)"
    monkeypatch.setattr(home_cli, "_stdin_is_a_terminal", lambda: True)

    result = CliRunner().invoke(app, ["move-home"], input="n\n")

    assert result.exit_code == 0, result.output
    assert home_cli.PAUSE_QUESTION in result.output and "nothing changed" in result.output
    assert "· 2 agents on beta: manager, coder-1" in result.output
    assert paths.home_of() == (home.old, paths.OLD), "not moved"
    assert home.watcher.calls == ["start"] and home.service.calls == []
    assert _states(home.beta) == {"manager": "working", "coder-1": "limited"}


def test_at_a_terminal_yes_pauses_moves_and_resumes(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(home_cli, "_stdin_is_a_terminal", lambda: True)

    result = CliRunner().invoke(app, ["move-home"], input="y\n")

    assert result.exit_code == 0, result.output
    assert home_cli.PAUSE_QUESTION in result.output
    _assert_all_back(home, root=home.new)


def test_off_a_terminal_without_yes_nothing_is_paused_and_the_refusal_says_why(
    home: Home,
) -> None:
    result = CliRunner().invoke(app, ["move-home"])

    assert result.exit_code == 1
    said = result.output.replace("\n", " ")
    assert "rlx pauses what runs on it for the move" in said and "with --yes" in said
    assert "2 agents on beta: manager, coder-1" in said
    assert paths.home_of() == (home.old, paths.OLD)
    assert home.watcher.calls == ["start"] and home.service.calls == []
    with store_session() as store:
        live = sorted(row.label for row in store.live_fleet_agents())
    assert live == ["coder-1", "manager", "manager"]


def test_upgrade_moves_a_busy_home_by_a_detached_mover_saying_each_step(
    home: Home,
    installed: Installed,  # noqa: F811
) -> None:
    """``rlx upgrade`` on the latest release: the move is made by this install's ``move-home
    --yes``, in a process of its own (here run in this one), each step it says shown as it
    comes; the person agreed at ``upgrade``'s own question (``--yes`` here)."""
    result = CliRunner().invoke(app, ["upgrade", "--yes"])

    assert result.exit_code == 0, result.output
    assert [argv[-4:] for argv in installed.captured if "move-home" in argv] == [
        ["--json", "move-home", "--yes", "--progress"]
    ]
    said = result.output
    assert "… pausing manager on alpha" in said and "… resuming coder-1 on beta" in said
    assert "✓ the home moved: ~/.aisquare → ~/.rlx" in said
    assert "resumed 3 agents" in said
    _assert_all_back(home, root=home.new)


# --- acceptance 2: a step that fails rolls back, and everything resumes on the OLD home --------

ROLLED_BACK = [step for step in home_migration.STEPS if step not in ("forget", "done")]
"""Every step a failure of rolls the move back: those before the old logins are deleted."""


@pytest.mark.parametrize("step", ROLLED_BACK)
def test_a_step_that_fails_rolls_the_move_back_and_resumes_everything_on_the_old_home(
    home: Home, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = home_migration._MOVE_STEPS[step]

    def fails(journal: home_migration.Journal) -> None:
        real(journal)  # all it does, then the failure: the roll-back has it all to undo
        raise OSError(5, f"the disk failed at {step}")

    monkeypatch.setitem(home_migration._MOVE_STEPS, step, fails)

    with pytest.raises(home_migration.MigrationFailed) as failed:
        home_migration.move_home(pause=True)

    assert failed.value.rolled_back, failed.value.reason
    assert f"the disk failed at {step}" in failed.value.reason
    assert paths.home_of() == (home.old, paths.OLD)
    assert not os.path.lexists(home.new)
    _assert_all_back(home, root=home.old)
    assert any(line.startswith("resumed 3 agents") for line in failed.value.resumed)
    # Each resumed with its login where the rolled-back home keeps it (review of #758, NIT 5).
    assert not any("NO LOGIN" in event for event in home.events), home.events


def test_a_failed_move_says_what_it_resumed_on_the_old_home(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(journal: home_migration.Journal) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setitem(home_migration._MOVE_STEPS, "rewrite", fails)

    result = CliRunner().invoke(app, ["move-home", "--yes"])

    assert result.exit_code == 1
    said = result.output.replace("\n", " ")
    assert "resumed 3 agents" in said
    assert "it was rolled back, and the home is as it was" in said
    _assert_all_back(home, root=home.old)


def test_what_will_not_pause_resumes_what_paused_and_refuses_for_it_alone(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = home_migration._pause_agent

    def refuses(agent: PausedAgent, *, force: bool) -> None:
        if agent.project == "beta" and agent.label == "coder-1":
            raise fleet_service.FleetError("its pane would not take /exit")
        real(agent, force=force)

    monkeypatch.setattr(home_migration, "_pause_agent", refuses)

    with pytest.raises(home_migration.MigrationRefused) as refused:
        home_migration.move_home(pause=True)

    assert refused.value.reason == "coder-1 on beta did not pause (its pane would not take /exit)"
    assert paths.home_of() == (home.old, paths.OLD)
    assert paths.unfinished_home_move() is None, "no move begun"
    # alpha's manager, idle, was paused at once and is back; beta's, in the middle of a step,
    # was still waited for when the refusal came, and its coder would not pause: neither stopped.
    manager = _rows(home.alpha)["manager"]
    assert manager.id != home.agents["alpha/manager"].id and manager.ended_at is None
    for key in ("beta/manager", "beta/coder-1"):
        assert _rows(home.beta)[key.split("/")[1]].id == home.agents[key].id, f"{key} never stopped"
    assert home.watcher.running and home.watcher.calls == ["start", "stop", "start"]
    assert home.service.calls == [], "refused before the service was stopped"
    assert home_migration.pause_left() is None


# --- acceptance 3: a mover that dies between the pause and the resume -------------------------


class Crash(BaseException):
    """The mover killed where it stands: nothing after it runs."""


def test_a_mover_killed_mid_move_is_finished_by_the_next_run_which_resumes_the_agents(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as crash:

        def killed(journal: home_migration.Journal) -> None:
            raise Crash

        crash.setitem(home_migration._MOVE_STEPS, "rewrite", killed)
        with pytest.raises(Crash):
            home_migration.move_home(pause=True)

    # Killed: everything paused, the home part-way, and every command but the move refused.
    assert not home.watcher.running and not home.service.running
    assert paths.unfinished_home_move() is not None
    assert home_migration.pause_left() is not None
    refused = CliRunner().invoke(app, ["status"])
    assert refused.exit_code != 0

    result = CliRunner().invoke(app, ["move-home"])

    assert result.exit_code == 0, result.output
    assert paths.home_of() == (home.new, paths.NEW)
    _assert_all_back(home, root=home.new)


def test_a_mover_killed_after_the_move_before_the_resume_has_the_next_run_resume(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = home_migration._resume_agent
    resumed: list[str] = []

    def killed_after_one(agent: PausedAgent, line: str) -> str:
        if resumed:
            raise Crash
        resumed.append(agent.label)
        return real(agent, line)

    with monkeypatch.context() as crash:
        crash.setattr(home_migration, "_resume_agent", killed_after_one)
        with pytest.raises(Crash):
            home_migration.move_home(pause=True)

    assert paths.home_of() == (home.new, paths.NEW), "the move was made"
    assert home_migration.pause_left() is not None
    # The app's ⬆ row offers the rest of it.
    move, refusal = lifecycle.planned_home_move()
    assert refusal is None and move is not None and move.startswith(lifecycle.RESUME_LEFT)

    result = CliRunner().invoke(app, ["move-home"])

    assert result.exit_code == 0, result.output
    assert "what its move paused is back" in result.output
    _assert_all_back(home, root=home.new)
    assert lifecycle.planned_home_move() == (None, None)


def test_after_a_mover_killed_before_the_resume_the_dialog_says_what_the_press_resumes(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's MINOR on #758: the move made, its mover killed before it resumed all it
    paused (``lifecycle.RESUME_LEFT``). 49adad34's dialog said those agents stay paused, and
    that the press pauses the watcher and Remote and moves the home. The press resumes them,
    and pauses and moves nothing: the dialog says that, rendered headless."""
    from aisquare.cli.ui.update import UpdateScreen

    real = home_migration._resume_agent
    resumed: list[str] = []

    def killed_after_one(agent: PausedAgent, line: str) -> str:
        if resumed:
            raise Crash
        resumed.append(agent.label)
        return real(agent, line)

    with monkeypatch.context() as crash:
        crash.setattr(home_migration, "_resume_agent", killed_after_one)
        with pytest.raises(Crash):
            home_migration.move_home(pause=True)
    assert resumed == ["coder-1"], "beta's coder back; both managers left to resume"

    plan = lifecycle.upgrade_plan()
    screen = UpdateScreen(plan, 3, plan.current, checking=False)
    said = screen.body().plain

    assert screen.moves_home_only and screen.offers_update
    assert said.splitlines() == [
        "rlx closes, finishes the move of its home (~/.rlx) and reopens here.",
        "The home moved, but the run that moved it stopped before it resumed what it paused. "
        "rlx resumes:",
        "· 1 agent on alpha: manager",
        "· 1 agent on beta: manager",
        "· the watcher, if it is not running",
        "· rlx's service, and Remote with it",
        "Paused before the move, and left paused: coder-1 on alpha.",
        "Each agent's conversation resumes under its own name, told it was paused for the move.",
    ]
    assert GUARD.search(said) is None, "no command to type (R13)"


def test_a_second_run_while_one_moves_is_refused_by_the_move_lock(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real = home_migration._pause_agent

    def another_click(agent: PausedAgent, *, force: bool) -> None:
        if not seen:
            with pytest.raises(home_migration.MigrationRefused) as refused:
                home_migration.move_home(pause=True)
            seen.append(refused.value.reason)
        real(agent, force=force)

    monkeypatch.setattr(home_migration, "_pause_agent", another_click)

    assert home_migration.move_home(pause=True) is not None
    assert seen == [home_migration.ANOTHER_MOVE]
    _assert_all_back(home, root=home.new)


# --- acceptance 4: the mover is detached from what it stops -------------------------------------


def test_the_mover_is_started_in_a_session_of_its_own_on_posix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    with (tmp_path / "log").open("wb") as out:
        options = lifecycle.mover_spawn_options(out, {"PATH": "/bin"})
    assert options["start_new_session"] is True and "creationflags" not in options
    assert options["stdin"] is subprocess.DEVNULL and options["stdout"] is out
    assert options["stderr"] is subprocess.STDOUT, "its log, never a pipe to this process"


def test_the_mover_is_started_in_a_process_group_of_its_own_with_no_console_on_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    with (tmp_path / "log").open("wb") as out:
        options = lifecycle.mover_spawn_options(out, {})
    assert "start_new_session" not in options
    assert options["creationflags"] & 0x200, "CREATE_NEW_PROCESS_GROUP: no Ctrl+C reaches it"
    assert options["creationflags"] & 0x8, "DETACHED_PROCESS: no console to close under it"
    assert options["stdout"] is out and options["stderr"] is subprocess.STDOUT


def test_the_mover_is_rlx_itself_without_a_fleet_agent_s_identity(
    no_real_mover: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``move_home_here`` starts this rlx's ``move-home``, not a window on the fleet's tmux
    server: by ``subprocess.Popen`` (``lifecycle._spawn_mover``), detached, its identity none
    of the fleet's agents' (it pauses them)."""
    started: list[tuple[list[str], dict[str, Any]]] = []

    def popen(argv: list[str], **options: Any) -> Any:
        started.append((argv, options))
        return SimpleNamespace(poll=lambda: 0, returncode=0)

    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt-1")
    with monkeypatch.context() as spawning, (tmp_path / "log").open("wb") as out:
        spawning.setattr(subprocess, "Popen", popen)
        spawning.setattr(sys, "platform", "linux")
        no_real_mover.real(["rlx", "--json", "move-home", "--yes", "--progress"], out)

    [(argv, options)] = started
    assert argv == ["rlx", "--json", "move-home", "--yes", "--progress"]
    assert "AISQUARE_FLEET_AGENT" not in options["env"]
    assert options["start_new_session"] is True and options["stdin"] is subprocess.DEVNULL
    # And move_home_here asks for this install's own rlx.
    lifecycle.move_home_here()
    [asked] = no_real_mover.argvs
    assert asked == [*selfcli.argv_for([]), "--json", "move-home", "--yes", "--progress"]
    assert "tmux" not in Path(asked[0]).name


def test_a_real_mover_runs_in_a_session_and_process_group_of_its_own(tmp_path: Path) -> None:
    """The options as a real child takes them: its session and process group are its own, not
    this one's (a pane's, a terminal's), so a hangup or a kill of those never reaches it."""
    if sys.platform == "win32":
        pytest.skip("POSIX sessions")
    with (tmp_path / "log").open("wb") as out:
        options = lifecycle.mover_spawn_options(out, dict(os.environ))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **options)
    try:
        assert os.getsid(child.pid) == child.pid != os.getsid(0)
        assert os.getpgid(child.pid) == child.pid != os.getpgid(0)
    finally:
        child.kill()
        child.wait()


# --- acceptance 5: the confirmation's text ---------------------------------------------------


def _agent(project: str, label: str, *, was: AgentWas = "running") -> PausedAgent:
    return PausedAgent(
        project_id=f"prj_{project}",
        project=project,
        agent_id=f"agt-{project}-{label}-{was}",
        label=label,
        role="manager" if label == "manager" else "coder",
        was=was,
    )


def test_the_paste_s_case_says_each_thing_once_and_names_no_command() -> None:
    """The owner's paste: the same manager named twice, the fleet's panes twice, the watcher,
    a session started in a terminal, each with a command to type. Now: grouped by project,
    once each, in rlx's words."""
    what = WhatPauses(
        agents=(
            _agent("rlxs", "manager"),
            _agent("rlxs", "manager"),  # the same manager, named twice
            _agent("rlxs", "coder-1"),
            _agent("rlxapp", "manager"),
            _agent("rlxapp", "coder-2", was="limited"),
            _agent("rlxapp", "coder-3", was="paused"),
        ),
        watcher=15870,
        remote="rlx's service on port 8765, process 4321",
        windows=("rlx 0.10.2 (native on mac, pid 77)",),
        service=True,
        sessions=("claude started in a terminal (pid 88)",),
    )

    said = what.said()

    assert said == [
        "· 2 agents on rlxs: manager, coder-1",
        "· 2 agents on rlxapp: manager, coder-2",
        "· the watcher",
        "· Remote (rlx's service on port 8765, process 4321)",
        "· 1 other rlx window: rlx 0.10.2 (native on mac, pid 77), which quit and stay closed",
        "· rlx's service",
        "· 1 session rlx cannot resume: claude started in a terminal (pid 88), which end",
        "Paused already, and left paused: coder-3 on rlxapp.",
        "Each agent pauses once it finishes the step it is on, or in the middle of it after "
        "2 min; one at a question or with a draft in its box pauses at once, nothing answered "
        "or sent. Its conversation resumes after the move, under its own name.",
    ]
    assert len(said) == len(set(said)), "no line twice"
    text = "\n".join(said)
    assert GUARD.search(text) is None, "no command to type (R13)"
    assert "fleet shutdown" not in text and "watch --stop" not in text


def test_one_server_spelled_two_ways_is_counted_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The paste's "11 live panes on rlx's tmux server 'asq'", twice: today's config names the
    server by its socket's name, a launch record by its path."""
    from aisquare.core import launch_seal
    from aisquare.core import tmux as tmux_module

    class Server:
        def __init__(self, socket: str) -> None:
            self.socket = socket

        def at(self, path: Path) -> Server:
            return self

        def socket_path(self) -> Path:
            return Path("/private/tmp/tmux-501/asq")

        def live_panes_or_raise(self) -> dict[str, set[str]]:
            return {"rlxs": {f"%{n}" for n in range(11)}}

    window = SimpleNamespace(tmux_socket="asq", socket_path="/tmp/tmux-501/asq")
    monkeypatch.setattr(tmux_module, "asking_server", Server)
    monkeypatch.setattr(launch_seal, "recorded_windows", lambda: [("d1", window), ("d2", window)])
    monkeypatch.delenv("TMUX_PANE", raising=False)

    assert home_migration._rlx_server_panes() == [
        "11 live panes on rlx's tmux server 'asq': close them"
    ]


def test_the_app_s_dialog_says_the_list_and_names_no_command(home: Home) -> None:
    from aisquare.cli.ui.update import UpdateScreen

    plan = lifecycle.upgrade_plan()
    screen = UpdateScreen(plan, 3, plan.current, checking=False)
    said = screen.body().plain

    assert plan.home_move == "~/.aisquare → ~/.rlx" and plan.home_blocked is None
    assert screen.moves_home_only and screen.offers_update
    assert screen.confirm_label == "Restart & move"
    assert "pauses everything that runs on it and resumes it all after" in said
    assert "· 1 agent on alpha: manager\n· 2 agents on beta: manager, coder-1" in said
    assert "Paused already, and left paused: coder-1 on alpha." in said
    assert "one at a question or with a draft in its box pauses at once" in said
    assert "Its conversation resumes after the move" in said
    assert "· rlx's service" not in said.splitlines(), "every move stops it and starts it again"
    lines = said.splitlines()
    assert len(lines) == len(set(lines)), "no line twice"
    assert GUARD.search(said) is None, "no command to type (R13)"


# --- the hub's (c): a Codex agent comes back on its thread, under the new home ----------------


_CODEX_SCREENS: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "agent_screens" / "codex.json").read_text(
        encoding="utf-8"
    )
)


def _codex_capture(what: str) -> list[str]:
    """The real Codex capture (``tests/fixtures/agent_screens/codex.json``) named ``what``."""
    [rows] = [
        shown["rows"]
        for kind in ("dialogs", "not_dialogs")
        for shown in _CODEX_SCREENS[kind]
        if shown["what"] == what
    ]
    return list(rows)


@pytest.mark.parametrize("drawn", [None, "a draft"], ids=["at-its-prompt", "a-draft"])
def test_a_codex_agent_is_resumed_on_its_thread_with_its_login_under_the_new_home(
    old_home: Path,  # noqa: F811
    user_home: Path,  # noqa: F811
    keychain: FakeSecurity,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drawn: str | None,
) -> None:
    """With ``a-draft``, fails at 41cb3cf4: a Codex agent with the person's draft in its
    composer was cut with nothing typed (right), but said as "in the middle of its step", and
    resumed with no word of the message nobody sent (the tester's MINOR A on #758, round 2).
    The fleet's reading says only that it is not idle at its prompt; the move reads its
    composer, says the draft, and asks for it again, as for Claude Code's."""
    from aisquare.core import agents as agent_core
    from aisquare.services import team as team_service
    from tests.test_codex_fleet_parity import THREAD_ONE, Codex, _native, _rollout

    keychain.in_process(monkeypatch)
    monkeypatch.setattr(home_migration, "_sleep", lambda seconds: None)
    slot = accounts_core._managed(3, "codex")
    agent_core.install_hooks("codex", slot.config_dir)
    project = _project(tmp_path, "gamma")
    task = _add_task(project, "gamma's work")
    agent = fleet_service.spawn(
        project,
        "coder",
        label="codex-1",
        agent="codex",
        worktree=True,
        task_id=task.id,
        account="3",
    ).agent
    codex = Codex(agent, project, slot.config_dir, tmux, monkeypatch)
    _rollout(codex, THREAD_ONE)
    codex.start(THREAD_ONE)
    before = codex.board_id(THREAD_ONE)
    team_service.claim_task(task.id, session_ref=before)
    for name in ("AISQUARE_FLEET_AGENT", "AISQUARE_LAUNCH_ID", "AISQUARE_ROLE", "CLAUDE_PID"):
        monkeypatch.delenv(name, raising=False)  # the move runs outside the agent's window
    with store_session() as store:
        store.touch_session(before, state="waiting")
    assert _states(project) == {"codex-1": "waiting"}
    if drawn is not None:
        tmux.set_command(agent.pane_id, "codex")
        tmux.screens[agent.pane_id] = _codex_capture(drawn)
    said: list[str] = []

    moved = home_migration.move_home(pause=True, say=said.append)

    assert moved is not None and paths.home_of() == (user_home / ".rlx", paths.NEW)
    after = _rows(project)["codex-1"]
    assert after.id != agent.id and after.ended_at is None
    assert (after.agent, after.account_slot, after.task_id) == ("codex", 3, task.id)
    launch = next(s for s in tmux.spawned if s.get("pane_id") == after.pane_id)
    command = launch["command"]
    assert isinstance(command, list)
    assert _flag(command, "--account") == "3" and _flag(command, "--agent") == "codex"
    native = _native(command)
    assert native[-2:] == ["resume", THREAD_ONE], native
    assert not [word for word in native if str(old_home) in word], "no path of the old home"
    assert any(str(user_home / ".rlx") in word for word in native), "its sandbox reads the new"
    home = accounts_core._managed(3, "codex").config_dir
    assert home.is_relative_to(user_home / ".rlx"), home
    assert (home / "sessions" / f"rollout-{THREAD_ONE}.jsonl").is_file(), "its thread moved"
    assert (home / "auth.json").is_file(), "its login moved"
    [line] = _first_lines(tmux, after.pane_id)
    assert line.startswith("You are codex-1: rlx paused you at ")
    if drawn is not None:
        assert [typed for typed in tmux.typed if typed[0] == agent.pane_id] == [], "no keystroke"
        assert "pausing codex-1 on gamma with a draft in its box, not sent: nothing typed" in said
        assert "rlx sent nothing" in line and "send their message again" in line, line
    # Codex names its board session by its home and its thread: under the new home, the same
    # thread is a new board session, which its first hook binds, and its claim goes with it.
    resumed = Codex(after, project, home, tmux, monkeypatch)
    resumed.start(THREAD_ONE, source="resume")
    now = resumed.board_id(THREAD_ONE)
    assert now != before and _task(task).claimed_by == now


@pytest.mark.parametrize(
    "shown",
    [
        *(shown for kind in ("dialogs", "not_dialogs") for shown in _CODEX_SCREENS[kind]),
        *(shown for kind in ("dialogs", "not_dialogs") for shown in _SCREENS[kind]),
    ],
    ids=lambda shown: str(shown["what"])[:70],
)
def test_a_codex_draft_is_read_off_its_composer_and_no_other_screen_reads_as_one(
    shown: dict[str, Any],
) -> None:
    """Each measured Codex screen (both layouts, 0.162.1 to 0.167.0) and each Claude Code one:
    a draft is a draft (one that starts ``1. `` too), and no dialog, empty prompt, turn,
    transcript browser or panel is (the move would tell the agent a message was not sent)."""
    draft = str(shown["what"]).removeprefix("0.167.0: ").startswith("a draft")
    is_codex = any(shown is item for kind in _CODEX_SCREENS.values() for item in kind)
    assert home_migration._a_codex_draft(shown["rows"]) is (draft and is_codex), shown["what"]


def test_an_agent_with_no_transcript_to_resume_is_told_the_move_s_line_after_its_hand_off(
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Fails at 41cb3cf4, where a resume with no transcript on disk fell back to the board's
    hand-off and dropped the move's own first line (the tester's NIT on #758, round 2): an
    agent cut at a question or with a draft came back with no word of what was waiting. The
    line now follows the hand-off, on its own line; one that resumes is given the line alone."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    project = _project(tmp_path, "delta")
    coder = fleet_service.spawn(project, "coder", label="coder-1", worktree=False).agent
    fleet_service.pause_agent(project, coder.label, agent_id=coder.id)
    told = "You are coder-1: rlx paused you to move its home. Ask again what you were waiting on."

    receipt = fleet_service.restart(
        project, "coder-1", agent_id=coder.id, spawned_by="user", verb="resume", first_line=told
    )

    assert not receipt.resumed, "no transcript on disk: it starts fresh"
    [prompt] = _first_lines(tmux, receipt.started.pane_id)
    assert prompt.startswith("You are coder-1, taking over from a previous session"), prompt
    assert prompt.endswith(f"\n{told}"), prompt


@pytest.mark.parametrize("told", ["/auto", "\ufeff/auto", "\x01!touch f"])
def test_a_first_line_its_agent_takes_as_a_command_is_refused_before_anything_is_stopped(
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    told: str,
) -> None:
    """The #110 tester's should-fix 1 (round 5): ``fleet.restart(first_line="/auto")`` of a
    Kimi Code agent stopped it, and only then did the replacement's spawn refuse the line:
    the row ended, its pane gone, no replacement. Refused now before the stop, saying that
    nothing was: the row lives on, its pane is as it was, and nothing is typed."""
    from aisquare.core import launch_seal

    project = _project(tmp_path, "delta")
    coder = fleet_service.spawn(project, "coder", label="coder-1", worktree=False).agent
    record = launch_seal.read(coder.id)
    assert isinstance(record, launch_seal.LaunchRecord)
    spec = record.spec.model_copy(
        update={"binary": "kimi", "permission_mode": "workspace:auto", "extra_args": []}
    )
    kimi = record.model_copy(update={"agent": "kimi", "binary": "kimi", "spec": spec})
    assert launch_seal.write(kimi) is None  # the row runs Kimi Code
    before = _typed(tmux, coder)

    with pytest.raises(fleet_service.FleetError) as refused:
        fleet_service.restart(project, "coder-1", agent_id=coder.id, first_line=told)

    said = str(refused.value)
    assert said.startswith("cannot restart 'coder-1': its first message is not typed: "), said
    assert said.endswith("— nothing was stopped"), said
    with store_session() as store:
        row = store.get_fleet_agent(coder.id)
    assert row is not None and row.ended_at is None, "the agent was stopped"
    assert _typed(tmux, coder) == before, "nothing is typed: no /exit, no line"


def test_a_named_home_is_paused_laid_out_anew_in_place_and_resumed(
    user_home: Path,  # noqa: F811
    keychain: FakeSecurity,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A home named by RLX_HOME, as ~/rlx-try's is: paused, laid out anew where it is (no
    rename, no link), and resumed there, its record of the pause in its own run/ folder."""
    from tests.old_home import make_old_home

    keychain.in_process(monkeypatch)
    monkeypatch.setattr(home_migration, "_sleep", lambda seconds: None)
    named = tmp_path / "named"
    make_old_home(user_home)
    shutil.move(str(user_home / ".aisquare"), named)
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(named))
    assert paths.home_of() == (named, paths.OLD)
    project = _project(tmp_path, "delta")
    agent = fleet_service.spawn(project, "manager").agent
    assert agent.session_id is not None
    plain = accounts_core.default_account().config_dir  # ~/.claude: outside the home
    folder = plain / "projects" / claude_sharing.memory_key(agent.cwd)
    folder.mkdir(parents=True)
    (folder / f"{agent.session_id}.jsonl").write_text('{"type":"user"}\n', encoding="utf-8")
    _with_transcript(agent, folder / f"{agent.session_id}.jsonl")
    with store_session() as store:
        store.touch_session(agent.session_id, state="waiting")
    _draw(tmux, agent, IDLE)
    watcher = Watcher()
    watcher.start()
    monkeypatch.setattr(watch, "stop_detached", watcher.stop)
    monkeypatch.setattr(watch, "detach", watcher.start)
    recorded: list[bool] = []
    pause_agent = home_migration._pause_agent

    def pausing(paused: PausedAgent, *, force: bool) -> None:
        recorded.append(home_migration.pause_record_path(named).is_file())
        pause_agent(paused, force=force)

    monkeypatch.setattr(home_migration, "_pause_agent", pausing)
    try:
        moved = home_migration.move_home(pause=True)
    finally:
        running, calls = watcher.running, list(watcher.calls)
        watcher.stop()

    assert moved is not None and moved.named and not moved.linked
    assert paths.home_of() == (named, paths.NEW)
    assert not os.path.lexists(user_home / ".rlx") and not os.path.lexists(user_home / ".aisquare")
    assert recorded == [True], "its record written before it paused"
    after = _rows(project)["manager"]
    assert after.id != agent.id and after.ended_at is None
    [line] = _first_lines(tmux, after.pane_id)
    assert line.startswith("You are manager: rlx paused you at ") and "Nothing was cut" in line
    assert running and calls == ["start", "stop", "start"]
    assert not home_migration.pause_record_path(named).exists()
    assert moved.resumed == ["resumed 1 agent: manager on delta"]


# --- SV1: a service that starts at login runs after the move, though it did not run before ------


def _a_service_that_did_not_run(
    home: Home, monkeypatch: pytest.MonkeyPatch, *, at_login: bool
) -> None:
    """The service quit before the move (the owner's Mac after 0.10.2.1: its item on, launchd
    with no job), set to start at login or turned off; each refresh of its item noted among the
    service's calls, in order."""
    from aisquare.services import service_login

    home.service.stop()
    home.service.calls.clear()

    def refreshed() -> bool:
        home.service.calls.append("refresh")
        return True

    monkeypatch.setattr(service_login, "starts_at_login", lambda: at_login)
    # Turned off is a choice on record, so not on by default either (SV2), whatever home this is.
    monkeypatch.setattr(service_login, "on_by_default", lambda: False)
    monkeypatch.setattr(service_login, "refresh_the_item", refreshed)


@pytest.mark.parametrize(
    "path", [_moved, _resumed_by_the_next_run], ids=["moved", "resume-left-by-a-killed-run"]
)
def test_a_service_that_starts_at_login_runs_after_the_move_though_it_did_not_run(
    home: Home, path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SV1: the move started again only a service it stopped, so one that starts at login but
    did not run stayed down until the next login, with no tray. Now it runs after the move and
    after a finished move's resume, as that login would start it; from its item rewritten
    first by this install for the home where it now is, as an upgrade's move runs before the
    upgrade rewrites it."""
    _a_service_that_did_not_run(home, monkeypatch, at_login=True)

    root, said = path(home, monkeypatch)

    assert f"the {service_host.SERVICE} runs now (pid 4321), as it starts at login" in said, said
    assert home.service.running
    calls = home.service.calls
    starts = [at for at, call in enumerate(calls) if call == "start"]
    assert starts and all(calls[at - 1] == "refresh" for at in starts), calls
    assert paths.home_of()[0] == root == home.new


@pytest.mark.parametrize(
    "path", [_moved, _resumed_by_the_next_run], ids=["moved", "resume-left-by-a-killed-run"]
)
def test_a_service_on_by_default_with_no_item_yet_runs_after_the_move_though_it_did_not_run(
    home: Home, path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SV2: nothing chosen on the default home and no item yet (installed with no installer, as
    on the dev team's): it is on by default, so it runs after the move too, as asq's start would
    start it, said as on by default, not as starting at login."""
    from aisquare.services import service_login

    _a_service_that_did_not_run(home, monkeypatch, at_login=False)
    monkeypatch.setattr(service_login, "on_by_default", lambda: True)

    root, said = path(home, monkeypatch)

    assert f"the {service_host.SERVICE} runs now (pid 4321), as it is on by default" in said, said
    assert home.service.running
    assert paths.home_of()[0] == root == home.new


@pytest.mark.parametrize(
    "path",
    [_moved, _resumed_by_the_next_run, _refused_after_the_pause],
    ids=["moved", "resume-left-by-a-killed-run", "refused-after-the-pause"],
)
def test_the_move_never_starts_a_service_turned_off_nor_one_a_refused_move_did_not_stop(
    home: Home, path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SV1: a service the person turned off stays off after the move, its item untouched; and a
    move refused starts only what it stopped, whatever the item says."""
    refused = path is _refused_after_the_pause
    _a_service_that_did_not_run(home, monkeypatch, at_login=refused)

    _root, said = path(home, monkeypatch)

    assert "start" not in home.service.calls and "refresh" not in home.service.calls
    assert not home.service.running
    assert not any(service_host.SERVICE in line for line in said), said
