"""Background processes an ended agent left running: found, and ended (FS1).

An agent's tools start processes of their own, and one put in the background outlives the
agent: its parent becomes ``launchd`` (``init``), and nothing ever ends it. One such script ran
for 2 days 18 hours after its agent, writing a 955 MB log and holding 1.1 GB. The watcher's
tick (:func:`after_tick`) ends them, in every project, :data:`agent_tmp.GRACE` after the agent
ended however it ended: stopped, reaped, stopped as finished, exited or crashed. A restart, a
switch or a hand-over keeps the agent's key, so its processes stay with it, and so do a paused
agent's.

**Whose a process is** is never guessed from what it looks like. One of two marks says it:

- **It was seen under the agent.** Every tick notes the processes below each live fleet agent's
  own (``agent_tmp``'s owner record has its pid), each by its pid and start, so a pid used again
  is another process; and the process groups they lead, for what a noted shell started and left
  between two ticks. Kept in ``~/.rlx/watch/agent-processes.json``.
- **It carries the agent's key** (``AISQUARE_TMP_KEY``, which every process an agent starts
  inherits) in its environment. Read from the environment alone: a command line that merely
  names the variable is no mark (the fleet's own tmux server has one, from the ``-e`` pairs it
  was started with). macOS shows no environment of its own programs (``/bin/bash``,
  ``/usr/bin/tail``), which is why this mark is not enough alone.

**What is never ended**, marked or not: a process whose parent still runs; tmux and what else
serves more than its starter (:data:`SHARED`); the person's apps and the system's own
services (:data:`NOT_OURS`); rlx's own processes; a coding agent; and anything with one of
those, or a live agent, below it. Nor another user's process, nor one of an agent this home
does not know.

What is missed: a process of macOS's own that an agent started and detached within one tick,
from a command that ended in that tick. Windows runs no fleet, and nothing is read there.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from aisquare.core import atomic, instance_scan, paths, procs
from aisquare.core.spawn import TMP_KEY_ENV
from aisquare.models import FleetAgent
from aisquare.services import agent_tmp

SHARED = frozenset(
    {"tmux", "screen", "zellij", "ssh-agent", "gpg-agent", "dirmngr", "keyboxd", "scdaemon"}
    | {"watchman", "adb", "sccache", "dockerd", "colima", "limactl"}
)
"""Programs that go to the background to serve whoever asks next, not only the agent that
happened to start them: never ended. First of them tmux, whose server holds every agent."""

NOT_OURS = ("/Applications/", "/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/")
"""Where the person's apps and macOS's own services run from: an app an agent's command opened
is the person's from then on, and no mark, not even a wrong one, makes the Dock a leftover. The
shells and tools an agent runs are in ``/bin`` and ``/usr/bin``."""

TERM_WAIT_S = 3.0
"""How long processes asked to end (``SIGTERM``) are given before they are killed."""
KILL_WAIT_S = 1.0
"""How long a killed process is waited for."""
POLL_S = 0.05

GROUPS_KEPT = timedelta(minutes=5)
"""A noted process group is trusted only while ticks keep seeing someone in it, so after a
longer gap between two ticks none is: its number may be another group's by then."""

_PS = "/bin/ps"


@dataclass(frozen=True)
class Proc:
    """One of this user's processes, as one listing has it."""

    pid: int
    ppid: int
    pgid: int
    started: str
    """When it started, as ``core.procs`` writes it: with the pid, which process it is."""
    command: str

    @property
    def name(self) -> str:
        """Its program's own name: ``bash`` for ``/bin/bash watch.sh`` and for ``-bash``."""
        return self.command.split(" ", 1)[0].rsplit("/", 1)[-1].lstrip("-").rstrip(":")


@dataclass
class Noted:
    """What the ticks have seen one agent run, by its key."""

    project: str
    label: str
    seen_at: datetime
    """The last tick that found the agent live (or first found its key on a process)."""
    procs: dict[int, str] = field(default_factory=dict)
    """pid → start."""
    groups: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class Ended:
    """What one tick ended for one agent."""

    project: str
    label: str
    names: tuple[str, ...]

    def said(self) -> str:
        """``rlx ended 2 background processes coder-1 left running (bash, awk).``"""
        count = len(self.names)
        kinds = ", ".join(dict.fromkeys(self.names))
        return (
            f"rlx ended {count} background process{'es' if count != 1 else ''} {self.label} left "
            f"running ({kinds})."
        )


def ledger_path() -> Path:
    """Where the ticks keep what each agent was seen to run."""
    return paths.watch_dir() / "agent-processes.json"


def after_tick(now: datetime) -> list[Ended]:
    """One tick: note what every live fleet agent runs, then end what the ended ones left, and
    say so on each one's board, one plain note an agent. What was ended."""
    table = _table()
    if table is None:
        return []
    from aisquare.core.store import store_session

    with store_session() as store:
        newest = _newest(store.fleet_label_heads())
    ledger = _load(now)
    roots = _note_live(ledger, newest, table, now)
    _note_marked(ledger, newest, table, now)
    ended = _end_the_gone(ledger, newest, table, roots, now)
    _save(ledger, now)
    for found in ended:
        _say(found)
    return ended


def _newest(heads: Iterable[FleetAgent]) -> dict[str, FleetAgent]:
    """Each key's newest row, as ``agent_tmp.ended_dirs`` picks it."""
    newest: dict[str, FleetAgent] = {}
    for row in heads:
        key = row.launch_spec.tmp_key if row.launch_spec is not None else None
        if key is not None and (key not in newest or row.created_at >= newest[key].created_at):
            newest[key] = row
    return newest


# --- whose a process is -------------------------------------------------------------------------


def _note_live(
    ledger: dict[str, Noted],
    newest: Mapping[str, FleetAgent],
    table: Mapping[int, Proc],
    now: datetime,
) -> set[int]:
    """Note what runs below each live agent; the live agents' own pids."""
    alive_groups = {proc.pgid for proc in table.values()}
    for noted in ledger.values():  # what ended is forgotten, and so is a group with no one in it
        noted.procs = {pid: at for pid, at in noted.procs.items() if _is(table, pid, at)}
        noted.groups &= alive_groups
    roots: dict[str, int] = {}
    for key, row in newest.items():
        if row.ended_at is not None:
            continue
        owner = agent_tmp.read_owner(key)
        if owner is None or owner.kind != "fleet" or owner.started is None:
            continue
        if _is(table, owner.pid, owner.started):
            roots[key] = owner.pid
    others = set(roots.values())
    for key, root in roots.items():
        row = newest[key]
        noted = ledger.setdefault(key, Noted(row.project_id, row.label, now))
        noted.project, noted.label, noted.seen_at = row.project_id, row.label, now
        for pid in _below(root, table, stop=others - {root}):
            proc = table[pid]
            noted.procs[pid] = proc.started
            if proc.pgid == pid:
                noted.groups.add(pid)
    return others


def _note_marked(
    ledger: dict[str, Noted],
    newest: Mapping[str, FleetAgent],
    table: Mapping[int, Proc],
    now: datetime,
) -> None:
    """Note each orphan that carries a key of this home's fleet, or is in a noted group."""
    known = {pid for noted in ledger.values() for pid in noted.procs}
    by_group = {group: noted for noted in ledger.values() for group in noted.groups}
    asked = []
    for proc in table.values():
        if proc.pid in known or not _orphan(proc, table):
            continue
        if proc.pgid in by_group:
            by_group[proc.pgid].procs[proc.pid] = proc.started
        elif not protected(proc):
            asked.append(proc)
    for pid, key in _keys_carried(asked).items():
        row = newest.get(key)
        if key not in ledger:
            owner = agent_tmp.read_owner(key)
            if row is None and (owner is None or owner.kind != "fleet"):
                continue  # another home's agent, or a launch by hand: not this fleet's to end
            project, label = (row.project_id, row.label) if row is not None else ("", "an agent")
            ledger[key] = Noted(project, label, now)
        ledger[key].procs[pid] = table[pid].started


def protected(proc: Proc) -> bool:
    """Whether ``proc`` is never ended, whoever started it (the module's list)."""
    from aisquare.core.agent_adapters import adapters

    # An agent by any folder or name in what runs: its program by name, by its version's own
    # file, or the script a ``node`` runs.
    runs = {part for word in proc.command.split(" ")[:2] for part in word.split("/")}
    return (
        proc.name in SHARED
        or proc.command.startswith(NOT_OURS)
        or not runs.isdisjoint(adapter.binary for adapter in adapters())
        or instance_scan.rlx_args(proc.command) is not None
    )


def _orphan(proc: Proc, table: Mapping[int, Proc]) -> bool:
    """Whether what started ``proc`` is gone: it hangs under ``launchd``/``init``, or under the
    ``systemd --user`` that takes a Linux session's orphans."""
    parent = table.get(proc.ppid)
    return proc.ppid == 1 or (parent is not None and parent.name == "systemd")


def _below(root: int, table: Mapping[int, Proc], *, stop: Collection[int] = ()) -> set[int]:
    """Every process under ``root``, not itself; nothing at or under one of ``stop``."""
    children: dict[int, list[int]] = {}
    for proc in table.values():
        children.setdefault(proc.ppid, []).append(proc.pid)
    found: set[int] = set()
    stack = list(children.get(root, ()))
    while stack:
        pid = stack.pop()
        if pid in found or pid in stop or pid == root:
            continue
        found.add(pid)
        stack.extend(children.get(pid, ()))
    return found


def _is(table: Mapping[int, Proc], pid: int, started: str) -> bool:
    proc = table.get(pid)
    return proc is not None and proc.started == started


# --- ending them --------------------------------------------------------------------------------


def _end_the_gone(
    ledger: dict[str, Noted],
    newest: Mapping[str, FleetAgent],
    table: Mapping[int, Proc],
    roots: Collection[int],
    now: datetime,
) -> list[Ended]:
    done: list[Ended] = []
    for key, noted in list(ledger.items()):
        gone = agent_tmp.fleet_agent_gone(key, newest.get(key), now)
        if gone is None:  # its label is another agent's now: no row live or paused has the key
            gone = now - noted.seen_at >= agent_tmp.GRACE
        if not gone:
            continue
        targets: dict[int, Proc] = {}
        for pid in noted.procs:
            top = table[pid]
            tree = {pid, *_below(pid, table)}
            if not _orphan(top, table) or tree & set(roots):
                continue
            if any(protected(table[each]) for each in tree):
                continue
            targets.update((each, table[each]) for each in tree)
        ended = _end(targets.values())
        if ended:
            names = tuple(_shown(proc.name) for proc in sorted(ended, key=lambda p: p.pid))
            done.append(Ended(noted.project, noted.label, names))
        for proc in ended:
            noted.procs.pop(proc.pid, None)
        if not noted.procs:
            del ledger[key]
    return done


def _end(targets: Iterable[Proc]) -> list[Proc]:
    """Ask ``targets`` to end, kill what has not after :data:`TERM_WAIT_S`; the ones gone.
    Each is looked at again right before each signal: a pid used again is left alone."""
    left = [proc for proc in targets if _still(proc)]
    asked = list(left)
    for sent, wait in ((signal.SIGTERM, TERM_WAIT_S), (_KILL, KILL_WAIT_S)):
        for proc in left:
            if _still(proc):
                with contextlib.suppress(OSError):  # gone already, or not ours to end
                    os.kill(proc.pid, sent)
        until = time.monotonic() + wait
        while left := [proc for proc in left if _still(proc)]:
            if time.monotonic() >= until:
                break
            time.sleep(POLL_S)
        if not left:
            break
    return [proc for proc in asked if proc not in left]


_KILL = getattr(signal, "SIGKILL", signal.SIGTERM)  # Windows has none, and reads no table


def _still(proc: Proc) -> bool:
    """Whether ``proc``'s pid is still that process."""
    if proc.pid <= 1 or proc.pid == os.getpid():
        return False
    found = procs.inspect(proc.pid)
    return found is not None and found.started == proc.started


def _shown(name: str) -> str:
    """A program's name as a board line says it: never an argument, which may hold a secret."""
    return re.sub(r"[^\w.+-]", "", name)[:40] or "a program"


def _say(found: Ended) -> None:
    """One plain note on the agent's board, to no one: it wakes nobody. A board that will not
    take it costs the line, never the work."""
    from aisquare.core import orchestrator
    from aisquare.core.store import store_session
    from aisquare.services import team as team_service

    if not found.project or not orchestrator.team_enabled():
        return
    with contextlib.suppress(Exception), store_session() as store:
        team_service._emit(store, found.project, "note", found.said())


# --- reading the machine ------------------------------------------------------------------------


def _table() -> dict[int, Proc] | None:
    """This user's processes by pid; ``None`` when they cannot be read."""
    text = _listing()
    if text is None:
        return None
    found = {proc.pid: proc for proc in parse(text)}
    if sys.platform.startswith("linux"):  # ps works lstart out, and it can move by a second
        for pid, proc in list(found.items()):
            info = procs.inspect(pid)
            if info is None:
                del found[pid]
            else:
                found[pid] = Proc(pid, proc.ppid, proc.pgid, info.started, proc.command)
    return found


def parse(text: str) -> list[Proc]:
    """``ps -o pid=,ppid=,pgid=,lstart=,command=``'s lines: ``lstart`` is five words."""
    found = []
    for line in text.splitlines():
        words = line.split(None, 8)
        if len(words) == 9 and all(word.isdigit() for word in words[:3]):
            pid, ppid, pgid = (int(word) for word in words[:3])
            found.append(Proc(pid, ppid, pgid, " ".join(words[3:8]), words[8].strip()))
    return found


def _listing() -> str | None:
    """This user's processes, as ``ps`` lists them; ``None`` on Windows or when it fails."""
    if sys.platform == "win32":
        return None
    return _ps(["-U", str(os.getuid()), "-ww", "-o", "pid=,ppid=,pgid=,lstart=,command="])


def _keys_carried(asked: Iterable[Proc]) -> dict[int, str]:
    """pid → the fleet key in its environment, for each of ``asked`` that shows one."""
    wanted = {proc.pid: proc for proc in asked}
    if not wanted:
        return {}
    found: dict[int, str] = {}
    if sys.platform.startswith("linux"):
        for pid in wanted:
            with contextlib.suppress(OSError):
                said = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
                _take_key(found, pid, said.split("\0"))
        return found
    text = _ps(["-E", "-ww", "-o", "pid=,command=", "-p", ",".join(map(str, wanted))])
    for line in (text or "").splitlines():
        pid_text, _, said = line.strip().partition(" ")
        proc = wanted.get(int(pid_text)) if pid_text.isdigit() else None
        # ps writes the environment after the command line, which is left out here: only
        # what follows the very command the listing had is the environment.
        if proc is not None and said.strip().startswith(proc.command):
            _take_key(found, proc.pid, said.strip()[len(proc.command) :].split(" "))
    return found


def _take_key(found: dict[int, str], pid: int, pairs: Iterable[str]) -> None:
    for pair in pairs:
        name, _, value = pair.partition("=")
        if name == TMP_KEY_ENV and agent_tmp.is_key(value):
            found[pid] = value


def _ps(args: list[str]) -> str | None:
    """``ps <args>``, its dates as ``core.procs`` reads them; ``None`` when it fails."""
    from aisquare.core import spawn

    try:
        completed = subprocess.run(
            [_PS, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
            env={**spawn.untraced_env(), "LC_ALL": "C", "LANG": "C", "TZ": "UTC"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout or None  # -p exits 1 when one of the pids is gone


# --- the ledger ---------------------------------------------------------------------------------


def _load(now: datetime) -> dict[str, Noted]:
    """What earlier ticks noted; empty when there is nothing that can be read. Its groups only
    when the last tick was within :data:`GROUPS_KEPT`."""
    try:
        data: Any = json.loads(ledger_path().read_text(encoding="utf-8"))
        fresh = timedelta(0) <= now - datetime.fromisoformat(data["at"]) < GROUPS_KEPT
        return {
            str(key): Noted(
                project=str(each["project"]),
                label=str(each["label"]),
                seen_at=datetime.fromisoformat(each["seen_at"]),
                procs={int(pid): str(at) for pid, at in each["procs"].items()},
                groups={int(group) for group in each["groups"]} if fresh else set(),
            )
            for key, each in data["agents"].items()
            if agent_tmp.is_key(str(key))
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


def _save(ledger: Mapping[str, Noted], now: datetime) -> None:
    path = ledger_path()
    agents = {
        key: {
            "project": noted.project,
            "label": noted.label,
            "seen_at": noted.seen_at.isoformat(),
            "procs": {str(pid): at for pid, at in sorted(noted.procs.items())},
            "groups": sorted(noted.groups),
        }
        for key, noted in sorted(ledger.items())
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"at": now.isoformat(), "agents": agents})
    atomic.write_replacing(path, body, durable=False, keep_mode=False)
