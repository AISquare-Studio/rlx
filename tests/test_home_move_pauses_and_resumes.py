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
    usage limit; the watcher running, the service running and serving Remote."""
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
        "2 min; its conversation resumes after the move, under its own name.",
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

    def refuses(agent: PausedAgent) -> None:
        if agent.project == "beta" and agent.label == "coder-1":
            raise fleet_service.FleetError("its pane would not take /exit")
        real(agent)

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


def test_a_second_run_while_one_moves_is_refused_by_the_move_lock(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    real = home_migration._pause_agent

    def another_click(agent: PausedAgent) -> None:
        if not seen:
            with pytest.raises(home_migration.MigrationRefused) as refused:
                home_migration.move_home(pause=True)
            seen.append(refused.value.reason)
        real(agent)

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
        "2 min; its conversation resumes after the move, under its own name.",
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
    assert "its conversation resumes after the move" in said
    assert "· rlx's service" not in said.splitlines(), "every move stops it and starts it again"
    lines = said.splitlines()
    assert len(lines) == len(set(lines)), "no line twice"
    assert GUARD.search(said) is None, "no command to type (R13)"


# --- the hub's (c): a Codex agent comes back on its thread, under the new home ----------------


def test_a_codex_agent_is_resumed_on_its_thread_with_its_login_under_the_new_home(
    old_home: Path,  # noqa: F811
    user_home: Path,  # noqa: F811
    keychain: FakeSecurity,  # noqa: F811
    tmux: FakeTmux,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    moved = home_migration.move_home(pause=True)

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
    # Codex names its board session by its home and its thread: under the new home, the same
    # thread is a new board session, which its first hook binds, and its claim goes with it.
    resumed = Codex(after, project, home, tmux, monkeypatch)
    resumed.start(THREAD_ONE, source="resume")
    now = resumed.board_id(THREAD_ONE)
    assert now != before and _task(task).claimed_by == now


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
    watcher = Watcher()
    watcher.start()
    monkeypatch.setattr(watch, "stop_detached", watcher.stop)
    monkeypatch.setattr(watch, "detach", watcher.start)
    recorded: list[bool] = []
    pause_agent = home_migration._pause_agent

    def pausing(paused: PausedAgent) -> None:
        recorded.append(home_migration.pause_record_path(named).is_file())
        pause_agent(paused)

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
