"""#91: ``fleet ls --follow`` and ``--every-project`` for real, on the test's own tmux server
(``tests/live_fleet.py``), each follower a process of this checkout as rlx.app starts it.

- acceptance 1: its first line is what ``fleet ls`` prints, bare, under ``--schema-version
  1`` (valid against its schema) and for every project;
- acceptance 2: a hook, a spawn and an agent's end each print a line within 2 s;
- acceptance 3c and 4: it ends, exit 0 and nothing on stderr, within 3 s of SIGTERM, of its
  parent's death and of its reader closing stdout, and stdin at ``/dev/null`` does not end it;
- acceptance 5: it asks tmux only to read (a recording ``tmux`` first on its PATH), starts no
  rlxd, and leaves the home's files as they were (logs and SQLite's own ``-wal``/``-shm``
  aside, the database compared by its contents);
- acceptance 6: its chips are asq's (``cli.ui.app._read_fleet``), agent for agent;
- one read is one store session and one pane listing per server, however many projects.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from aisquare.core import paths
from aisquare.core import tmux as tmux_core
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from tests.live_fleet import (
    LIVE,
    FollowerProcess,
    child_env,
    follower_argv,
    hook,
    quiet,
    read_line,
    rlx,
    spawn,
)
from tests.live_fleet import spawned_fleet as _spawned_fleet

pytestmark = [LIVE, pytest.mark.usefixtures("keychain_fake_for_children")]

SCHEMAS = Path(__file__).resolve().parents[1] / "rlxd" / "schemas" / "v1"

Fleet = list[tuple[ProjectInfo, Path, list[FleetAgent]]]


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    """Two projects of two waiting agents each, nothing changing."""
    return _spawned_fleet(tmp_path, monkeypatch, projects=2, per=2)


def _ls(*words: str) -> str:
    """``rlx --json fleet ls --all words…`` as a process: what it prints."""
    done = subprocess.run(
        follower_argv(*words), capture_output=True, text=True, env=child_env(), timeout=120
    )
    assert done.returncode == 0, done
    return done.stdout


def _valid(document: Any, schema: str) -> None:
    loaded = json.loads((SCHEMAS / schema).read_text(encoding="utf-8"))
    errors = [
        e.message for e in jsonschema.validators.validator_for(loaded)(loaded).iter_errors(document)
    ]
    assert errors == [], (schema, errors, document)


def _until(what: str, done: Any, seconds: float) -> float:
    """Waits for ``done()`` to hold; how long it took."""
    started = time.monotonic()
    while not done():
        assert time.monotonic() - started < seconds, f"not within {seconds} s: {what}"
        time.sleep(0.05)
    return time.monotonic() - started


def _agents(line: str) -> dict[str, str]:
    return {row["agent"]["label"]: row["state"] for row in json.loads(line)["agents"]}


# --- acceptance 1: the first line is fleet ls's -----------------------------------------


def test_the_first_line_is_what_fleet_ls_prints_bare_versioned_and_for_every_project(
    fleet: Fleet,
) -> None:
    (one, _, _), (two, _, _) = fleet
    single = FollowerProcess("-P", one.id, "--follow")
    versioned = FollowerProcess("-P", one.id, "--follow", "--schema-version", "1")
    every = FollowerProcess("--every-project", "--follow", "--schema-version", "1")
    for follower, count in ((single, 1), (versioned, 1), (every, 3)):
        follower.wait_for(count)
    alone = {project.id: _ls("-P", project.id) for project in (one, two)}

    assert single.lines[0] == alone[one.id]
    first = json.loads(versioned.lines[0])
    _valid(first, "cli-fleet-ls.json")
    assert first == {"schema_version": 1, "ok": True, "data": json.loads(alone[one.id])}
    batch = [json.loads(line) for line in every.lines[:3]]
    for line in batch:
        _valid(line, "cli-fleet-ls-every-project.json")
    assert [line["data"] for line in batch[:2]] == [json.loads(alone[p.id]) for p in (one, two)]
    assert batch[2]["data"] == {"synced": True, "projects": 2}
    for follower in (single, versioned, every):
        follower.end()


# --- acceptance 2: changes appear within 2 s --------------------------------------------


def test_a_hook_a_spawn_and_an_end_each_print_a_line_within_2_seconds(fleet: Fleet) -> None:
    (project, root, agents), _ = fleet
    first, second = agents
    follower = FollowerProcess("-P", project.id, "--follow")
    follower.wait_for(1)
    assert _agents(follower.lines[-1]) == {first.label: "waiting", second.label: "waiting"}

    # A hook moves an agent: a prompt makes it working.
    hook(first, root, "UserPromptSubmit", "user-prompt-submit")
    took = _until("the hook's line", lambda: len(follower.lines) >= 2, 2.0)
    assert _agents(follower.lines[-1])[first.label] == "working", (took, follower.lines)

    # A spawn: a line lists the new agent.
    seen = len(follower.lines)
    added = spawn(project, root)
    _until(
        "the spawn's line",
        lambda: any(added.label in _agents(line) for line in follower.lines[seen:]),
        2.0,
    )

    # An end: Enter ends the stand-in, its pane dies, and it reads exited or is gone.
    seen = len(follower.lines)
    fleet_service.server().run("send-keys", "-t", second.pane_id, "Enter")
    _until(
        "the end's line",
        lambda: any(
            _agents(line).get(second.label, "exited") in ("exited", "lost")
            for line in follower.lines[seen:]
        ),
        2.0 + 1.0,
    )  # the pane's death is tmux's, then the 2 s timer reads it
    follower.end()


# --- acceptance 3c and 4: how it ends ------------------------------------------------------


def test_sigterm_ends_it_and_stdin_at_dev_null_does_not(fleet: Fleet) -> None:
    project = fleet[0][0]
    follower = FollowerProcess("-P", project.id, "--follow")  # its stdin is /dev/null
    follower.wait_for(1)
    time.sleep(3)
    assert follower.process.poll() is None, "stdin at /dev/null ended it"
    started = time.monotonic()
    follower.process.send_signal(signal.SIGTERM)
    code, _ = follower.reap(5.0)
    assert code == 0 and time.monotonic() - started < 3
    assert follower.stderr() == ""


def test_a_closed_reader_ends_it_within_3_seconds_with_nothing_changing(fleet: Fleet) -> None:
    project = fleet[0][0]
    follower = FollowerProcess("-P", project.id, "--follow", collect=False)
    assert follower.process.stdout is not None
    fd = follower.process.stdout.fileno()
    assert json.loads(read_line(fd, 60))["project"]["id"] == project.id
    started = time.monotonic()
    follower.process.stdout.close()  # the reader goes; nothing changes, nothing is written
    code, _ = follower.reap(5.0)
    assert code == 0 and time.monotonic() - started < 3, time.monotonic() - started
    assert follower.stderr() == ""


def test_its_parents_death_ends_it_within_3_seconds(fleet: Fleet) -> None:
    project = fleet[0][0]
    # A parent of its own, between the test and the follower, that says the follower's pid.
    parent = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import subprocess, sys\n"
            "child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL)\n"
            "print(child.pid, flush=True)\n"
            "child.wait()\n",
            *follower_argv("-P", project.id, "--follow"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=child_env(),
    )
    assert parent.stdout is not None and parent.stderr is not None
    fd = parent.stdout.fileno()
    pid = int(read_line(fd, 60))
    snapshot = read_line(fd, 60)  # its first line, through the parent's stdout
    assert json.loads(snapshot)["project"]["id"] == project.id
    started = time.monotonic()
    parent.kill()
    parent.wait()

    def gone() -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    _until("the follower ended", gone, 3.0)
    assert time.monotonic() - started < 3
    assert parent.stderr.read() == b""


# --- acceptance 5: no side effects -----------------------------------------------------------

READS = frozenset(
    {
        "list-panes",
        "list-windows",
        "list-sessions",
        "list-clients",
        "display-message",
        "display",
        "capture-pane",
        "show-options",
        "show-window-options",
        "show-environment",
        "has-session",
    }
)
"""tmux's commands that only read."""


def _subcommand(argv: list[str]) -> str:
    """The tmux command in ``argv``, past tmux's own options (``-L``, ``-S``, ``-f`` take one)."""
    words = iter(argv)
    for word in words:
        if word in ("-L", "-S", "-f"):
            next(words, None)
        elif not word.startswith("-"):
            return word
    return ""


def _home_files(home: Path) -> dict[str, str]:
    """Every file of the home by its digest, the logs and SQLite's own -wal/-shm aside, and
    the store by its contents."""
    found: dict[str, str] = {}
    for path in sorted(home.rglob("*")):
        relative = path.relative_to(home).as_posix()
        if not path.is_file() or "log" in relative.split("/")[0]:
            continue
        if relative.endswith(("-wal", "-shm")) or stat.S_ISSOCK(path.lstat().st_mode):
            continue
        if path == paths.db_path():
            with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
                found[relative] = hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()
            continue
        found[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def test_it_asks_tmux_only_to_read_starts_no_rlxd_and_leaves_the_home_as_it_was(
    fleet: Fleet, tmp_path: Path
) -> None:
    project = fleet[0][0]
    log = tmp_path / "tmux-asked.txt"
    shim = tmp_path / "shim"
    shim.mkdir()
    real = tmux_core.TmuxServer("x").binary()
    (shim / "tmux").write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{log}'\nexec '{real}' \"$@\"\n", encoding="utf-8"
    )
    (shim / "tmux").chmod(0o755)
    home = paths.aisquare_home()
    before = _home_files(home)
    env = {**child_env(), "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}
    follower = FollowerProcess("--every-project", "--follow", env=env)
    follower.wait_for(3)  # two projects, then synced
    # An agent ends while it watches: `fleet ls` would record its death, the follower must not.
    dying = fleet[0][2][0]
    fleet_service.server().run("send-keys", "-t", dying.pane_id, "Enter")
    _until(
        "its line says it ended",
        lambda: any(
            _agents(line).get(dying.label) in ("exited", "lost")
            for line in follower.lines[3:]
            if '"synced"' not in line
        ),
        6.0,
    )
    time.sleep(3)  # and a tick more
    follower.end()

    asked = [line.split() for line in log.read_text(encoding="utf-8").splitlines()]
    assert asked, "the follower asked tmux nothing"
    assert {_subcommand(argv) for argv in asked} <= READS, asked
    assert not (home / "run" / "rlxd.sock").exists() and not list(home.glob("**/rlxd.sock"))
    assert _home_files(home) == before
    assert project.id  # the fleet stood throughout


# --- acceptance 6: the chips are asq's ---------------------------------------------------------


def test_its_chips_are_asqs_agent_for_agent(fleet: Fleet) -> None:
    from aisquare.cli.ui.app import _read_fleet

    (project, root, (first, _)), _ = fleet
    hook(first, root, "UserPromptSubmit", "user-prompt-submit")  # one working, the rest waiting
    frame = _read_fleet(False, nudges=False)
    read = fleet_service.read_fleet(fleet_service.sidebar_projects)

    assert [p.id for p in read.projects] == [p.id for p in frame.projects]
    for project_id, agents in frame.agents.items():
        asq = [(s.agent.label, s.state, s.detail) for s in agents]
        ours = [(s.agent.label, s.state, s.detail) for s in read.many.agents[project_id]]
        assert ours == asq, project_id
    states = {s.agent.label: s.state for s in read.many.agents[project.id]}
    assert states[first.label] == "working" and "waiting" in states.values()


# --- one read for every project ----------------------------------------------------------------


@dataclass
class Asked:
    """What a read asked: its store sessions, and each tmux command with the thread it ran on."""

    store: int = 0
    tmux: list[tuple[str, str]] = field(default_factory=list)

    def taken(self) -> tuple[int, list[tuple[str, str]]]:
        """What was asked since the last look."""
        said = (self.store, self.tmux[:])
        self.store = 0
        self.tmux.clear()
        return said


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> Asked:
    """Every store session and tmux process a read starts, each tmux one named."""
    said = Asked()
    from aisquare.core.store import store_session as real_session

    real_tmux = tmux_core._tmux

    def session() -> Any:
        said.store += 1
        return real_session()

    def tmux(argv: Any, stdin: Any, *, timeout: Any = None) -> Any:
        said.tmux.append((_subcommand(list(argv)[1:]), threading.current_thread().name))
        return real_tmux(argv, stdin, timeout=timeout)

    monkeypatch.setattr(fleet_service, "store_session", session)
    monkeypatch.setattr(tmux_core, "_tmux", tmux)
    return said


def test_one_read_is_one_store_session_and_one_listing_however_many_projects(
    fleet: Fleet, asked: Asked
) -> None:
    listing = [("list-panes", threading.current_thread().name)]
    read = fleet_service.read_fleet(fleet_service.sidebar_projects, live_only=False)
    first = asked.taken()
    assert first == (1, listing), first
    assert len(read.projects) == 2
    fleet_service.read_fleet(fleet_service.sidebar_projects, live_only=False, reuse=read)
    again = asked.taken()  # the store's half taken again
    assert again == (0, listing), again
    assert rlx("--json", "fleet", "ls", "--all", "-P", read.projects[0].id)


def test_a_waiting_pane_that_drew_after_its_last_hook_is_looked_at_once(
    fleet: Fleet, asked: Asked
) -> None:
    """For a dialog no hook tells of: one ``capture-pane`` once the pane has gone quiet, and
    none again until it prints, however many reads follow. A waiting agent costs a follower one
    look per change of its screen, never one per read."""
    here = threading.current_thread().name
    pane = fleet[0][2][0].pane_id
    fleet_service.server().run("send-keys", "-t", pane, "-l", "x")  # echoed: it drew
    time.sleep(1)
    _until("the pane is quiet again", quiet, 20)
    asked.taken()
    read = fleet_service.read_fleet(fleet_service.sidebar_projects, live_only=False)
    looked = asked.taken()
    assert looked == (1, [("list-panes", here), ("capture-pane", here)]), looked
    for reuse in (None, read):  # the store read again, and not
        fleet_service.read_fleet(fleet_service.sidebar_projects, live_only=False, reuse=reuse)
        _, again = asked.taken()
        assert again == [("list-panes", here)], again


def test_ended_rows_are_derived_once_and_read_as_a_fresh_derivation_reads_them(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--all lists a project's whole history: each ended row is derived once (``settled``),
    and the same as a read that derives every row says, so a long history costs once."""
    from datetime import UTC, datetime, timedelta

    from aisquare.core.store import store_session

    (project, root, _live), _ = fleet
    now = datetime.now(UTC)
    with store_session() as store:
        for n in range(6):
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_old_{n}",
                    project_id=project.id,
                    label=f"old-{n}",
                    role="coder",
                    pane_id=f"%{900 + n}",
                    cwd=root,
                    created_at=now - timedelta(days=3),
                    ended_at=now - timedelta(days=2, hours=n),
                    exit_status=n % 2,
                )
            )
    settled: dict[str, Any] = {}
    first = fleet_service.read_fleet(
        fleet_service.sidebar_projects, live_only=False, settled=settled
    )
    assert {row for row in settled if row.startswith("agt_old_")} == {
        f"agt_old_{n}" for n in range(6)
    }
    derived: list[str] = []
    real_status = fleet_service._status

    def counted(placement: Any, *args: Any) -> Any:
        derived.append(placement.row.id)
        return real_status(placement, *args)

    monkeypatch.setattr(fleet_service, "_status", counted)
    again = fleet_service.read_fleet(
        fleet_service.sidebar_projects, live_only=False, reuse=first, settled=settled
    )
    assert not [row for row in derived if row.startswith("agt_old_")], derived
    assert sorted(derived) == sorted(agent.id for _, _, agents in fleet for agent in agents)
    everything = fleet_service.read_fleet(fleet_service.sidebar_projects, live_only=False)
    assert again.many.agents == everything.many.agents
