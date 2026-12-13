"""FS1: the background processes an ended agent left running are found, and ended.

One agent's watch script ran for 2 days 18 hours after it, unseen. The watcher's tick notes what
each live fleet agent runs, and once the agent has ended for good it ends what is still there
(``services.leftovers``). What must never happen is the other mistake: ending something that is
not an agent's leftover, first of all the fleet's tmux server, which is an orphan, whose command
line names an agent's key, and which holds every agent of every project.

The rules are asked of process tables written here. The ending is real, of processes this file
starts, and the listing it reads is cut down to those (:func:`strays`): no test can see, let
alone signal, anything else on this machine. The suite's own fixture
(``conftest.unread_file_events``) makes every other test read no process at all.
"""

from __future__ import annotations

import json
import os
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

from aisquare.core import instance_scan, procs
from aisquare.core.config import WatchSettings
from aisquare.core.spawn import TMP_KEY_ENV
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo, TeamSession
from aisquare.services import agent_tmp, leftovers
from aisquare.services import team as team_service
from aisquare.services import watch as watch_service
from tests.test_remote_needs import Fleet, _sources

REAL_LISTING = leftovers._listing
T0 = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
TICK = timedelta(minutes=1)
PROJECT = "prj_leftovers0001"
OTHER = "prj_leftovers0002"
KEY, KEY2 = "abcdef", "ghijkl"
AT = "Sat Dec 12 10:00:00 2026"
ROOT = 500
"""The agent's own process."""

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="Windows runs no fleet")


def proc(pid: int, ppid: int, command: str, *, pgid: int | None = None) -> leftovers.Proc:
    return leftovers.Proc(pid, ppid, pid if pgid is None else pgid, AT, command)


class Machine:
    """A machine of this file's own: its processes, what they carry, and what was ended."""

    def __init__(self) -> None:
        self.procs: dict[int, leftovers.Proc] = {}
        self.keys: dict[int, str] = {}
        self.ended: list[int] = []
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

    def tick(self, after: timedelta = TICK) -> list[leftovers.Ended]:
        self.now += after
        return leftovers.after_tick(self.now)

    def end(self, targets: Any) -> list[leftovers.Proc]:
        found = list(targets)
        self.ended += sorted(each.pid for each in found)
        self.exits(*[each.pid for each in found])
        return found


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    here = Machine()
    monkeypatch.setattr(leftovers, "_table", lambda: dict(here.procs))
    monkeypatch.setattr(
        leftovers,
        "_keys_carried",
        lambda asked: {each.pid: here.keys[each.pid] for each in asked if each.pid in here.keys},
    )
    monkeypatch.setattr(leftovers, "_end", here.end)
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
) -> FleetAgent:
    """A live fleet agent whose own process is ``pid``, and the owner record its launch wrote."""
    row = FleetAgent(
        id=f"agt_{project[-4:]}{label}{created:%H%M}{key}",
        project_id=project,
        label=label,
        role="coder",
        pane_id=f"%{pid}",
        cwd=Path("/work"),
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


def with_a_watch_script(machine: Machine) -> None:
    """The incident: the agent's tool shell runs a script that pipes into an awk."""
    machine.runs(
        proc(ROOT, 490, "claude --session-id x", pgid=ROOT),
        proc(510, ROOT, "/bin/zsh -c source snapshot.sh"),
        proc(511, 510, WATCH, pgid=510),
        proc(512, 511, "awk !seen[$0]++", pgid=510),
    )


# --- the incident ------------------------------------------------------------------------------


def test_what_an_ended_agent_left_running_is_ended_and_said(machine: Machine) -> None:
    """The leaked script, whose programs are macOS's own and so show no environment: it was seen
    under the agent, which is enough."""
    row = agent()
    with_a_watch_script(machine)
    assert machine.tick() == [] and notes() == []

    machine.exits(ROOT, 510)  # the agent and its tool's shell; the script lives on, an orphan
    ends(row, machine.now)
    assert machine.tick() == [], "not yet: a restart may follow"
    [ended] = machine.tick(agent_tmp.GRACE)

    assert machine.ended == [511, 512]
    assert ended.said() == "rlx ended 2 background processes coder-1 left running (bash, awk)."
    [note] = notes()
    assert note.text == ended.said() and note.to_role is None and note.session_id is None
    assert "watch.sh" not in note.text, "a command line may hold a secret: never on the board"
    manager = TeamSession(
        id="aaaa1111-0000-0000-0000-000000000138",
        project_id=PROJECT,
        role="manager",
        started_at=T0,
        last_seen_at=T0,
    )
    assert team_service.wake_class(note, manager) == "info", "it wakes no one"
    assert machine.tick() == [] and len(notes()) == 1
    assert json.loads(leftovers.ledger_path().read_text())["agents"] == {}


def test_every_project_and_a_restarted_watcher(machine: Machine) -> None:
    """The ledger is on disk: nothing is kept in this process between two ticks."""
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
    ended = machine.tick(agent_tmp.GRACE)
    assert [(each.project, each.label) for each in ended] == [
        (PROJECT, "coder-1"),
        (OTHER, "tester-1"),
    ]
    assert len(notes(PROJECT)) == len(notes(OTHER)) == 1
    assert notes()[0].text == "rlx ended 1 background process coder-1 left running (sleep)."


def test_a_process_that_carries_the_key_is_ended_though_no_tick_saw_it(machine: Machine) -> None:
    """Started and left between two ticks: its environment says whose it is."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.runs(proc(700, 1, "python3 serve.py"))
    machine.keys[700] = KEY
    machine.tick(agent_tmp.GRACE)
    assert machine.ended == [700]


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
    assert machine.ended == [511]


def test_a_group_is_not_trusted_after_a_gap_in_the_ticks(machine: Machine) -> None:
    """Its number may be another's by then: the watcher was off for a while."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "/bin/zsh -c x"))
    machine.tick()
    machine.exits(ROOT, 510)
    ends(row, machine.now)
    machine.runs(proc(511, 1, "/bin/bash mine.sh", pgid=510))
    machine.tick(leftovers.GROUPS_KEPT + agent_tmp.GRACE)
    assert machine.ended == []


# --- what is never ended -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "/opt/homebrew/bin/tmux -L asq new-session -e AISQUARE_TMP_KEY=abcdef -s asq-x",
        "tmux: server",
        "/usr/bin/ssh-agent -s",
        "/opt/homebrew/bin/gpg-agent --daemon",
        "/Applications/Visual Studio Code.app/Contents/MacOS/Electron",
        "/System/Library/CoreServices/Dock.app/Contents/MacOS/Dock",
        "/usr/libexec/UserEventAgent (Aqua)",
        "/usr/sbin/distnoted agent",
        "/Users/me/uv/tools/aisquare-cli/bin/python /Users/me/.local/bin/rlx service run",
        "/venv/bin/python -P -m aisquare --quiet hook auto-stop 3df2 --after 305",
        "rlx watch",
        "claude --session-id x",
        "/Users/me/.local/share/claude/versions/2.1.346 daemon",
        "node /opt/homebrew/bin/codex",
    ],
)
def test_what_serves_more_than_its_agent_is_never_ended(command: str, machine: Machine) -> None:
    """Orphaned, seen under the agent AND carrying its key: every mark there is, and still not."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, command))
    machine.keys[510] = KEY
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    machine.tick()
    assert machine.ended == [] and notes() == []


def test_rlx_is_protected_by_every_name_it_is_started_as() -> None:
    """``rlx service run`` holds the tray and the phone: a name missing here would end it."""
    pyproject = Path(__file__).parents[1] / "pyproject.toml"
    scripts = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    names = {
        name
        for name, target in scripts["project"]["scripts"].items()
        if target == "aisquare.cli.app:main"
    }
    assert names == instance_scan.PROGRAMS and "rlx" in names
    for name in names:
        assert leftovers.protected(proc(1, 1, f"/Users/me/.local/bin/{name} service run"))
        assert leftovers.protected(proc(1, 1, f"python3.13 -P /opt/{name} service run"))


def test_a_name_that_only_holds_rlxs_is_no_protection() -> None:
    """A path under this very repository names aisquare: a leaked script there is a leak."""
    assert not leftovers.protected(proc(1, 1, "/bin/bash /w/aisquare/rlx/watch.sh"))
    assert not leftovers.protected(proc(1, 1, "python3 -m pytest tests/test_tmux.py"))


def test_nothing_above_a_live_agent_or_a_tmux_is_ended(machine: Machine) -> None:
    """A leftover with a live agent, or a tmux, anywhere below it stays whole. The live
    one runs through a wrapper no name says is an agent: that its row is live says so."""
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
    assert machine.ended == []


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
        machine.tick(agent_tmp.GRACE)
    assert machine.ended == []


def test_a_live_agents_orphans_are_left_alone(machine: Machine) -> None:
    agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, 1, "python3 serve.py"))
    machine.keys[510] = KEY
    for _ in range(3):
        machine.tick(agent_tmp.GRACE)
    assert machine.ended == []


def test_a_process_whose_parent_runs_is_not_a_leftover(machine: Machine) -> None:
    """Taken over by something that still runs (a person's shell, a debugger): not an orphan."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"), proc(80, 1, "-zsh"))
    machine.tick()
    machine.exits(ROOT)
    machine.runs(proc(510, 80, "sleep 999"))
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.ended == []


def test_a_pid_used_again_is_another_process(machine: Machine) -> None:
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"))
    machine.tick()
    machine.exits(ROOT)
    machine.runs(replace(proc(510, 1, "sleep 999"), started="Sat Dec 12 12:00:30 2026"))
    ends(row, machine.now)
    machine.tick(agent_tmp.GRACE)
    assert machine.ended == []


def test_another_homes_key_and_a_launch_by_hands_are_not_this_fleets(machine: Machine) -> None:
    owner(KEY2, 4242, kind="launch")
    machine.runs(proc(700, 1, "python3 a.py"), proc(701, 1, "python3 b.py"))
    machine.keys.update({700: "zzzzzz", 701: KEY2})
    for _ in range(3):
        machine.tick(agent_tmp.GRACE)
    assert machine.ended == []


def test_an_agent_whose_label_is_anothers_now_still_leaves_nothing(machine: Machine) -> None:
    """Its row heads nothing any more; what the ticks noted still says whose the process is."""
    row = agent()
    machine.runs(proc(ROOT, 490, "claude"), proc(510, ROOT, "sleep 999"))
    machine.tick()
    machine.exits(ROOT)
    ends(row, machine.now)
    machine.runs(proc(600, 490, "claude"))
    agent(key=KEY2, pid=600, created=machine.now + timedelta(seconds=5))
    machine.tick()
    assert machine.ended == []
    machine.tick(agent_tmp.GRACE)
    assert machine.ended == [510]


@pytest.mark.parametrize("body", ["{", "[]", '{"at": "x", "agents": {}}', '{"agents": 3}', ""])
def test_a_torn_ledger_is_an_empty_one(body: str, machine: Machine) -> None:
    path = leftovers.ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    agent()
    with_a_watch_script(machine)
    assert machine.tick() == []
    assert set(json.loads(path.read_text())["agents"][KEY]["procs"]) == {"510", "511", "512"}


def test_where_processes_cannot_be_read_nothing_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    assert leftovers.after_tick(T0) == [] and not leftovers.ledger_path().exists()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(leftovers, "_ps", lambda args: pytest.fail("ps on Windows"))
    assert REAL_LISTING() is None


# --- reading -----------------------------------------------------------------------------------


def test_the_listing_is_read_with_its_start_as_procs_writes_it() -> None:
    text = (
        "  511     1   510 Sat Dec 12 10:00:00 2026     /bin/bash /tmp/a b/watch.sh  log\n"
        "  7 x 7 Sat Dec 12 10:00:00 2026 torn\n"
        "\n"
    )
    [found] = leftovers.parse(text)
    assert found == leftovers.Proc(511, 1, 510, AT, "/bin/bash /tmp/a b/watch.sh  log")
    assert found.name == "bash"
    assert proc(1, 1, "-zsh").name == "zsh"


def test_only_the_environment_says_a_key_never_the_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fleet's tmux server names a key in its arguments (``-e``), and is no agent's."""
    monkeypatch.setattr(sys, "platform", "darwin")
    named = proc(700, 1, f"srv -e {TMP_KEY_ENV}={KEY} run")
    carries = proc(701, 1, "python3 serve.py")
    text = (
        f"  700 {named.command} HOME=/Users/me TERM=xterm\n"
        f"  701 {carries.command} HOME=/Users/me {TMP_KEY_ENV}={KEY2} TERM=xterm\n"
        f"  702 other {TMP_KEY_ENV}={KEY}\n"
    )
    monkeypatch.setattr(leftovers, "_ps", lambda args: text)
    assert leftovers._keys_carried([named, carries]) == {701: KEY2}
    assert leftovers._keys_carried([]) == {}


# --- ending real processes ---------------------------------------------------------------------

ORPHAN = """
import subprocess, sys
child = subprocess.Popen(
    [sys.executable, "-c", sys.argv[1]], start_new_session=True,
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
)
child.stdout.readline()
print(child.pid, flush=True)
"""
"""Starts a process in a session of its own, waits until it is ready, says its pid and exits."""

SLEEPS = "import time; print('up', flush=True); time.sleep(120)"
STUBBORN = (
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "print('up', flush=True); time.sleep(120)"
)


@pytest.fixture
def strays(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., int]]:
    """Start real orphans, each in a session of its own: ``strays(code, key=…)`` is its pid.
    The listing the module reads holds them alone; every one is gone when the test ends."""
    started: list[int] = []

    def start(code: str = SLEEPS, *, key: str | None = None) -> int:
        env = {name: value for name, value in os.environ.items() if name != TMP_KEY_ENV}
        if key is not None:
            env[TMP_KEY_ENV] = key
        done = subprocess.run(
            [sys.executable, "-c", ORPHAN, code],
            env=env,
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
            os.kill(pid, leftovers._KILL)
    until = time.monotonic() + 10
    while any(procs.alive(pid) for pid in started) and time.monotonic() < until:
        time.sleep(0.02)
    assert not [pid for pid in started if procs.alive(pid)]


@posix_only
def test_a_real_orphan_that_carries_the_key_is_ended_and_its_neighbours_are_not(
    strays: Callable[..., int], tmp_path: Path
) -> None:
    """From the real ``ps`` to the real signal: the one whose agent is gone, not a live agent's
    and not one with no mark."""
    with store_session() as store:
        store.onboard_project(ProjectInfo(id=PROJECT, root=tmp_path))
    gone = agent(pid=99_999_990)
    agent("coder-2", KEY2, pid=99_999_991)
    ends(gone, T0)
    leaked, live, plain = strays(key=KEY), strays(key=KEY2), strays()
    [ended] = leftovers.after_tick(T0 + agent_tmp.GRACE)
    assert ended.label == "coder-1" and len(ended.names) == 1
    assert not procs.alive(leaked)
    assert procs.alive(live) and procs.alive(plain)


@posix_only
def test_one_that_ignores_the_ask_is_killed(
    strays: Callable[..., int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leftovers, "TERM_WAIT_S", 0.1)
    pid = strays(STUBBORN)
    table = leftovers._table()
    assert table is not None
    assert [each.pid for each in leftovers._end([table[pid]])] == [pid]
    assert not procs.alive(pid)


@posix_only
def test_no_signal_goes_to_a_pid_that_is_another_process_now(strays: Callable[..., int]) -> None:
    pid = strays()
    table = leftovers._table()
    assert table is not None
    leftovers._end([replace(table[pid], started=AT)])
    assert procs.alive(pid)
    itself = leftovers.Proc(os.getpid(), 1, 1, AT, "python")
    assert not leftovers._still(itself) and not leftovers._still(proc(1, 1, "launchd"))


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
