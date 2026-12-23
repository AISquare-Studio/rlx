"""FS1: the background processes an ended agent left running are found and said, never ended.

One agent's watch script ran for 2 days 18 hours after it, unseen. The watcher's tick notes what
each live fleet agent runs, and once the agent has ended for good says what is still there, in
one quiet line on its board; the Doctor's row lists it (``services.leftovers``). rlx sends no
signal: a wrong line is noise, a wrong signal is someone's browser or every agent of the fleet.

The rules are asked of process tables written here. Where a real process is looked at, this
file started it, and the listing the module reads is cut down to those (:func:`strays`): no test
can see anything else on this machine. What an agent's processes inherit comes from a real
launch, never from a variable a test sets on them. The suite's own fixture
(``conftest.unread_file_events``) makes every other test read no process at all.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Collapsible, Static
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.common import emit_doctor
from aisquare.cli.ui.views.doctor import (
    DoctorView,
    names_a_command,
    notices,
    problems_first,
    report_above_the_fold,
    ui_way,
)
from aisquare.core import orchestrator, paths, process_table, procs
from aisquare.core.config import WatchSettings
from aisquare.core.spawn import TMP_KEY_ENV
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, FleetAgent, LaunchSpec, ProjectInfo, TeamSession
from aisquare.services import agent_tmp, diagnostics, leftovers, onboarding
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests import test_launch as launch_suite
from tests.test_remote_needs import Fleet, _sources

work_dir = launch_suite.work_dir
spy = launch_suite.spy

REAL_LISTING = leftovers._listing
T0 = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
TICK = timedelta(minutes=1)
PROJECT = "prj_leftovers0001"
OTHER = "prj_leftovers0002"
KEY, KEY2 = "abcdef", "ghijkl"
AT = "Sat Dec 12 10:00:00 2026"
LATER = "Sat Dec 12 12:00:30 2026"
ROOT = 500
"""The agent's own process."""
AGE = 2 * 86_400 + 18 * 3600
"""2 days 18 hours, as the script that started this had run."""

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Windows runs no fleet")


def proc(pid: int, ppid: int, command: str, *, pgid: int | None = None) -> leftovers.Proc:
    """``command`` is quoted as a shell's is, where an argument holds a space."""
    group = pid if pgid is None else pgid
    return leftovers.Proc(pid, ppid, group, AT, tuple(shlex.split(command)), elapsed=AGE)


class Machine:
    """A machine of this file's own: its processes, what their ``TMPDIR`` says, and where each
    works."""

    def __init__(self) -> None:
        self.procs: dict[int, leftovers.Proc] = {}
        self.keys: dict[int, str] = {}
        self.folders: dict[int, str] = {}
        self.now = T0

    def runs(self, *found: leftovers.Proc) -> None:
        self.procs.update((each.pid, each) for each in found)

    def exits(self, *pids: int) -> None:
        """``pids`` end by themselves, and what they started goes to launchd."""
        for pid in pids:
            self.procs.pop(pid, None)
        for each in list(self.procs.values()):
            if each.ppid in pids:
                self.procs[each.pid] = replace(each, ppid=1)

    def tick(self, after: timedelta = TICK) -> list[leftovers.Left]:
        self.now += after
        return leftovers.after_tick(self.now)

    def left(self) -> list[int]:
        """The pids the Doctor would list now."""
        found = leftovers.found_now(self.now)
        assert found is not None
        return sorted(each.pid for one in found for each in one.procs)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    here = Machine()
    monkeypatch.setattr(leftovers, "_table", lambda: dict(here.procs))
    monkeypatch.setattr(
        leftovers,
        "_keys_carried",
        lambda asked: {each.pid: here.keys[each.pid] for each in asked if each.pid in here.keys},
    )
    monkeypatch.setattr(
        process_table,
        "working_dirs",
        lambda pids: {pid: here.folders[pid] for pid in pids if pid in here.folders},
    )
    monkeypatch.setattr(agent_tmp, "_owner_runs", lambda owner: owner.pid in here.procs)
    with store_session() as store:
        for board in (PROJECT, OTHER):
            (tmp_path / board).mkdir()
            store.onboard_project(ProjectInfo(id=board, root=tmp_path / board))
    return here


def agent(
    label: str = "coder-1",
    key: str = KEY,
    *,
    project: str = PROJECT,
    pid: int = ROOT,
    created: datetime = T0,
    tree: Path | None = None,
) -> FleetAgent:
    """A live fleet agent whose own process is ``pid``, and the owner record its launch wrote."""
    row = FleetAgent(
        id=f"agt_{project[-4:]}{label}{created:%H%M}{key}",
        project_id=project,
        label=label,
        role="coder",
        pane_id=f"%{pid}",
        cwd=tree or Path("/work"),
        worktree=tree is not None,
        launch_spec=LaunchSpec(binary="claude", tmp_key=key),
        created_at=created,
    )
    with store_session() as store:
        store.upsert_fleet_agent(row)
    owner(key, pid)
    return row


def owner(key: str, pid: int, kind: str = "fleet") -> None:
    path = agent_tmp.owner_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": kind, "pid": pid, "started": AT, "at": T0.isoformat()}))


def ends(row: FleetAgent, at: datetime, *, paused: bool = False) -> None:
    with store_session() as store:
        store.upsert_fleet_agent(row.model_copy(update={"ended_at": at}))
        if paused:
            assert store.mark_fleet_agent_paused(row.id) is not None


def notes(project: str = PROJECT) -> list[Any]:
    with store_session() as store:
        return [e for e in store.recent_events(project, limit=50) if e.kind == "note"]


WATCH = "/bin/bash /private/tmp/t.x/ev/watch.sh /private/tmp/t.x/ev/watch.log"


def a_watch_script_left(machine: Machine) -> FleetAgent:
    """The incident: the agent's tool shell ran a script that pipes into an awk, a tick saw
    them, and the agent and that shell have just ended."""
    row = agent()
    machine.runs(
        proc(ROOT, 490, "claude --session-id x", pgid=ROOT),
        proc(510, ROOT, "/bin/zsh -c source snapshot.sh"),
        proc(511, 510, WATCH, pgid=510),
        proc(512, 511, "awk !seen[$0]++", pgid=510),
    )
    assert machine.tick() == [] and notes() == [] and machine.left() == []
    machine.exits(ROOT, 510)
    ends(row, machine.now)
    return row


# --- the incident ------------------------------------------------------------------------------


def test_what_an_ended_agent_left_running_is_said_once_and_goes_on_running(
    machine: Machine,
) -> None:
    """The leaked script, whose programs are macOS's own and so show no environment: it was seen
    under the agent, which is enough."""
    a_watch_script_left(machine)
    assert machine.tick() == [], "not yet: a restart may follow"
    [left] = machine.tick(agent_tmp.GRACE)

    assert [each.pid for each in left.procs] == [511, 512]
    assert left.said() == (
        "coder-1 has ended, and 2 background processes it started still run: bash and awk, the "
        "oldest for 2 days 18 hours. rlx's Doctor lists what agents left behind; rlx ends none "
        "of it by itself."
    )
    [note] = notes()
    assert note.text == left.said() and note.to_role is None and note.session_id is None
    assert "watch.sh" not in note.text, "a command line may hold a secret: never on the board"
    assert not names_a_command(note.text)
    manager = TeamSession(
        id="aaaa1111-0000-0000-0000-000000000138",
        project_id=PROJECT,
        role="manager",
        started_at=T0,
        last_seen_at=T0,
    )
    assert team_service.wake_class(note, manager) == "info", "it wakes no one"
    for _ in range(3):
        assert machine.tick() == []
    assert len(notes()) == 1 and machine.left() == [511, 512]
    assert len(machine.tick(leftovers.SAY_EVERY)) == 1, "still there a day on: said again"
    machine.exits(511, 512)
    assert machine.tick() == [] and machine.left() == []
    assert json.loads(leftovers.ledger_path().read_text())["agents"] == {}, "and forgotten"


def test_nothing_in_the_module_can_signal_a_process() -> None:
    """The ruling on #936: rlx finds leftovers and says so, and ends none of them."""
    source = inspect.getsource(leftovers)
    for word in ("os.kill", "killpg", "SIGTERM", "SIGKILL", "import signal", "send_signal"):
        assert word not in source, word


def test_every_project_and_a_restarted_watcher(machine: Machine) -> None:
    """What was noted is on disk: nothing is kept in this process between two ticks."""
    first, second = agent(), agent("tester-1", KEY2, project=OTHER, pid=600)
    machine.runs(
        proc(ROOT, 490, "claude"),
        proc(510, ROOT, "sleep 999"),
        proc(600, 490, "claude"),
        proc(610, 600, "sleep 999"),
    )
    machine.tick()
    machine.exits(ROOT, 600)
    ends(first, machine.now)
    ends(second, machine.now)
    left = machine.tick(agent_tmp.GRACE)
    assert [(each.project, each.label) for each in left] == [
        (PROJECT, "coder-1"),
        (OTHER, "tester-1"),
    ]
    assert len(notes(PROJECT)) == len(notes(OTHER)) == 1
    assert notes()[0].text.startswith(
        "coder-1 has ended, and a background process it started still runs: sleep, the oldest"
    )


def test_a_process_whose_tmpdir_is_the_agents_is_found_though_no_tick_saw_it(
    machine: Machine,
) -> None:
    """Started and left between two ticks: its temporary directory says whose it is."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.runs(proc(700, 1, "python3 serve.py"))
    machine.keys[700] = KEY
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == [700]


def test_a_process_that_works_in_the_agents_own_worktree_is_found(
    machine: Machine, tmp_path: Path
) -> None:
    """One of macOS's own programs, which shows no environment, started and left between two
    ticks: where it works says whose it is. Not one beside the tree, nor in the folder of an
    agent that has no tree of its own, where the person works too."""
    tree, root = tmp_path / "trees" / "coder-1", tmp_path / "shop"
    (tree / "src").mkdir(parents=True)
    root.mkdir()
    row, plain = agent(tree=tree), agent("manager", KEY2, pid=600)
    with store_session() as store:
        store.upsert_fleet_agent(plain.model_copy(update={"cwd": root, "ended_at": T0}))
    machine.runs(proc(ROOT, 490, "claude"))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.runs(*[proc(pid, 1, "/usr/bin/tail -f run.log") for pid in (700, 701, 702, 703)])
    real = os.path.realpath(tree)
    inside = os.path.join(real, "src")  # as the system names it: one kind of separator
    machine.folders.update({700: inside, 701: real, 702: f"{real}-2", 703: str(root)})
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == [700, 701]


@pytest.mark.parametrize(
    ("folder", "left"), [("", []), ("packages/app", []), ("..", [700])], ids=["is", "holds", "in"]
)
def test_a_tree_a_live_agent_runs_in_says_nothing_of_the_ended_one(
    folder: str, left: list[int], machine: Machine, tmp_path: Path
) -> None:
    """A live agent with no worktree of its own runs in an ended one's, or in a folder of it
    (someone made it a project): what works there may be the live one's. The project's own
    folder, above every worktree, is no such case."""
    tree = tmp_path / "trees" / "coder-1"
    (tree / "packages" / "app").mkdir(parents=True)
    ends(agent(tree=tree), T0)
    live = agent("manager", KEY2, pid=600)
    with store_session() as store:
        store.upsert_fleet_agent(live.model_copy(update={"cwd": (tree / folder).resolve()}))
    machine.runs(proc(600, 490, "claude"), proc(700, 1, "/usr/bin/tail -f run.log"))
    machine.folders[700] = os.path.realpath(tree)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == left


@posix_only
def test_a_worktree_recorded_through_a_link_is_the_same_folder(
    machine: Machine, tmp_path: Path
) -> None:
    """The system names a working folder by its real path, as ``/private/tmp`` for ``/tmp``."""
    (tmp_path / "real" / "coder-1").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    ends(agent(tree=tmp_path / "link" / "coder-1"), T0)
    machine.runs(proc(700, 1, "/usr/bin/tail -f run.log"))
    machine.folders[700] = os.path.realpath(tmp_path / "real" / "coder-1")
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == [700]


def test_in_a_worktree_a_live_agent_has_now_it_is_the_live_ones(
    machine: Machine, tmp_path: Path
) -> None:
    tree = tmp_path / "coder-1"
    tree.mkdir()
    gone = agent(tree=tree)
    ends(gone, T0)
    agent("coder-2", KEY2, pid=600, tree=tree)
    machine.runs(proc(600, 490, "claude"), proc(700, 1, "tail -f run.log"))
    machine.folders[700] = os.path.realpath(tree)
    for _ in range(2):
        assert machine.tick(agent_tmp.GRACE) == [] and machine.left() == []


def test_what_a_noted_shell_started_and_left_between_ticks_is_its_groups(machine: Machine) -> None:
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "/bin/zsh -c x"))
    machine.tick()
    machine.exits(510)
    machine.runs(proc(511, 1, "/bin/bash loop.sh", pgid=510))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == [511]


def test_a_group_is_not_trusted_after_a_gap_in_the_ticks(machine: Machine) -> None:
    """Its number may be another's by then: the watcher was off for a while."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "/bin/zsh -c x"))
    machine.tick()
    machine.exits(ROOT, 510)
    ends(row, machine.now)
    machine.runs(proc(511, 1, "/bin/bash mine.sh", pgid=510))
    machine.tick(leftovers.GROUPS_KEPT + agent_tmp.GRACE)
    assert machine.left() == []


def test_a_group_number_used_again_is_another_group(machine: Machine) -> None:
    """Numbers can wrap within minutes on a busy machine: a group goes by its leader's start."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "/bin/zsh -c x"))
    machine.tick()
    machine.exits(510)
    machine.runs(replace(proc(510, 1, "/opt/pg/bin/postgres -D /x"), started=LATER))
    machine.runs(replace(proc(511, 1, "/opt/pg/bin/pgagent", pgid=510), started=LATER))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == []


def test_a_live_agents_tool_shell_that_gets_the_number_is_the_live_ones(machine: Machine) -> None:
    """Every tool shell leads a group of its own: an ended agent's number may be one's next."""
    gone, _live = agent(), agent("coder-2", KEY2, pid=600)
    machine.runs(
        proc(ROOT, 490, "claude"), proc(510, ROOT, "/bin/zsh -c x"), proc(600, 490, "claude")
    )
    machine.tick()
    machine.exits(ROOT, 510)
    ends(gone, machine.now)
    machine.runs(replace(proc(510, 600, "/bin/zsh -c make"), started=LATER))
    machine.tick()
    machine.runs(replace(proc(511, 510, "/bin/bash serve.sh", pgid=510), started=LATER))
    machine.exits(510)
    for _ in range(2):
        assert machine.tick() == []
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == [], "started by the live one's shell: its own"


# --- what is never said ------------------------------------------------------------------------

GRADLE = "/usr/bin/java -cp /h/g.jar org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.10"


@pytest.mark.parametrize(
    "command",
    [
        "/opt/homebrew/bin/tmux -L asq new-session -e AISQUARE_TMP_KEY=abcdef -s asq-x",
        "tmux: server",
        "SCREEN -dmS work",
        "/usr/bin/ssh-agent -s",
        "'ssh: /Users/me/.ssh/cm-x [mux]'",
        "ssh: /Users/me/.ssh/cm-x [mux]",
        "/opt/homebrew/bin/gpg-agent --daemon",
        GRADLE,
        "/usr/bin/java -cp /h/k.jar org.jetbrains.kotlin.daemon.KotlinCompileDaemon",
        "git fsmonitor--daemon run --detach --ipc-threads=8",
        "/usr/libexec/git-core/git credential-cache--daemon /Users/me/.cache/git/socket",
        "/usr/lib/git-core/git-credential-cache--daemon /x",
        "/opt/homebrew/bin/vfkit --cpus 4",
        "bazel(workspace) --batch=false",
        "/opt/podman/bin/gvproxy -mtu 1500",
        "/usr/bin/emacs --daemon",
        "/opt/homebrew/bin/emacs-30.1 -q --fg-daemon=work",
        "'/Applications/Visual Studio Code.app/Contents/MacOS/Electron'",
        "/Applications/Xcode.app/Contents/Developer/Applications/Simulator.app/Contents/MacOS/Sim",
        "/Applications/Xcode.app/Contents/MacOS/Xcode",
        "/Applications/Blender.app/Contents/Resources/Python.app/Contents/MacOS/Python -m idle",
        "/Users/me/Applications/PyCharm.app/Contents/MacOS/pycharm",
        "'/Users/me/.cache/puppeteer/Google Chrome for Testing.app/Contents/MacOS/Chrome'",
        "/usr/lib/firefox/firefox https://example.com/pull/1",
        "/opt/google/chrome/chrome http://localhost:5173",
        "/usr/share/code/code --wait /w/COMMIT_EDITMSG",
        "/usr/libexec/gnome-terminal-server",
        "alacritty",
        "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock",
        "/usr/libexec/UserEventAgent (Aqua)",
        "/usr/sbin/distnoted agent",
        "/Users/me/uv/tools/aisquare-cli/bin/python /Users/me/.local/bin/rlx service run",
        "'/Users/me/Library/Application Support/x/bin/python' '/Users/me/my bin/rlx' watch",
        "/venv/bin/python -P -m aisquare --quiet hook auto-stop 3df2 --after 305",
        "/v/bin/python -E -P -m aisquare.services.store_broker --dir /x --owner-pid 1",
        "/v/bin/python3.13 -X utf8 -m aisquare.services.tray_process --icon x",
        "rlx watch",
        "claude --session-id x",
        "/Users/me/.local/share/claude/versions/2.1.346 daemon",
        "node /opt/homebrew/bin/codex",
        "node --max-old-space-size=4096 /opt/n/@openai/codex/bin/codex.js",
    ],
)
def test_what_serves_more_than_its_agent_is_never_said(command: str, machine: Machine) -> None:
    """Orphaned, seen under the agent AND with its TMPDIR: every mark there is, and still not."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, command))
    machine.keys[510] = KEY
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    assert machine.tick(agent_tmp.GRACE) == [] and machine.tick() == []
    assert machine.left() == [] and notes() == []


def test_what_is_in_a_terminal_is_someones(machine: Machine) -> None:
    """The person may be at it: neither it nor what started it is a leftover."""
    row = agent()
    machine.runs(
        proc(ROOT, 490, "claude"),
        proc(510, ROOT, "/bin/bash outer.sh"),
        replace(proc(511, 510, "vim notes.md"), tty=True),
    )
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == []


def test_rlx_is_spared_by_every_name_it_is_started_as() -> None:
    """``rlx service run`` holds the tray and the phone: it is no one's leftover."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    names = {
        name
        for name, target in scripts["project"]["scripts"].items()
        if target == "aisquare.cli.app:main"
    }
    assert names == leftovers.PROGRAMS and "rlx" in names
    for name in names:
        assert leftovers.spared(proc(1, 1, f"/Users/me/.local/bin/{name} service run"))
        assert leftovers.spared(proc(1, 1, f"python3.13 -P /opt/{name} service run"))


@pytest.mark.parametrize(
    "command",
    [
        WATCH,
        "/opt/homebrew/Cellar/python@3.13/3.13.9/Frameworks/Python.framework/Versions/3.13/"
        "Resources/Python.app/Contents/MacOS/Python serve.py",
        "/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/"
        "Resources/Python.app/Contents/MacOS/Python -m http.server",
        "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/"
        "Versions/3.9/Resources/Python.app/Contents/MacOS/Python x.py",
        "/Applications/Xcode-beta.app/Contents/Developer/usr/bin/git daemon",
        "python3 /private/tmp/t/probe.py --root /Users/me/code/rlx",
        "/v/bin/python3 sweep.py /w/rlxs/rlx --every 5",
        "python3 -c 'import rlx' /opt/rlx",
        "tail -f /Users/me/code/rlx",
        "node /w/claude/server.js",
        "/w/codex/serve --port 1",
        "/usr/bin/tail -f /Applications/Safari.app/Contents/x.log",
        "/usr/bin/git daemon --base-path=/x",
        "/bin/bash /w/aisquare/rlx/watch.sh",
        "python3 -m pytest tests/test_tmux.py",
        "python3 -m aisquare_tools.serve",
        "/usr/bin/java -jar server.jar",
        "/usr/bin/ssh -N -L 8080:localhost:80 host",
        "versions/2.1.346 daemon",
        "/versions/2.1.346",
        "tail -f /w/.app/Contents.log",
        "node server.js --editor emacs",
    ],
)
def test_a_name_that_only_looks_like_one_of_those_is_still_a_leftover(command: str) -> None:
    """The program says what a process is: not an argument, nor a folder, with such a name. A
    framework Python, as ``ps`` shows Apple's and Homebrew's, runs from inside a ``Python.app``."""
    assert not leftovers.spared(proc(1, 1, command))


def test_nothing_above_a_live_agent_or_a_tmux_is_said(machine: Machine) -> None:
    """A leftover with a live agent, or a tmux, anywhere below it stays out whole. The live one
    runs through a wrapper no name says is an agent: that its row is live says so."""
    gone, _live = agent(), agent("coder-2", KEY2, pid=600)
    machine.runs(
        proc(ROOT, 490, "claude"),
        proc(510, ROOT, "/bin/bash outer.sh"),
        proc(600, 510, "/opt/house/bin/agent-wrapper"),
        proc(520, ROOT, "/bin/bash other.sh"),
        proc(521, 520, "tmux -S /private/tmp/s new-session -d"),
    )
    machine.tick()
    machine.exits(ROOT)
    ends(gone, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == []


def test_a_restarted_or_paused_agent_keeps_its_processes(machine: Machine) -> None:
    """A replacement has the same key, and a paused agent comes back to what it left."""
    old, paused = agent(), agent("coder-2", KEY2, pid=600)
    machine.runs(
        proc(ROOT, 490, "claude"),
        proc(510, ROOT, "sleep 999"),
        proc(600, 490, "claude"),
        proc(610, 600, "sleep 999"),
    )
    machine.tick()
    machine.exits(ROOT, 600)
    ends(old, machine.now)
    ends(paused, machine.now, paused=True)
    machine.runs(proc(501, 490, "claude"))
    agent(pid=501, created=machine.now + timedelta(seconds=5))
    for _ in range(3):
        assert machine.tick(agent_tmp.GRACE) == [] and machine.left() == []


def test_a_live_agents_orphans_are_its_own(machine: Machine) -> None:
    """Live by its row, though a newer row of its key has ended; or by its process, though its
    row says it ended."""
    agent()
    newer = agent("coder-9", pid=700, created=T0 + timedelta(minutes=9))
    ends(newer, T0 + timedelta(minutes=10))
    ended = agent("coder-2", KEY2, pid=600)
    ends(ended, T0)
    machine.runs(proc(ROOT, 490, "claude"), proc(510, 1, "python3 serve.py"))
    machine.runs(proc(600, 490, "claude"), proc(610, 1, "python3 serve.py"))
    machine.keys.update({510: KEY, 610: KEY2})
    for _ in range(3):
        assert machine.tick(agent_tmp.GRACE) == [] and machine.left() == []


def test_a_process_whose_parent_runs_is_not_a_leftover(machine: Machine) -> None:
    """Taken over by something that still runs (a person's shell, a debugger): not an orphan."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"), proc(80, 1, "-zsh"))
    machine.tick()
    machine.exits(ROOT)
    machine.runs(proc(510, 80, "sleep 999"))
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == []


def test_a_pid_used_again_is_another_process(machine: Machine) -> None:
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"))
    machine.tick()
    machine.exits(ROOT)
    machine.runs(replace(proc(510, 1, "sleep 999"), started=LATER))
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.left() == []


def test_an_unknown_key_and_a_launch_by_hands_are_not_the_fleets(machine: Machine) -> None:
    owner(KEY2, 4242, kind="launch")
    machine.runs(proc(700, 1, "python3 a.py"), proc(701, 1, "python3 b.py"))
    machine.keys.update({700: "zzzzzz", 701: KEY2})
    for _ in range(3):
        assert machine.tick(agent_tmp.GRACE) == [] and machine.left() == []


# --- when --------------------------------------------------------------------------------------


def test_the_wait_counts_from_the_agents_end_though_its_label_is_anothers_now(
    machine: Machine,
) -> None:
    """The watcher was off for hours, and the label went to a new agent: how long ago the old
    one ENDED is what counts, never how long ago a tick last saw it."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"))
    machine.tick()
    machine.now += timedelta(hours=8)
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.runs(proc(600, 490, "claude"))
    agent(key=KEY2, pid=600, created=machine.now + timedelta(seconds=5))
    assert machine.tick() == [], "one minute after it ended"
    [left] = machine.tick(agent_tmp.GRACE)
    assert left.label == "coder-1" and machine.left() == [510]


def test_a_line_the_board_did_not_take_is_tried_again(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_watch_script_left(machine)
    with monkeypatch.context() as off:
        off.setattr(orchestrator, "team_enabled", lambda: False)
        assert machine.tick(agent_tmp.GRACE) == [] and notes() == []
    with monkeypatch.context() as busy:

        def refuse(*args: object, **kwargs: object) -> None:
            raise RuntimeError("the store is busy")

        busy.setattr(team_service, "_emit", refuse)
        assert machine.tick() == []
    assert len(machine.tick()) == 1 and len(notes()) == 1


@pytest.mark.parametrize("body", ["{", "[]", '{"at": "x", "agents": {}}', '{"agents": 3}', ""])
def test_a_torn_ledger_is_an_empty_one(body: str, machine: Machine) -> None:
    path = leftovers.ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"))
    assert machine.tick() == []
    assert set(json.loads(path.read_text())["agents"][KEY]["procs"]) == {"510"}


def test_where_processes_cannot_be_read_nothing_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    assert leftovers.after_tick(T0) == [] and not leftovers.ledger_path().exists()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(leftovers, "_ps", lambda args: pytest.fail("ps on Windows"))
    assert REAL_LISTING() is None


# --- the Doctor's row --------------------------------------------------------------------------


@pytest.fixture
def now_is(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Doctor asks at the made-up machine's time."""

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return machine.now

    monkeypatch.setattr(diagnostics, "datetime", Clock)


def test_the_doctor_lists_them_in_words_with_no_command_and_no_button(
    machine: Machine, now_is: None
) -> None:
    assert diagnostics._check_left_behind() is None, "no watcher has noted anything: no row"
    a_watch_script_left(machine)
    row = diagnostics._check_left_behind()
    assert row is not None and row.status is CheckStatus.ok and row.detail.startswith("0 ")
    machine.tick(agent_tmp.GRACE)
    before = leftovers.ledger_path().read_text()

    row = diagnostics._check_left_behind()
    assert row is not None and row.name == "left behind by agents"
    assert row.notice and row.status is CheckStatus.ok, "worth seeing: nothing failed"
    assert row.detail == (
        f"2 processes still running. coder-1 in {PROJECT}: bash (process 511, for 2 days 18 "
        "hours) and awk (process 512, for 2 days 18 hours)"
    )
    assert row.fix is not None and "ends none" in row.fix
    assert not names_a_command(row.detail + row.fix)
    assert ui_way(row, {}, manager="manager") == row.fix, "said as it is: no Ask button"
    assert onboarding.fix_commands([row]) == []
    assert leftovers.ledger_path().read_text() == before, "a look writes nothing"


def test_asqs_doctor_shows_it_above_the_fold_and_counts_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The mark beside Doctor counts what fails or warns, by status (``app``'s
    ``_show_doctor_findings``): a notice is neither, and is no passing check either."""
    row = diagnostics._notice("left behind by agents", "2 processes still running.", "rlx lists.")
    fine, bad = diagnostics._ok("store", "readable"), diagnostics._warn("fleet", "slow", "wait")
    assert row.status not in (CheckStatus.warn, CheckStatus.fail)
    assert problems_first([row, fine, bad]) == ([bad], [fine]) and notices([fine, row]) == [row]

    class Host(App[None]):
        def compose(self) -> ComposeResult:
            yield DoctorView(refresh=lambda cwd: [])

    shown = {}

    async def go() -> None:
        host = Host()
        async with host.run_test(size=(100, 40)) as pilot:
            view = host.query_one(DoctorView)
            for name, checks in {"alone": [row, fine], "beside": [fine, row, bad]}.items():
                view.show(checks)
                await pilot.pause()
                shown[name] = str(view.query_one("#doctor-report", Static).render()).rstrip("\n")
                assert view.query_one("#doctor-passed", Collapsible).title == "1 passed"
                assert not view.fixes and not view.asks

    asyncio.run(go())
    said = "• left behind by agents: 2 processes still running.\n    → rlx lists."
    assert shown["alone"] == f"No problems found.\n\n{said}"
    alone = report_above_the_fold([fine, row], {})
    green = [alone.plain[span.start : span.end] for span in alone.spans if span.style == "green"]
    assert green == ["No problems found."] and not alone.style, "its colour ends with its line"
    assert shown["beside"] == f"⚠ fleet: slow\n    → wait\n{said}", "below what needs a person"

    assert report_above_the_fold([fine], {}).plain == "No problems found."
    assert report_above_the_fold([], {}).plain == "(no checks yet)"
    emit_doctor([row, fine])
    assert capsys.readouterr().out == f"{said}\n✓ store: readable\n", "and at a shell"


def test_the_row_names_five_and_counts_the_rest() -> None:
    many = leftovers.Left("k", PROJECT, "coder-1", tuple(proc(n, 1, "sleep 9") for n in range(4)))
    more = leftovers.Left("l", OTHER, "coder-2", tuple(proc(n, 1, "awk x") for n in range(10, 14)))
    last = leftovers.Left("m", OTHER, "coder-3", (proc(20, 1, "tail -f x"),))
    said = leftovers.row_said([many, more, last], {PROJECT: "shop"})
    assert said.startswith("9 processes still running. coder-1 in shop: sleep (process 0, ")
    assert "coder-2 in a project: awk (process 10, " in said and "process 11" not in said
    assert said.endswith("; and 4 more") and "coder-3" not in said


def test_a_look_that_fails_says_nothing(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    a_watch_script_left(machine)

    def broken(now: datetime) -> None:
        raise RuntimeError("the store is busy")

    monkeypatch.setattr(leftovers, "found_now", broken)
    assert diagnostics._check_left_behind() is None


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (5, "1 minute"),
        (59 * 60, "59 minutes"),
        (3600, "1 hour"),
        (86_399, "23 hours"),
        (86_400, "1 day"),
        (AGE, "2 days 18 hours"),
    ],
)
def test_ages_in_words(seconds: int, said: str) -> None:
    assert leftovers.age_said(seconds) == said


# --- reading -----------------------------------------------------------------------------------


def test_the_listing_is_read_with_its_start_as_procs_writes_it() -> None:
    text = (
        "  511     1   510 ??       2-18:00:00 Sat Dec 12 10:00:00 2026     /bin/bash /a b  log\n"
        "  512     1   512 ttys004       05:09 Sat Dec 12 10:00:00 2026     -zsh\n"
        "  513     1   513 ?             05:09 Sat Dec 12 10:00:00 2026     sleep 9\n"
        "  7 x 7 ?? 05:09 Sat Dec 12 10:00:00 2026 torn\n"
        "\n"
    )
    bash, shell, linux = leftovers.parse(text)
    assert bash == leftovers.Proc(511, 1, 510, AT, ("/bin/bash", "/a", "b", "log"), elapsed=AGE)
    assert bash.name == "bash" and shell.name == "zsh"
    assert (bash.tty, shell.tty, linux.tty) == (False, True, False)


@posix_only
def test_only_the_environments_own_tmpdir_says_whose_a_process_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Not an argument or another variable that names one, nor another home's, nor the outer
    directory a launch from inside an agent keeps beside its own, nor any other."""
    monkeypatch.setattr(paths, "agent_tmp_root", lambda: tmp_path / "a home" / "tmp")
    own = str(paths.agent_tmp_dir(KEY))
    started = {
        700: (("srv", "-e", f"TMPDIR={own}"), {"HOME": "/Users/me"}),
        701: (("python3", "serve.py"), {"HOME": "/Users/me", "TMPDIR": own}),
        702: (("python3", "other.py"), {"TMPDIR": f"/Users/me/elsewhere/tmp/{KEY}"}),
        703: (("python3", "plain.py"), {"AISQUARE_OUTER_TMPDIR": own, "TMPDIR": "/var/x/T/"}),
        704: (("python3", "odd.py"), {"FOO": f"x TMPDIR={own}", "TMPDIR": "/var/x/T/"}),
        705: (("python3", "odd.py"), {"FOO": f"x TMPDIR={own}"}),
        706: (("/bin/bash", "x.sh"), {}),
    }
    said = {pid: procs.Invocation(*each) for pid, each in started.items()}
    monkeypatch.setattr(procs, "invocation", lambda pid: said.get(pid))
    asked = [proc(pid, 1, "x") for pid in (*started, 799)]
    assert leftovers._keys_carried(asked) == {701: KEY}
    assert leftovers._keys_carried([]) == {}


def test_the_arguments_are_the_kernels_not_a_lines_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ps`` writes them as one line: a program with a space in its path would be another."""
    line = "  511 1 511 ?? 05:09 Sat Dec 12 10:00:00 2026 /A pp/python /x/rlx service run\n"
    line += "  512 1 512 ?? 05:09 Sat Dec 12 10:00:00 2026 /bin/bash gone.sh\n"
    monkeypatch.setattr(leftovers, "_listing", lambda: line)
    monkeypatch.setattr(procs, "inspect", lambda pid: procs.ProcInfo(1, AT, ""))
    exact = procs.Invocation(("/A pp/python", "/x/rlx", "service", "run"), {})
    monkeypatch.setattr(procs, "invocation", lambda pid: exact if pid == 511 else None)
    table = leftovers._table()
    assert table is not None
    assert table[511].argv == exact.argv and leftovers.spared(table[511])
    assert table[512].argv == ("/bin/bash", "gone.sh"), "unread: the line's words"


# --- real processes ----------------------------------------------------------------------------

ORPHAN = """
import subprocess, sys
child = subprocess.Popen(
    sys.argv[1:], start_new_session=True,
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
print(child.pid, flush=True)
"""
"""Starts a process in a session of its own, says its pid once it runs, and exits."""

SLEEPS = (sys.executable, "-c", "import time; time.sleep(120)")


@pytest.fixture
def strays(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., int]]:
    """Start real orphans, each in a session of its own: ``strays(env)`` is its pid. The listing
    the module reads holds them alone; every one is gone when the test ends."""
    started: list[int] = []

    def start(env: dict[str, str], *argv: str, cwd: Path | None = None) -> int:
        done = subprocess.run(
            [sys.executable, "-c", ORPHAN, *(argv or SLEEPS)],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        started.append(int(done.stdout))
        return started[-1]

    def mine() -> str | None:
        """The real listing's lines of ours, each an orphan: a container's own init, or a
        runner that takes orphans in, may have them instead of pid 1."""
        lines = []
        for line in (REAL_LISTING() or "").splitlines():
            words = line.split(None, 2)
            if words and words[0].isdigit() and int(words[0]) in started:
                lines.append(f"{words[0]} 1 {words[2]}")
        return "\n".join(lines) + "\n" if lines else None

    monkeypatch.setattr(leftovers, "_listing", mine)
    yield start
    for pid in started:
        if procs.alive(pid):
            os.kill(pid, signal.SIGTERM)
    until = time.monotonic() + 10
    while any(procs.alive(pid) for pid in started) and time.monotonic() < until:
        time.sleep(0.02)
    assert not [pid for pid in started if procs.alive(pid)]


@posix_only
def test_a_job_a_really_launched_agent_left_is_found_by_what_it_inherited(
    runner: CliRunner,
    work_dir: Path,
    spy: dict[str, Any],
    strays: Callable[..., int],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The everyday leak: a job started in the background by a command that ended before any
    tick. Its environment is the one a real launch hands its agent, the key set only where a
    fleet window has it: on the launcher. From the real ``ps`` to the line, and it runs on."""
    monkeypatch.setattr(agent_tmp, "MAX_BYTES", 10_000)  # a test's home is longer than any real
    monkeypatch.setenv("AISQUARE_LAUNCH_ID", "")
    inherited = {}
    for key in (KEY, KEY2):
        monkeypatch.setenv(TMP_KEY_ENV, key)
        launched = runner.invoke(app, ["launch", "coder"])
        assert launched.exit_code == 0, launched.output
        inherited[key] = {str(k): str(v) for k, v in spy["env"].items()}
        assert TMP_KEY_ENV not in inherited[key], "the launch keeps the key to itself"
        found = agent_tmp.read_owner(key)
        assert found is not None and found.kind == "fleet"
    (tmp_path / "board").mkdir()
    with store_session() as store:
        store.onboard_project(ProjectInfo(id=PROJECT, root=tmp_path / "board"))
    gone = agent(pid=99_999_990)  # the launcher here is this test: the agents' own are not
    agent("coder-2", KEY2, pid=99_999_991)
    ends(gone, T0)

    left = strays(inherited[KEY])
    odd = {k: v for k, v in inherited[KEY].items() if k != "TMPDIR"}
    odd["FOO"] = f"x TMPDIR={inherited[KEY]['TMPDIR']}"  # its value names one: it is not one
    strays(odd)
    strays({**odd, "TMPDIR": str(tmp_path)})
    strays(inherited[KEY2])  # a live agent's
    strays({k: v for k, v in os.environ.items() if k not in ("TMPDIR", TMP_KEY_ENV)})

    [said] = leftovers.after_tick(T0 + agent_tmp.GRACE)
    assert said.label == "coder-1" and [each.pid for each in said.procs] == [left]
    assert len(notes()) == 1 and procs.alive(left), "said, and still running"


@posix_only
def test_a_system_program_left_in_the_agents_worktree_is_found_by_where_it_works(
    strays: Callable[..., int], tmp_path: Path
) -> None:
    """``sleep`` is the system's own: macOS shows its environment to no one, and here it
    names no agent; nor did a tick see it. Its working folder is read all the same."""
    board, tree = tmp_path / "board", tmp_path / "coder-1"
    board.mkdir()
    tree.mkdir()
    with store_session() as store:
        store.onboard_project(ProjectInfo(id=PROJECT, root=board))
    gone = agent(pid=99_999_990, tree=tree)
    ends(gone, T0)
    sleep = shutil.which("sleep", path="/bin:/usr/bin")
    assert sleep is not None
    env = {"PATH": "/usr/bin:/bin"}
    left, beside = (strays(env, sleep, "120", cwd=at) for at in (tree, board))

    assert process_table.working_dirs([left, beside]) == {
        left: os.path.realpath(tree),
        beside: os.path.realpath(board),
    }
    [said] = leftovers.after_tick(T0 + agent_tmp.GRACE)
    assert [each.pid for each in said.procs] == [left]
    assert procs.alive(left) and procs.alive(beside)


# --- from the watcher's tick -------------------------------------------------------------------


def test_every_tick_looks_before_the_owner_records_are_swept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    monkeypatch.setattr(leftovers, "after_tick", lambda now: order.append("leftovers"))
    monkeypatch.setattr(agent_tmp, "sweep_ended", lambda: order.append("sweep"))
    fleet = Fleet(agents=[])
    watcher = watch_service.Watcher(
        WatchSettings(auto_stop=False),
        needs_sources=lambda: replace(_sources(fleet), list_projects=list),
        stale=False,
        tidy=False,
    )
    watcher.tick(T0)
    watcher.tick(T0 + TICK)
    assert order == ["leftovers", "sweep"] * 2

    def broken(now: datetime) -> None:
        raise RuntimeError("the store is busy")

    monkeypatch.setattr(leftovers, "after_tick", broken)
    assert watcher.tick(T0 + 2 * TICK).at == T0 + 2 * TICK, "a look that raises costs nothing"
