"""Power saver (PS1, the owner's ask): while a person needs the machine (a call, a shared
screen), rlx keeps its agents to a CPU and a memory budget, as best it can.

``[power_saver]`` (``core.config.PowerSaverSettings``) holds the switch and the two limits, each
a share of the whole machine. "rlx" is every agent's tree (the process its tmux pane started and
everything under it: the agent, its MCP servers, the tests and builds it runs), the fleet's tmux
server, and rlx's own processes (every asq and the service, each with what it started).

**Measured** with ONE ``ps`` per tick (``core.process_table``, as ``fleet top`` reads it) and one
``list-panes`` per tmux server (``fleet_top.agent_roots``): CPU is the summed ``pcpu`` over 100
times the logical CPUs, memory the summed resident size over the machine's memory
(:func:`share_of_rlx`). On macOS memory also reads over its limit while the kernel's memory
pressure is at warn or worse (``core.memory``): what slows the browser is pressure, not rlx's
share, and an idle fleet never reaches 35% of a 48 GB Mac (:func:`judge`).

**Four steps, mildest first** (:func:`tick_power_saver`, every :data:`TICK_SECONDS`):

1. **Priority.** While it is on, every process in every agent tree runs at background priority,
   each new one as a tick first sees it (:class:`Priority`): on macOS the call ``taskpolicy -b
   -p <pid>`` makes, ``setpriority(PRIO_DARWIN_PROCESS, pid, PRIO_DARWIN_BG)``, made here
   without a process per pid, and undone as ``taskpolicy -B`` undoes it (measured the same on
   macOS 27: a child's ``pri`` 31 to 4 and back, no root); on Linux nice 19 and the idle I/O
   class (``ionice -c3``); on Windows, which runs no fleet, nothing. Nothing outside the
   agents' trees is lowered, nor the captain's tree (:func:`never_lowered`): it is the owner's
   own chat. Each pid is kept with its start (``ps``'s ``etime``), so a pid is put back only
   while it is still the process rlx lowered, never one reused since. Off, they get normal
   priority back, and the processes started under one since, wherever they run then: still
   in an agent's tree, detached from it, or in a tree whose tmux did not answer. So does
   every process still in an agent's session that started while power saver was on
   (:func:`in_agent_sessions`): what an agent started and detached at once (``cmd &`` or
   ``nohup`` from a tool's shell that exits), which took the background priority before any
   tick saw it in a tree. One that left the session (``setsid``) is the limit: it keeps the
   lower priority until it ends. One whose normal priority this user may not give back
   (Linux lets only root lower a nice value; a process another user runs, such as one
   under ``sudo``) keeps it until it ends too: kept in :attr:`State.kept_low`, tried again
   and said while power saver is off, and forgotten as it ends.
2. **Hold.** While rlx is over either limit, a spawn an agent asks for is held with the
   reason "power saver", at any agent count and with a fixed ``max_agents_per_project`` too
   (``fleet._admit_by_power_saver``, on :func:`busy_signal`); the person's own spawn is not
   held, and its receipt says power saver is on. ``fleet capacity`` names it first among
   the busy signals, ``fleet gate`` admits one run at a time (``fleet.wait_for_room``), and
   turning off releases its holds at once.
3. **Managers.** A board note to every running manager as it turns on, again at most every
   :data:`NOTE_EVERY` while rlx stays over a limit, and "carry on" as it turns off, through
   ``team.add_note`` addressed to the manager: the board's own path, which wakes it.
4. **Pause, memory only.** Over the memory limit for :data:`PAUSE_AFTER` in a row: one agent at
   a time, :data:`PAUSE_EVERY` apart, is paused (``fleet.pause_agent``) until memory is under.
   Only an agent with nothing of its own running: at its idle, empty prompt
   (``fleet.quiet_prompt_refusal``, as the home's move asks it), and no work of its own going
   (``fleet_top.own_work_running``, the one check auto-stop asks too: Claude Code's count of
   its background work on its screen, ``1 shell``, or a shell its tools started under it in
   its tree, at any CPU, a gated test run waiting its turn included; unreadable counts as
   running), since a pause would kill it. The largest agent first, by its own memory, never
   its work's (``fleet_top.agent_rss_kb``). Never a manager or the captain, never an agent
   mid-turn.
   Off, exactly the agents rlx paused are resumed, but one whose project the owner has paused
   since: it stays paused with its project, and the owner's resume of it brings it back
   (:class:`StaysPaused`). Nothing is frozen (no ``SIGSTOP`` duty
   cycle): tests stopped and started would fail on timing, and agents would chase failures
   that are not real.

**Off undoes what it can, and says the rest.** What turning off could not undo stays in the
state: an agent whose resume failed, the processes it lowered while ``ps`` could not be read,
and the ones whose priority this user may not raise. A tick tries again every
:data:`RETRY_EVERY` while the switch stays off and an rlx runs (the service, or an open asq),
and the CLI's status, its ``--json``, the service's health and the Now line say what is left
until it is undone or has ended.

**Where it ticks.** In the long-running rlx that is up: the rlx service
(``service_host.PowerSaverPart``) when it runs, else a TUI, in a worker of its own that its
frame starts (:func:`tui_tick_due`), as the manager nudges pick one
(``cli.ui.service_client``). A tick holds :data:`LOCK_NAME` and one
that finds it held does nothing, so two TUIs on a home never both enforce. What a tick found is
kept in :data:`STATE_NAME` under the run folder (:class:`State`): the hold, the gate, the CLI's
status and the settings page read it, and the next tick, in this process or another, goes on
from it (who rlx lowered and paused, when it last told the managers).
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from aisquare.core import atomic, file_events, locking, paths, process_table
from aisquare.core.config import PowerSaverSettings
from aisquare.core.load import Signal
from aisquare.core.memory import Pressure
from aisquare.models import FleetAgent

_log = logging.getLogger(__name__)

TICK_SECONDS = 5.0
"""How often power saver measures and acts."""
NOTE_EVERY = timedelta(minutes=10)
"""The least time between two notes to the managers while rlx stays over a limit."""
PAUSE_AFTER = timedelta(minutes=2)
"""How long memory stays over its limit before an idle agent is paused."""
PAUSE_EVERY = timedelta(seconds=60)
"""The least time between two pauses: memory pressure the person's own apps cause takes the
kernel a while to read again, and one agent a tick would pause them all in under a minute."""
CLI_TICK = "cli"
"""Who took a tick (:attr:`State.ticked_by`) when it was ``rlx power-saver on|off``'s own: no
running rlx keeps to it then."""
RETRY_EVERY = timedelta(minutes=1)
"""While the switch is off, how often a tick tries again what turning off could not undo: a
resume that failed, processes put back once ``ps`` reads again, and the ones kept low (which
it forgets as each ends)."""
START_SLACK = timedelta(seconds=3)
"""How far apart two reads of one process's start may be and still be that process: ``etime``
is whole seconds, read a moment after the tick's clock. Further apart, the pid is another
process's (reused since), which power saver never touches."""
FRESH_SECONDS = 3 * TICK_SECONDS
"""How old a tick's reading may be for the hold and the gate to take it as now; an older one
(no rlx ticking) is measured again where it is asked."""
STATE_NAME = "power-saver.json"
LOCK_NAME = "power-saver.lock"
"""Under ``<home>/run`` and ``<home>/run/locks``: what the last tick found, and the lock one tick
at a time holds."""
SIGNAL_NAME = "power saver"
"""The hold's word (``core.load.Signal.name``)."""
ACTOR = "power-saver"
"""Who paused an agent, on the board."""
PRESSURE_OVER: frozenset[Pressure] = frozenset({"warn", "critical"})
"""Memory pressure that counts as over the memory limit, on macOS."""
FILE_EVENTS_EVERY_S = 60.0
"""How often, at most, a tick under pressure reads what macOS's file-event service holds: it
takes a ``ps`` and a ``top``, too much for every :data:`TICK_SECONDS` of a Mac short of memory."""
_file_events_read: tuple[float, int | None] | None = None
"""The last such reading, and when (``time.monotonic``)."""

BEST_EFFORT = "Best effort: aimed for, not promised."
"""The design's note, one short line under the sliders (SU2: what stays inline is short). Why,
the settings' panel says of each limit: work already running finishes its current step, and
a running agent's memory comes back only by pausing it."""

LINUX_KEPT_LOW = "Linux: once lowered, nice 19 until it ends."
"""What Linux's step 1 leaves after off, said before anything is lowered (the manager's
decision: nice 19 stays for 0.10.4): that it outlasts off, in one short line under App
settings' switch (45 cells at 80x24). Counted after, at off (:func:`kept_low_said`)."""
LINUX_KEPT_LOW_WHY = (
    "On Linux, the agents' processes it lowers keep nice 19 until they end: only root can undo it."
)
"""The same, with why, where there is no width to keep to: ``rlx power-saver on``'s note."""


def before_on_said(platform: str = sys.platform, *, why: bool = False) -> str | None:
    """What is said before anything is lowered, on and off alike: under App settings' switch,
    and, with ``why``, by ``rlx power-saver on`` before its first tick. Linux's lasting nice
    19; elsewhere nothing."""
    if not platform.startswith("linux"):
        return None
    return LINUX_KEPT_LOW_WHY if why else LINUX_KEPT_LOW


# --- the machine -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Machine:
    """What the shares are of: the logical CPUs and the memory, in KiB (``None``: unread)."""

    cpus: int | None
    total_kb: int | None

    def cores_of(self, percent: int) -> str | None:
        """``about 3.5 of 14 cores``: what a CPU limit comes to here; ``None`` unread."""
        if not self.cpus:
            return None
        return f"about {_one_place(percent * self.cpus / 100)} of {self.cpus} cores"

    def memory_of(self, percent: int) -> str | None:
        """``about 17 of 48 GB``: what a memory limit comes to here; ``None`` unread."""
        if not self.total_kb:
            return None
        total = self.total_kb / (1024 * 1024)
        return f"about {_size(percent * total / 100)} of {_size(total)} GB"

    def cores_said(self, percent: int) -> str:
        """``25% · about 3.5 of 14 cores``: a CPU limit, with what it comes to here."""
        of = self.cores_of(percent)
        return f"{percent}% · {of}" if of else f"{percent}%"

    def memory_said(self, percent: int) -> str:
        """``35% · about 17 of 48 GB``: a memory limit, with what it comes to here."""
        of = self.memory_of(percent)
        return f"{percent}% · {of}" if of else f"{percent}%"


def _one_place(number: float) -> str:
    """``3.5``, ``7``: one decimal place, none when it is a whole number."""
    rounded = round(number, 1)
    return f"{rounded:g}" if rounded != int(rounded) else str(int(rounded))


def _size(gb: float) -> str:
    """GB as a person says them: whole from 10 up, one decimal place under it."""
    return str(round(gb)) if gb >= 10 else _one_place(gb)


def this_machine() -> Machine:
    """This machine's logical CPUs and memory. Never raises."""
    return machine_now()[0]


def machine_now() -> tuple[Machine, Pressure]:
    """This machine's size and its memory pressure, from ONE ``memory.headroom()``: what a
    tick reads of the machine, once."""
    from aisquare.core import memory

    head = memory.headroom()
    total = head.total_mb * 1024 if head.total_mb else None
    return Machine(os.cpu_count(), total), head.pressure


# --- the share -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Usage:
    """rlx's share of the machine at one reading."""

    cpu_percent: float | None
    """Summed ``pcpu`` over 100 x the logical CPUs, as a percentage; ``None``: unread."""
    memory_percent: float | None
    """Summed resident memory over the machine's, as a percentage; ``None``: unread."""
    pressure: Pressure = "unknown"
    agents: int = 0
    """Agent trees found in the table."""
    processes: int = 0
    """Processes counted, every tree's, each once."""
    file_events: int | None = None
    """What macOS's file-event service holds, in bytes, read only while pressure is at warn or
    worse (``core.file_events``, FS1); ``None``: unread."""

    @property
    def file_events_heavy(self) -> bool:
        """Whether macOS's file-event service holds enough to be what the pressure is about:
        memory that pausing an agent never brings back."""
        return file_events.heavy(self.file_events)

    def pressure_said(self) -> str:
        """``memory pressure warn``, with the file-event service and its size when it is the
        cause: ``memory pressure warn (fseventsd, macOS's file-event service, holds 63 GB)``."""
        line = f"memory pressure {self.pressure}"
        if self.file_events is not None and self.file_events_heavy:
            line += f" ({file_events.holds_said(self.file_events)})"
        return line

    def said(self) -> str:
        """``18% CPU · 9% memory``, and :meth:`pressure_said` when pressure is at warn."""
        cpu = _percent(self.cpu_percent)
        memory = _percent(self.memory_percent)
        line = f"{cpu} CPU · {memory} memory"
        if self.pressure in PRESSURE_OVER:
            line += f" · {self.pressure_said()}"
        return line

    def as_json(self) -> dict[str, Any]:
        return {
            "cpu_percent": self.cpu_percent,
            "memory_percent": self.memory_percent,
            "pressure": self.pressure,
            "agents": self.agents,
            "processes": self.processes,
            "file_events": self.file_events,
        }

    @classmethod
    def from_saved(cls, data: object) -> Usage | None:
        if not isinstance(data, Mapping):
            return None
        pressure = data.get("pressure")
        return cls(
            _number(data.get("cpu_percent")),
            _number(data.get("memory_percent")),
            pressure if pressure in ("normal", "warn", "critical") else "unknown",
            _whole(data.get("agents")) or 0,
            _whole(data.get("processes")) or 0,
            _whole(data.get("file_events")),
        )


def _percent(value: float | None) -> str:
    return "?%" if value is None else f"{round(value)}%"


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _tree_pids(table: process_table.Table, root: int) -> frozenset[int]:
    """``root`` and every process under it, as pids: the processes ``Table.tree`` sums, for
    priority, which acts on each. Empty when ``root`` is not in the table. Walked with a seen
    set, as ``Table.tree`` is."""
    if root not in table.procs:
        return frozenset()
    seen: set[int] = set()
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in table.procs:
            continue
        seen.add(pid)
        stack.extend(table.children.get(pid, ()))
    return frozenset(seen)


def share_of_rlx(
    table: process_table.Table,
    agent_roots: Iterable[int],
    own_roots: Iterable[int],
    machine: Machine,
    *,
    pressure: Pressure = "unknown",
    singles: Iterable[int] = (),
) -> Usage:
    """rlx's share of ``machine`` in ``table``: every process under ``agent_roots`` and
    ``own_roots`` (each tree whole) and each of ``singles`` alone (the tmux server, whose own
    tree is the panes'), each process counted once however many trees hold it."""
    agents = [root for root in agent_roots if root in table.procs]
    pids: set[int] = set()
    for root in [*agents, *own_roots]:
        pids |= _tree_pids(table, root)
    pids |= {pid for pid in singles if pid in table.procs}
    cpu = sum(table.procs[pid].cpu for pid in pids)
    rss = sum(table.procs[pid].rss_kb for pid in pids)
    cpu_percent = cpu / machine.cpus if machine.cpus else None
    memory_percent = rss * 100 / machine.total_kb if machine.total_kb else None
    return Usage(
        round(cpu_percent, 1) if cpu_percent is not None else None,
        round(memory_percent, 1) if memory_percent is not None else None,
        pressure,
        len(agents),
        len(pids),
    )


@dataclass(frozen=True)
class Verdict:
    """A reading against the limits."""

    cpu: bool
    """Over the CPU limit."""
    memory: bool
    """Over the memory limit by rlx's share."""
    pressure: bool = False
    """Over the memory limit by the machine's memory pressure (macOS, warn or worse)."""

    @property
    def memory_over(self) -> bool:
        return self.memory or self.pressure

    @property
    def over(self) -> bool:
        return self.cpu or self.memory_over

    def why(self, usage: Usage, settings: PowerSaverSettings) -> str:
        """``CPU 41% over 25%; memory pressure warn``: what is over, for a status line."""
        parts = []
        if self.cpu:
            parts.append(f"CPU {_percent(usage.cpu_percent)} over {settings.cpu_percent}%")
        if self.memory:
            parts.append(f"memory {_percent(usage.memory_percent)} over {settings.memory_percent}%")
        if self.pressure:
            parts.append(usage.pressure_said())
        return "; ".join(parts) or "under both limits"


def judge(usage: Usage, settings: PowerSaverSettings, platform: str = sys.platform) -> Verdict:
    """``usage`` against ``settings``' limits: over a limit when above it; on macOS memory is
    also over while memory pressure reads warn or worse. A figure that could not be read is
    over nothing."""
    cpu = usage.cpu_percent is not None and usage.cpu_percent > settings.cpu_percent
    memory = usage.memory_percent is not None and usage.memory_percent > settings.memory_percent
    pressure = platform == "darwin" and usage.pressure in PRESSURE_OVER
    return Verdict(cpu, memory, pressure)


# --- what the last tick found ---------------------------------------------------------------------


@dataclass(frozen=True)
class Paused:
    """An agent power saver paused: what its resume needs."""

    agent_id: str
    project_id: str
    label: str
    at: datetime

    def as_json(self) -> dict[str, str]:
        return {
            "agent_id": self.agent_id,
            "project_id": self.project_id,
            "label": self.label,
            "at": self.at.isoformat(),
        }

    @classmethod
    def from_saved(cls, data: object) -> Paused | None:
        if not isinstance(data, Mapping):
            return None
        try:
            return cls(
                str(data["agent_id"]),
                str(data["project_id"]),
                str(data["label"]),
                datetime.fromisoformat(str(data["at"])),
            )
        except (KeyError, ValueError):
            return None


def kept_low_said(count: int, platform: str = sys.platform) -> str:
    """The processes kept at a lower priority, in words: on Linux, nice 19, which only root
    can undo; elsewhere, ones this user may not change (another user's, such as one under
    ``sudo``)."""
    if platform.startswith("linux"):
        return f"{count} process(es) keep nice 19 until they end (only root can undo it)"
    return (
        f"{count} process(es) keep background priority until they end (not this user's to change)"
    )


def off_elsewhere_said(platform: str = sys.platform) -> str:
    """The CLI's off line when another rlx holds the tick (:data:`ENFORCED_ELSEWHERE`): its tick
    put nothing back, so not "back at normal priority". The rlx that holds it does at its next
    tick; on Linux, what it lowered keeps nice 19 until it ends (:data:`LINUX_KEPT_LOW`)."""
    linux = " (on Linux, what it lowered keeps nice 19 until it ends)"
    return (
        "Power saver is off: the running rlx puts agents back at its next tick"
        f"{linux if platform.startswith('linux') else ''}."
    )


def retry_said() -> str:
    """How what is left is tried again: only a running rlx ticks."""
    minutes = int(RETRY_EVERY.total_seconds() // 60)
    return f"tried again every {minutes} min while rlx runs (the service, or an open asq)"


@dataclass(frozen=True)
class State:
    """What power saver last found and did, kept between ticks (:data:`STATE_NAME`)."""

    on: bool = False
    """Whether it was on at the last tick: a tick that finds the switch otherwise turns it."""
    since: datetime | None = None
    measured_at: datetime | None = None
    usage: Usage | None = None
    over_cpu: bool = False
    over_memory: bool = False
    cpu_limit: int | None = None
    memory_limit: int | None = None
    memory_over_since: datetime | None = None
    last_note_at: datetime | None = None
    lowered: Mapping[int, datetime] = field(default_factory=dict)
    """The processes rlx put at background priority, by pid, each with its start as ``ps``
    read it (:func:`starts`): put back as it turns off while the pid is still that process.
    Forgotten once ``ps`` no longer lists it so (ended, or the pid reused), never only because
    it left an agent's tree."""
    sessions: Mapping[int, datetime] = field(default_factory=dict)
    """The agents' sessions while on: each lowered tree's root's session id (its pane's process
    leads it), with its leader's start, as :attr:`lowered` keeps a pid's. At off, what is still
    in one is put back (:func:`in_agent_sessions`)."""
    paused: tuple[Paused, ...] = ()
    """The agents rlx paused, which it resumes as it turns off; off, the ones whose resume
    failed, tried again."""
    kept_low: Mapping[int, datetime] = field(default_factory=dict)
    """The processes whose normal priority could not be put back (Linux's nice: only root
    can undo it), by pid, each with its start, as :attr:`lowered`: tried again while off, said
    until each ends, then forgotten (:func:`kept_low_said`)."""
    problem: str | None = None
    """What the last tick could not do, said by the status and the CLI, on or off."""
    tried_at: datetime | None = None
    """Off with something left to undo: when a tick last tried (:data:`RETRY_EVERY`)."""
    last_pause_at: datetime | None = None
    """When step 4 last paused an agent (:data:`PAUSE_EVERY`)."""
    ticked_by: str | None = None
    """Who took the tick that wrote this: the service, an asq, or the CLI's own
    (:data:`CLI_TICK`), which is no running rlx keeping to it."""

    @property
    def over(self) -> bool:
        return self.over_cpu or self.over_memory

    @property
    def left_to_undo(self) -> bool:
        """Off, with agents it paused or processes it lowered that it could not put back yet,
        kept low ones included."""
        return not self.on and bool(self.lowered or self.paused or self.kept_low)

    @property
    def undo_failed(self) -> bool:
        """Off, with something a try could still undo: an agent whose resume failed, or what it
        lowered while ``ps`` could not be read. Not the processes kept low, which only their
        end undoes."""
        return not self.on and bool(self.lowered or self.paused)

    def retry_due(self, now: datetime) -> bool:
        """Whether an off tick tries again now what is left to undo."""
        return self.tried_at is None or not timedelta(0) <= now - self.tried_at < RETRY_EVERY

    def left_said(self) -> str | None:
        """What turning off left undone, in words; ``None`` when nothing is."""
        if not self.left_to_undo:
            return None
        parts = []
        if self.paused:
            parts.append("still paused: " + ", ".join(each.label for each in self.paused))
        if self.lowered:
            parts.append(f"{len(self.lowered)} process(es) still at background priority")
        if self.kept_low:
            parts.append(kept_low_said(len(self.kept_low)))
        return "; ".join([*parts, retry_said()])

    def fresh(self, now: datetime, within: float = FRESH_SECONDS) -> bool:
        """Whether its reading is recent enough to stand for now."""
        return self.measured_at is not None and timedelta(0) <= now - self.measured_at <= timedelta(
            seconds=within
        )

    def as_json(self) -> dict[str, Any]:
        return {
            "on": self.on,
            "since": _iso(self.since),
            "measured_at": _iso(self.measured_at),
            "usage": self.usage.as_json() if self.usage is not None else None,
            "over_cpu": self.over_cpu,
            "over_memory": self.over_memory,
            "cpu_limit": self.cpu_limit,
            "memory_limit": self.memory_limit,
            "memory_over_since": _iso(self.memory_over_since),
            "last_note_at": _iso(self.last_note_at),
            "lowered": [
                {"pid": pid, "started": at.isoformat()} for pid, at in sorted(self.lowered.items())
            ],
            "sessions": [
                {"pid": sid, "started": at.isoformat()} for sid, at in sorted(self.sessions.items())
            ],
            "paused": [each.as_json() for each in self.paused],
            "kept_low": [
                {"pid": pid, "started": at.isoformat()} for pid, at in sorted(self.kept_low.items())
            ],
            "problem": self.problem,
            "tried_at": _iso(self.tried_at),
            "last_pause_at": _iso(self.last_pause_at),
            "ticked_by": self.ticked_by,
        }

    @classmethod
    def from_saved(cls, data: object) -> State:
        """The state ``data`` holds; what does not read is left at its default."""
        if not isinstance(data, Mapping):
            return cls()
        lowered = data.get("lowered")
        paused = data.get("paused")
        problem = data.get("problem")
        ticked_by = data.get("ticked_by")
        return cls(
            on=data.get("on") is True,
            since=_when(data.get("since")),
            measured_at=_when(data.get("measured_at")),
            usage=Usage.from_saved(data.get("usage")),
            over_cpu=data.get("over_cpu") is True,
            over_memory=data.get("over_memory") is True,
            cpu_limit=_whole(data.get("cpu_limit")),
            memory_limit=_whole(data.get("memory_limit")),
            memory_over_since=_when(data.get("memory_over_since")),
            last_note_at=_when(data.get("last_note_at")),
            lowered=_lowered_from(lowered),
            sessions=_lowered_from(data.get("sessions")),
            paused=tuple(
                each
                for each in (Paused.from_saved(item) for item in paused or [])
                if each is not None
            )
            if isinstance(paused, list)
            else (),
            kept_low=_lowered_from(data.get("kept_low")),
            problem=problem if isinstance(problem, str) else None,
            tried_at=_when(data.get("tried_at")),
            last_pause_at=_when(data.get("last_pause_at")),
            ticked_by=ticked_by if isinstance(ticked_by, str) else None,
        )


def _lowered_from(data: object) -> dict[int, datetime]:
    """The lowered pids ``data`` keeps, each with its start; one that does not read is left
    out (no start, no way to tell it from a pid reused since)."""
    found: dict[int, datetime] = {}
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, Mapping):
            continue
        pid, at = _whole(item.get("pid")), _when(item.get("started"))
        if pid and at is not None:
            found[pid] = at
    return found


def _iso(when: datetime | None) -> str | None:
    return when.isoformat() if when is not None else None


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.utcoffset() is not None else None


def state_path() -> Path:
    return paths.run_dir() / STATE_NAME


def read_state(path: Path | None = None) -> State:
    """What the last tick kept; a fresh :class:`State` when there is none or it will not read."""
    try:
        data = json.loads((path or state_path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return State()
    return State.from_saved(data)


def write_state(state: State, path: Path | None = None) -> None:
    """Keep ``state`` for the next tick and the readers; a write that fails is logged."""
    target = path or state_path()
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic.write_replacing(target, json.dumps(state.as_json()), durable=False, owner_only=True)
    except OSError:
        _log.warning("power saver could not keep what it found", exc_info=True)


def _now() -> datetime:
    return datetime.now(UTC)


# --- step 1: priority ---------------------------------------------------------------------------

PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000
"""``<sys/resource.h>``: what ``taskpolicy -b -p`` passes to ``setpriority`` (``-B``: 0)."""
LINUX_NICE = 19
LINUX_IDLE_CLASS = "3"
LINUX_NO_CLASS = "0"
"""``ionice``'s idle class, and its "none" (the default: best effort by the nice value)."""


class Priority(Protocol):
    """How processes are put at background priority and back: one per platform, or a test's."""

    def lower_priority(self, pids: Sequence[int]) -> frozenset[int]:
        """Put ``pids`` at background priority; the ones that are now."""
        ...

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        """Give ``pids`` normal priority back; the ones that have it now."""
        ...


SetPriority = Callable[[int, int, int], None]
"""``os.setpriority``, or a test's fake."""


def _setpriority(which: int, who: int, priority: int) -> None:
    if sys.platform == "win32":  # no such call there; and the guard mypy reads
        raise OSError(errno.ENOSYS, "no setpriority on Windows")
    os.setpriority(which, who, priority)


def _each(pids: Sequence[int], call: Callable[[int], None]) -> frozenset[int]:
    """The pids ``call`` went through for; one that ended meanwhile, or that this user may not
    change, is left out."""
    done: set[int] = set()
    for pid in pids:
        try:
            call(pid)
        except OSError:  # ESRCH: it ended; EPERM / EACCES: not ours to change
            continue
        done.add(pid)
    return frozenset(done)


@dataclass
class DarwinPriority:
    """macOS: ``setpriority(PRIO_DARWIN_PROCESS, pid, PRIO_DARWIN_BG)``, what ``taskpolicy -b -p
    <pid>`` calls (its man page: "-b … setpriority(2) with a priority of PRIO_DARWIN_BG"), and
    ``0`` as ``-B`` "moves target process out of PRIO_DARWIN_BG". On Apple silicon a background
    process runs on the efficiency cores, its disk and network throttled. No root for one's
    own processes."""

    call: SetPriority = _setpriority

    def lower_priority(self, pids: Sequence[int]) -> frozenset[int]:
        return _each(pids, lambda pid: self.call(PRIO_DARWIN_PROCESS, pid, PRIO_DARWIN_BG))

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        return _each(pids, lambda pid: self.call(PRIO_DARWIN_PROCESS, pid, 0))


Runner = Callable[[Sequence[str]], int]
"""Runs a command and returns its exit status: ``ionice``'s, or a test's fake."""


def _run_quietly(argv: Sequence[str]) -> int:
    from aisquare.core.spawn import spawn_close_fds

    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=False,
            close_fds=spawn_close_fds(list(argv)),
        )
    except (OSError, subprocess.SubprocessError):
        return -1
    return done.returncode


def _threads(pid: int) -> list[int]:
    """Every thread of ``pid`` (``/proc/<pid>/task``): on Linux a nice value and an I/O class
    are each thread's, and ``setpriority(PRIO_PROCESS, pid)`` changes only the thread ``pid``
    names. ``[pid]`` when the folder will not read."""
    try:
        tids = sorted(int(name) for name in os.listdir(f"/proc/{pid}/task") if name.isdigit())
    except OSError:
        return [pid]
    return tids or [pid]


@dataclass
class LinuxPriority:
    """Linux: nice 19 (``setpriority(PRIO_PROCESS)``) and the idle I/O class (``ionice -c3``,
    one ``ionice`` for every thread a tick lowers), on every thread of each process
    (:func:`_threads`): a multi-threaded agent's other threads kept nice 0 otherwise. Back:
    nice 0, which an unprivileged user may not set again on most systems (``RLIMIT_NICE``):
    those processes keep nice 19 until they end, and are not counted as restored; and
    ``ionice -c0``, the default class. A process counts as done when its own thread is."""

    call: SetPriority = _setpriority
    run: Runner = _run_quietly
    ionice: str | None = field(default_factory=lambda: shutil.which("ionice"))
    threads: Callable[[int], list[int]] = _threads

    def _set_every_thread(self, pid: int, value: int) -> None:
        prio = getattr(os, "PRIO_PROCESS", 0)
        self.call(prio, pid, value)  # the process's own thread: its failure is the pid's
        for tid in self.threads(pid):
            if tid != pid:
                with contextlib.suppress(OSError):  # a thread that ended meanwhile
                    self.call(prio, tid, value)

    def _every_thread(self, pids: Iterable[int]) -> list[str]:
        return [str(tid) for pid in sorted(pids) for tid in self.threads(pid)]

    def lower_priority(self, pids: Sequence[int]) -> frozenset[int]:
        done = _each(pids, lambda pid: self._set_every_thread(pid, LINUX_NICE))
        if done and self.ionice:
            self.run([self.ionice, "-c", LINUX_IDLE_CLASS, "-p", *self._every_thread(done)])
        return done

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        if pids and self.ionice:
            self.run([self.ionice, "-c", LINUX_NO_CLASS, "-p", *self._every_thread(pids)])
        return _each(pids, lambda pid: self._set_every_thread(pid, 0))


class NoPriority:
    """Where rlx runs no fleet (native Windows): nothing to lower."""

    def lower_priority(self, pids: Sequence[int]) -> frozenset[int]:
        return frozenset()

    def restore_priority(self, pids: Sequence[int]) -> frozenset[int]:
        return frozenset()


def priority_for(platform: str = sys.platform) -> Priority:
    """This platform's :class:`Priority`."""
    if platform == "darwin":
        return DarwinPriority()
    if platform.startswith("linux"):
        return LinuxPriority()
    return NoPriority()


PLATFORM_STEPS: dict[str, str] = {
    "darwin": "background priority (taskpolicy -b), hold, notes, pause",
    "linux": "nice 19 and idle I/O, hold, notes, pause",
    "win32": "nothing: rlx runs no agents here",
}
"""Which steps each platform gets, as ``rlx power-saver status`` says it."""


def steps_here(platform: str = sys.platform) -> str:
    return PLATFORM_STEPS.get(
        "linux" if platform.startswith("linux") else platform, PLATFORM_STEPS["win32"]
    )


def ticks_here(platform: str = sys.platform) -> bool:
    """Whether a tick has anything to do on ``platform``: not on Windows, where rlx runs no
    agents (:data:`PLATFORM_STEPS`) and a tick would only find ``ps`` unread."""
    return platform != "win32"


# --- step 3: the managers' note -------------------------------------------------------------------


def note_on(settings: PowerSaverSettings, usage: Usage | None) -> str:
    """The note a manager gets as power saver turns on, and again while rlx stays over: the
    design's words, with the limits and where rlx is."""
    at = (
        f"{_percent(usage.cpu_percent)} / {_percent(usage.memory_percent)}"
        if usage is not None
        else "not measured yet"
    )
    if usage is not None and usage.pressure in PRESSURE_OVER:
        at += f", {usage.pressure_said()}"
    return (
        f"Your person needs the machine right now (power saver: {settings.cpu_percent}% CPU / "
        f"{settings.memory_percent}% memory; rlx is at {at}). Don't start test suites or "
        "builds, don't spawn, let idle agents go, keep the fewest agents working."
    )


NOTE_OFF = (
    "Power saver is off: carry on. Agents run at normal priority again, and spawns and test "
    "runs are no longer held for it."
)


def note_off(kept_low: int, unread: int, platform: str = sys.platform) -> str:
    """The note managers get as power saver turns off: :data:`NOTE_OFF` when every process it
    lowered has normal priority back. Otherwise it claims no such thing, and says what keeps a
    lower priority: ``kept_low`` processes this user may not raise (:func:`kept_low_said`; on
    Linux, every one it lowered), ``unread`` ones waiting for ``ps`` to read."""
    if not kept_low and not unread:
        return NOTE_OFF
    left = [kept_low_said(kept_low, platform)] if kept_low else []
    if unread:
        left.append(f"{unread} process(es) get normal priority back once rlx can read ps")
    return (
        "Power saver is off: carry on. Spawns and test runs are no longer held for it; "
        f"{'; '.join(left)}."
    )


def note_due(state: State, now: datetime, verdict: Verdict) -> bool:
    """Whether the managers get the note again now: rlx over a limit, and none sent in the
    last :data:`NOTE_EVERY` (the one sent as it turned on counts)."""
    if not verdict.over:
        return False
    return state.last_note_at is None or now - state.last_note_at >= NOTE_EVERY


# --- step 4: pausing idle agents ------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    """A live agent, as step 4 weighs it: its row, its own resident memory (its tree less what
    its tools started: ``fleet_top.agent_rss_kb``), and whether it may be paused now
    (``None``: not asked)."""

    row: FleetAgent
    rss_kb: int
    idle: bool | None = None


def never_paused(row: FleetAgent) -> bool:
    """A manager (it runs the others, and would be gone for the team's whole pause) or the
    captain, by its row as the fleet's own bulk pause knows it (``fleet.is_the_captains_row``,
    whatever the captain switch says now): never paused by power saver."""
    from aisquare.services import fleet as fleet_service

    return row.is_manager or row.is_bossman or fleet_service.is_the_captains_row(row)


def never_lowered(row: FleetAgent) -> bool:
    """The captain, by its row as :func:`never_paused` knows it: the owner's own chat, so never
    at background priority, nor its session recorded. Every other agent's tree is lowered."""
    from aisquare.services import fleet as fleet_service

    return fleet_service.is_the_captains_row(row)


def pick_to_pause(
    candidates: Iterable[Candidate], idle: Callable[[FleetAgent], bool]
) -> FleetAgent | None:
    """The agent to pause now: the largest (its own memory) among those that are no manager or
    captain, asked largest first whether it may be paused (``idle``: at its empty prompt with
    no work of its own running), the first that may. ``None`` when none may. Each is asked
    only until one answers yes."""
    ranked = sorted(
        (each for each in candidates if not never_paused(each.row)),
        key=lambda each: (-each.rss_kb, each.row.label),
    )
    for each in ranked:
        if each.idle if each.idle is not None else idle(each.row):
            return each.row
    return None


# --- the tick ------------------------------------------------------------------------------------


@dataclass
class Seams:
    """What a tick reads and does, each replaceable by a test: the fleet's rows and their panes'
    pids, ``ps``, the machine, the priority calls, the board, the fleet's pause and resume,
    and its holds on spawns."""

    rows: Callable[[], list[FleetAgent]]
    roots: Callable[[list[FleetAgent]], dict[str, int]]
    read_ps: process_table.Reader | None
    machine: Callable[[], tuple[Machine, Pressure]]
    own: Callable[[], list[int]]
    priority: Priority
    note: Callable[[FleetAgent, str], None]
    idle: Callable[[FleetAgent], bool]
    pause: Callable[[FleetAgent], None]
    resume: Callable[[Paused], bool]
    release_holds: Callable[[], int]
    screen: Callable[[FleetAgent], list[str] | None]
    """An agent's screen, its pane captured where its launch record places it; ``None``
    when it could not be."""
    clock: Callable[[], datetime] = _now
    platform: str = sys.platform
    session_of: Callable[[int], int | None] = field(default=lambda pid: _session_of(pid))
    """A process's session id (``getsid``), or ``None`` where it cannot be read."""


def _session_of(pid: int) -> int | None:
    """``pid``'s session id: ``getsid``, which macOS and Linux answer for any process (no
    privilege); ``None`` for one that ended, and on Windows, which has none."""
    getsid = getattr(os, "getsid", None)
    if getsid is None:
        return None
    try:
        sid = getsid(pid)
    except OSError:
        return None
    return sid if isinstance(sid, int) else None


def default_seams() -> Seams:
    """The real ones: the store's live rows, tmux, ``ps``, the board, the fleet."""
    return Seams(
        rows=_live_rows,
        roots=_agent_roots,
        read_ps=None,
        machine=machine_now,
        own=_own_pids,
        priority=priority_for(),
        note=_note_to_manager,
        idle=_idle,
        pause=_pause,
        resume=_resume,
        release_holds=_release_holds,
        screen=_agent_screen,
    )


def _live_rows() -> list[FleetAgent]:
    from aisquare.core.store import store_session

    with store_session() as store:
        return list(store.live_fleet_agents())


def _agent_roots(rows: list[FleetAgent]) -> dict[str, int]:
    from aisquare.services import fleet_top

    return fleet_top.agent_roots(rows)


def _own_pids() -> list[int]:
    """rlx's own processes: every asq and the service on this host (the instance registry),
    the tick's own process among them when it is one. Not a command's (``rlx power-saver
    status``), whose own start-up would read as rlx's load. None when the registry cannot be
    read."""
    from aisquare.core import instances

    with contextlib.suppress(Exception):
        here = instances.host_name()
        return sorted({i.pid for i in instances.live_instances(prune=False) if i.host == here})
    return []


def _note_to_manager(row: FleetAgent, text: str) -> None:
    """One note on the board ``row`` (a manager) reads, addressed to the manager: the board's
    own write, which wakes it (``team.add_note``)."""
    from aisquare.services import fleet as fleet_service
    from aisquare.services import team as team_service

    team_service.add_note(
        text, to_role="manager", board_id=fleet_service._board_of_row(row), manager=row.manager
    )


def _idle(row: FleetAgent) -> bool:
    """Whether ``row``'s agent sits at its idle, empty prompt, read from its screen as the
    fleet reads it before it types (``fleet.quiet_prompt_refusal``)."""
    from aisquare.services import fleet as fleet_service

    try:
        return fleet_service.quiet_prompt_refusal(row) is None
    except Exception:  # a screen that could not be read is no idle prompt
        return False


def _pause(row: FleetAgent) -> None:
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service

    with store_session() as store:
        project = store.get_project(row.project_id)
    if project is None:
        raise LookupError(f"{row.label}'s project is gone")
    fleet_service.pause_agent(project, row.label, agent_id=row.id, actor=ACTOR)


class StaysPaused(Exception):
    """An agent power saver paused that turning off leaves paused, and forgets: its project
    is paused by the owner since (``fleet.is_paused``), and the owner's resume of the project
    brings it back with the rest; or its conversation is open under another label
    (``fleet.AlreadyBack``, #1014). Its text is what the report says."""


def _resume(paused: Paused) -> bool:
    """``paused``'s agent started again, as ``fleet resume`` starts it, if it is still the pause
    power saver made (its label's newest row, ended by that pause); ``False`` when another hand
    resumed or stopped it meanwhile, which is left as it is. :class:`StaysPaused` while its
    project is paused: the owner's pause of the whole project leaves an agent already paused
    alone, so a restart here would run it alone in a project the owner paused."""
    from aisquare.core.store import store_session
    from aisquare.services import fleet as fleet_service

    with store_session() as store:
        row = store.get_fleet_agent(paused.agent_id)
        project = store.get_project(paused.project_id)
        head = store.fleet_agent_by_label(paused.project_id, paused.label, live_only=False)
    if row is None or project is None or head is None or head.id != row.id:
        return False
    if row.ended_at is None or row.paused_at is None:
        return False
    if fleet_service.is_paused(project):
        raise StaysPaused(f"{paused.label} stays paused with its project")
    try:
        fleet_service.restart(
            project, paused.label, agent_id=paused.agent_id, spawned_by="user", verb="resume"
        )
    except fleet_service.AlreadyBack as back:
        if back.live.label != paused.label:
            raise StaysPaused(f"{paused.label} stays paused: {back}") from None
        return False  # resumed by another hand meanwhile: left as it is
    return True


def _agent_screen(row: FleetAgent) -> list[str] | None:
    """``row``'s pane captured where its launch record places it (``fleet.resolve_place``),
    or ``None``: what :func:`fleet_top.own_work_running` reads its footer from."""
    from aisquare.core.tmux import TmuxError
    from aisquare.services import fleet as fleet_service

    placement = fleet_service.resolve_place(row)
    if not isinstance(placement, fleet_service.Placed):
        return None
    try:
        return list(placement.pane.captured())
    except (TmuxError, OSError):
        return None


def _release_holds() -> int:
    from aisquare.services import fleet as fleet_service

    return fleet_service.release_power_saver_holds()


@dataclass(frozen=True)
class Reading:
    """One look at the fleet: its rows, their roots, the table, and rlx's share."""

    rows: list[FleetAgent]
    roots: dict[str, int]
    table: process_table.Table | None
    usage: Usage | None
    read_at: datetime | None = None
    """The clock read right after ``ps`` was: what each start is read back from
    (:func:`starts`), so the time the store, tmux, a resume or a restore took around it never
    moves a start past :data:`START_SLACK`."""

    def started(self, fallback: datetime) -> dict[int, datetime]:
        """When each process in the table started (:func:`starts`), from :attr:`read_at`
        (``fallback`` for a reading made without one); nothing while ``ps`` is unread."""
        if self.table is None:
            return {}
        return starts(self.table, self.read_at or fallback)

    def lowered_roots(self) -> list[int]:
        """The roots of the trees priority acts on: every agent's but the captain's
        (:func:`never_lowered`)."""
        return [
            self.roots[row.id]
            for row in self.rows
            if row.id in self.roots and not never_lowered(row)
        ]

    def agent_pids(self) -> frozenset[int]:
        """Every process in every agent tree priority acts on (:meth:`lowered_roots`)."""
        if self.table is None:
            return frozenset()
        pids: set[int] = set()
        for root in self.lowered_roots():
            pids |= _tree_pids(self.table, root)
        return frozenset(pids)

    def agents_own_rss(self, row: FleetAgent) -> int:
        """The agent's own memory, never its work's (``fleet_top.agent_rss_kb``): its tree's
        less what its tools started."""
        from aisquare.services import fleet_top

        root = self.roots.get(row.id)
        if root is None or self.table is None:
            return 0
        return fleet_top.agent_rss_kb(row, self.table, root)

    def work_running_in(self, row: FleetAgent, lines: list[str] | None) -> str | None:
        """Why ``row``'s agent has work of its own running (``fleet_top.own_work_running``),
        from its screen ``lines`` and this tick's ``ps``."""
        from aisquare.services import fleet_top

        return fleet_top.own_work_running(
            row, root=self.roots.get(row.id), table=self.table, lines=lines
        )


def file_events_held(clock: Callable[[], float] = time.monotonic) -> int | None:
    """What macOS's file-event service holds, read at most every :data:`FILE_EVENTS_EVERY_S`."""
    global _file_events_read
    now = clock()
    last = _file_events_read
    if last is None or now - last[0] >= FILE_EVENTS_EVERY_S:
        last = _file_events_read = (now, file_events.footprint_bytes())
    return last[1]


def read_fleet(seams: Seams) -> Reading:
    """The fleet now, with ONE ``ps``: rows, their panes' pids, and rlx's share."""
    rows = seams.rows()
    roots = seams.roots(rows) if rows else {}
    table = process_table.read(seams.read_ps)
    read_at = seams.clock()  # right after ps: each start is etime back from it
    if table is None:
        return Reading(rows, roots, None, None, read_at)
    servers = {table.procs[root].ppid for root in roots.values() if root in table.procs}
    machine, pressure = seams.machine()
    usage = share_of_rlx(
        table,
        roots.values(),
        seams.own(),
        machine,
        pressure=pressure,
        singles=servers - {0, 1},
    )
    if pressure in PRESSURE_OVER:  # read only then: the one time it is named
        usage = replace(usage, file_events=file_events_held())
    return Reading(rows, roots, table, usage, read_at)


ENFORCED_ELSEWHERE = "another rlx enforces power saver"
""":attr:`Report.skipped` when another rlx holds the tick (:data:`LOCK_NAME`): this tick did
nothing, and that rlx does what the switch says at its own next one."""


@dataclass(frozen=True)
class Report:
    """What one tick did, for the service's health and the logs."""

    state: State
    did: tuple[str, ...] = ()
    skipped: str | None = None
    """Why the tick did nothing: off, or another rlx enforces."""

    def said(self) -> str:
        """What it did, rlx's share, what it could not do, and what turning off left undone:
        the CLI's "Now:" line and the service's health."""
        if self.skipped is not None:
            return self.skipped
        state = self.state
        usage = state.usage
        said = [*self.did, f"rlx at {usage.said()}" if usage is not None else "rlx not measured"]
        if state.problem:
            said.append(f"not done: {state.problem}")
        left = state.left_said()
        if left:
            said.append(left)
        return "; ".join(said)


def tick_power_saver(
    seams: Seams | None = None,
    *,
    settings: PowerSaverSettings | None = None,
    state_file: Path | None = None,
    lock_file: Path | None = None,
    by: str = "rlx",
) -> Report:
    """One tick of power saver: turn it on or off as the switch now says, or, while it is on,
    measure and take each step. One at a time per home (:data:`LOCK_NAME`): a tick that finds
    the lock held does nothing. Never raises for what a step could not do: that step is said
    in the report and the state, and the next tick tries again. ``by`` is who takes it, kept
    as :attr:`State.ticked_by` (the CLI's own is :data:`CLI_TICK`)."""
    if settings is None:
        from aisquare.services.settings import power_saver_settings

        settings = power_saver_settings()
    lock = lock_file or (paths.run_dir() / "locks" / LOCK_NAME)
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        with locking.holding(lock, wait_s=0):
            return _tick_held(seams, settings, state_file, by)
    except TimeoutError:
        return Report(read_state(state_file), skipped=ENFORCED_ELSEWHERE)


_tui_ticked: float | None = None
"""When (``time.monotonic``) :func:`tui_tick_due` last looked."""


def tui_tick_due(
    settings: PowerSaverSettings,
    *,
    every: float = TICK_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Whether a TUI, where no rlx service hosts the tick (``cli.ui.app``'s frame read, which
    picks it as the held-back nudges are picked), starts one tick now, in a worker of its own:
    a pause waits out its grace and a turn-off resumes agents, never inside the frame's read.
    At most one look every ``every`` seconds, and none while power saver is off with nothing
    left to undo, so an asq with it off reads one small file now and then and writes
    nothing."""
    global _tui_ticked
    now = clock()
    if _tui_ticked is not None and 0 <= now - _tui_ticked < every:
        return False
    _tui_ticked = now
    if settings.enabled:
        return True
    state = read_state()
    return state.on or state.left_to_undo


def _tick_held(
    seams: Seams | None, settings: PowerSaverSettings, state_file: Path | None, by: str
) -> Report:
    state = read_state(state_file)
    if not settings.enabled and not state.on and not state.left_to_undo:
        return Report(state, skipped="off")
    seams = seams or default_seams()
    now = seams.clock()
    if not settings.enabled:
        if not state.on and not state.retry_due(now):
            return Report(state, skipped=f"off; {state.left_said()}")
        report = _turn_off(seams, state, now)
    else:
        report = _keep_to_it(seams, settings, state, now)
    report = replace(report, state=replace(report.state, ticked_by=by))
    write_state(report.state, state_file)
    return report


def _managers(rows: Iterable[FleetAgent]) -> list[FleetAgent]:
    """One running manager row a board: a note is the board's, read by each manager on it. Each
    of a project's several has a board of its own (MM1)."""
    seen: set[tuple[str, str | None]] = set()
    found = []
    for row in rows:
        board = (row.board or row.project_id, row.manager)
        if row.is_manager and board not in seen:
            seen.add(board)
            found.append(row)
    return found


def _tell(seams: Seams, rows: Iterable[FleetAgent], text: str, did: list[str]) -> list[str]:
    """``text`` to every running manager's board; what went wrong, by manager."""
    told, failed = 0, []
    for manager in _managers(rows):
        try:
            seams.note(manager, text)
            told += 1
        except Exception as exc:  # one board that will not take it never costs the others
            failed.append(f"{manager.label}: {type(exc).__name__}: {exc}")
    if told:
        did.append(f"told {told} manager{'s' if told != 1 else ''}")
    return failed


def _keep_to_it(seams: Seams, settings: PowerSaverSettings, state: State, now: datetime) -> Report:
    did: list[str] = []
    problems: list[str] = []
    reading = read_fleet(seams)
    usage = reading.usage
    verdict = judge(usage, settings, seams.platform) if usage is not None else Verdict(False, False)
    if usage is None:
        problems.append("ps could not be read: nothing measured")
    # Step 3: the managers, as it turns on, and again while over.
    last_note = state.last_note_at
    if not state.on:
        problems += _tell(seams, reading.rows, note_on(settings, usage), did)
        last_note = now
        did.insert(0, "turned on")
    elif note_due(replace(state, last_note_at=last_note), now, verdict):
        problems += _tell(seams, reading.rows, note_on(settings, usage), did)
        last_note = now
    # Step 1: every agent process at background priority, each new one as it is seen. One it
    # lowered is kept while ps lists that process (detached from its tree or not), forgotten
    # once it ended or its pid is another's.
    lowered = dict(state.lowered)
    sessions = dict(state.sessions)
    if reading.table is not None:  # unread, what it lowered is kept for its turn-off
        started = reading.started(now)
        lowered = still_ours(state.lowered, started)
        fresh = sorted(pid for pid in reading.agent_pids() if pid in started and pid not in lowered)
        done = seams.priority.lower_priority(fresh) if fresh else frozenset()
        lowered.update((pid, started[pid]) for pid in done)
        if done:
            did.append(f"lowered {len(done)} new process(es)")
        sessions = _agent_sessions(seams, reading.lowered_roots(), started, state.sessions)
    # Step 4: memory over for PAUSE_AFTER, one agent with nothing of its own running at a
    # time, PAUSE_EVERY apart, the largest (its own memory) first. Never for pressure macOS's
    # file-event service causes (FS1): a pause would cost an agent and bring none of it back.
    over_since = (state.memory_over_since or now) if verdict.memory_over else None
    paused = list(state.paused)
    last_pause = state.last_pause_at
    spaced = last_pause is None or not timedelta(0) <= now - last_pause < PAUSE_EVERY
    if (
        over_since is not None
        and (verdict.memory or usage is None or not usage.file_events_heavy)
        and now - over_since >= PAUSE_AFTER
        and spaced
        and reading.table is not None
    ):
        candidates = [
            Candidate(row, reading.agents_own_rss(row))
            for row in reading.rows
            if row.id in reading.roots
        ]

        def may_pause(row: FleetAgent) -> bool:
            # Nothing of its own running (its screen's footer, this tick's ps), then its
            # idle, empty prompt as the fleet asks before it types.
            return reading.work_running_in(row, seams.screen(row)) is None and seams.idle(row)

        try:
            chosen = pick_to_pause(candidates, may_pause)
            if chosen is not None:
                seams.pause(chosen)
                paused.append(Paused(chosen.id, chosen.project_id, chosen.label, now))
                last_pause = now
                did.append(f"paused {chosen.label}, idle at its prompt with nothing running")
        except Exception as exc:  # the next tick asks again
            problems.append(f"pause: {type(exc).__name__}: {exc}")
    new = State(
        on=True,
        since=state.since if state.on else now,
        measured_at=now,
        usage=usage,
        over_cpu=verdict.cpu,
        over_memory=verdict.memory_over,
        cpu_limit=settings.cpu_percent,
        memory_limit=settings.memory_percent,
        memory_over_since=over_since,
        last_note_at=last_note,
        lowered=lowered,
        sessions=sessions,
        paused=tuple(paused),
        kept_low=state.kept_low,
        problem="; ".join(problems) or None,
        last_pause_at=last_pause,
    )
    if verdict.over and usage is not None:
        did.append(verdict.why(usage, settings))
    return Report(new, tuple(did))


def _turn_off(seams: Seams, state: State, now: datetime) -> Report:
    """Power saver turned off: normal priority back for the processes rlx lowered (and what
    they started since, which took their priority), exactly the agents it paused resumed, its
    holds on spawns released, and "carry on" to the managers, so that note is true at once.

    What it could not undo stays in the state, and a later tick tries again while the switch
    stays off (:data:`RETRY_EVERY`): an agent whose resume failed, and the processes it lowered
    while ``ps`` could not be read (never the raw pids then: one may be another's since). The
    managers are told once, as it turns off."""
    turning = state.on
    did: list[str] = ["turned off" if turning else "tried again"]
    problems: list[str] = []
    reading = read_fleet(seams)
    lowered, kept_low = _put_back(seams, reading, state, now, did, problems)
    paused = _resume_paused(seams, state.paused, did, problems)
    try:
        released = seams.release_holds()
        if released:
            did.append(f"released {released} hold{'s' if released != 1 else ''} on spawns")
    except Exception as exc:  # a hold left lapses at its own time
        problems.append(f"holds: {type(exc).__name__}: {exc}")
    if turning:
        said = note_off(len(kept_low), len(lowered), seams.platform)
        problems += _tell(seams, reading.rows, said, did)
    left = bool(lowered or paused or kept_low)
    unread = bool(lowered)  # ps did not read: its sessions wait for the try that reads it
    return Report(
        State(
            on=False,
            since=state.since if unread else None,
            measured_at=now,
            usage=reading.usage,
            lowered=lowered,
            sessions=dict(state.sessions) if unread else {},
            paused=paused,
            kept_low=kept_low,
            problem="; ".join(problems) or None,
            tried_at=now if left else None,
        ),
        tuple(did),
    )


def _put_back(
    seams: Seams,
    reading: Reading,
    state: State,
    now: datetime,
    did: list[str],
    problems: list[str],
) -> tuple[dict[int, datetime], dict[int, datetime]]:
    """Normal priority back for what rlx lowered that ``ps`` still lists as that process, what
    an earlier try kept low, what was started under either since, and what is still in an
    agent's session from while it was on (:func:`in_agent_sessions`): what is left to put back
    once ``ps`` reads (all of it while it is unread), and what kept its lower priority, each by
    pid with its start, so a later try (and the status) goes on from it while it runs."""
    if not state.lowered and not state.kept_low and not state.sessions:
        return {}, {}
    if reading.table is None:
        problems.append(
            f"ps could not be read: {len(state.lowered)} process(es) stay at background "
            "priority until it reads"
        )
        return dict(state.lowered), dict(state.kept_low)

    def found(table: process_table.Table, started: Mapping[int, datetime]) -> set[int]:
        ours = still_ours({**state.lowered, **state.kept_low}, started)
        detached = in_agent_sessions(started, state.sessions, state.since, seams.session_of)
        return set(lowered_or_under(table, ours)) | set(detached)

    started = reading.started(now)
    back = sorted(found(reading.table, started))
    restored = seams.priority.restore_priority(back) if back else frozenset()
    # A child forked between that ps and its parent's restore took the background priority:
    # one more ps finds it (a later one would only find the restored parent's, which are not).
    again = process_table.read(seams.read_ps)
    started_again: dict[int, datetime] | None = None
    if again is not None:
        started_again = starts(again, seams.clock())  # the clock right after this ps
        more = sorted(found(again, started_again) - set(back))
        if more:
            restored |= seams.priority.restore_priority(more)
            back += more
        started = {**started, **started_again}
    kept_low = {pid: started[pid] for pid in back if pid not in restored and pid in started}
    if started_again is not None:
        # Kept low only while the second ps lists it as that process: one that ended during
        # the restore failed it (ESRCH) and is gone, not kept at a lower priority.
        kept_low = still_ours(kept_low, started_again)
    did.append(f"normal priority back for {len(restored)} process(es)")
    return {}, kept_low  # said by State.left_said, once, in the Now line and the health


def _agent_sessions(
    seams: Seams,
    roots: Iterable[int],
    started: Mapping[int, datetime],
    known: Mapping[int, datetime],
) -> dict[int, datetime]:
    """The agents' sessions: each lowered root's session id with its leader's start, added to
    the ones already known. One whose leader's pid is another process now is dropped: that
    session has ended, as a pid is not given again while a session holds it. One whose leader
    ended is kept, for what it started and detached may still run in it."""
    sessions = {
        sid: at
        for sid, at in known.items()
        if sid not in started or abs(started[sid] - at) <= START_SLACK
    }
    for root in roots:
        sid = seams.session_of(root)
        if sid is not None and sid not in sessions and sid in started:
            sessions[sid] = started[sid]
    return sessions


def in_agent_sessions(
    started: Mapping[int, datetime],
    sessions: Mapping[int, datetime],
    since: datetime | None,
    session_of: Callable[[int], int | None],
) -> frozenset[int]:
    """The processes still in one of the agents' ``sessions`` that started while power saver
    was on (from ``since``): what an agent started and detached at once (``cmd &`` or ``nohup``
    from a tool's shell that exits at once, a double fork), which took the background priority
    before any tick saw it in a tree, wherever it runs now. A session whose leader's pid is
    another process now is not the agent's any more. One that left its session (``setsid``)
    is not found: the limit, said in this module's docs."""
    if not sessions or since is None:
        return frozenset()
    ours = {
        sid
        for sid, at in sessions.items()
        if sid not in started or abs(started[sid] - at) <= START_SLACK
    }
    return frozenset(
        pid for pid, at in started.items() if at >= since - START_SLACK and session_of(pid) in ours
    )


def _resume_paused(
    seams: Seams, paused: Sequence[Paused], did: list[str], problems: list[str]
) -> tuple[Paused, ...]:
    """Each agent power saver paused, resumed; the ones whose resume failed, kept. One whose
    project the owner paused since stays paused and is forgotten, said (:class:`StaysPaused`)."""
    kept: list[Paused] = []
    resumed = 0
    for each in paused:
        try:
            resumed += bool(seams.resume(each))
        except StaysPaused as left:  # the project's resume is the owner's, and brings it back
            did.append(str(left))
        except Exception as exc:  # said and kept; the others are resumed all the same
            problems.append(f"resume {each.label}: {type(exc).__name__}: {exc}")
            kept.append(each)
    if resumed:
        did.append(f"resumed {resumed} agent{'s' if resumed != 1 else ''} it paused")
    return tuple(kept)


def starts(table: process_table.Table, now: datetime) -> dict[int, datetime]:
    """When each process in ``table`` started, by pid, read at ``now`` from ``ps``'s
    ``etime``: what tells a process rlx lowered from another given its pid since. One whose
    ``etime`` did not read is left out, and so never lowered."""
    return {
        pid: now - timedelta(seconds=proc.elapsed)
        for pid, proc in table.procs.items()
        if proc.elapsed is not None
    }


def still_ours(
    lowered: Mapping[int, datetime], started: Mapping[int, datetime]
) -> dict[int, datetime]:
    """The lowered pids still the processes rlx lowered: listed, with the start it kept
    (within :data:`START_SLACK`)."""
    kept: dict[int, datetime] = {}
    for pid, at in lowered.items():
        now_at = started.get(pid)
        if now_at is not None and abs(now_at - at) <= START_SLACK:
            kept[pid] = at
    return kept


def lowered_or_under(table: process_table.Table, lowered: Collection[int]) -> frozenset[int]:
    """The processes in ``lowered`` (still the ones rlx lowered, :func:`still_ours`) and every
    process started under one since, which took its priority, wherever it runs now: in an
    agent's tree, detached from it, or in a tree whose tmux did not answer. Never a process
    with no lowered one above it."""
    marked = set(lowered)
    found: set[int] = set()
    for pid in table.procs:
        node: int | None = pid
        seen: set[int] = set()
        while node is not None and node not in seen and node in table.procs:
            seen.add(node)
            if node in marked:
                found.add(pid)
                break
            parent = table.procs[node].ppid
            node = parent if parent != node else None
    return frozenset(found)


# --- what the hold, the gate and the surfaces read ------------------------------------------------


@dataclass(frozen=True)
class Now:
    """Power saver as it stands: its settings, rlx's share, and what is over."""

    settings: PowerSaverSettings
    usage: Usage | None
    verdict: Verdict
    state: State
    measured: bool
    """Measured here for want of a fresh tick, rather than read from one."""

    @property
    def over(self) -> bool:
        return self.settings.enabled and self.verdict.over


def now_reading(
    seams: Seams | None = None,
    *,
    settings: PowerSaverSettings | None = None,
    state_file: Path | None = None,
    at: datetime | None = None,
) -> Now:
    """Power saver now: the last tick's reading while it is fresh, else measured here with one
    ``ps`` (no rlx is ticking), acting on nothing. Never raises.

    With the last tick's reading stale, what turning off kept low (:attr:`State.kept_low`)
    is what this ``ps`` still lists as those processes (:func:`still_ours`), not what the
    file last said: after an off from the command line alone, with no rlx left to tick,
    ``status`` said "Kept low" of processes that had ended, until the next tick (PS1 review,
    NIT B). A fresh tick asked ``ps`` a moment ago. The file is left as it is: a tick
    forgets them."""
    if settings is None:
        from aisquare.services.settings import power_saver_settings

        settings = power_saver_settings()
    state = read_state(state_file)
    when = at or _now()
    fresh = state.fresh(when)
    usage: Usage | None = state.usage if fresh else None
    measured = False
    if usage is None:
        try:
            reading = read_fleet(seams or default_seams())
            usage = reading.usage
            measured = True
            if not fresh and state.kept_low and reading.table is not None:
                kept = still_ours(state.kept_low, reading.started(when))
                state = replace(state, kept_low=kept)
        except Exception:  # a store or tmux that will not answer: unread, so over nothing
            _log.info("power saver could not measure rlx", exc_info=True)
            usage = None
    verdict = judge(usage, settings) if usage is not None else Verdict(False, False)
    return Now(settings, usage, verdict, state, measured)


def busy_signal(seams: Seams | None = None) -> Signal | None:
    """Power saver as one of admission's busy signals (``core.load``): busy while it is on and
    rlx is over either limit, so a spawn is held with the reason "power saver" and ``fleet
    capacity`` names it; ``None`` while it is off (no signal at all), and on Windows, where
    rlx runs no fleet. Never raises."""
    from aisquare.services.settings import power_saver_settings

    settings = power_saver_settings()
    if not settings.enabled or sys.platform == "win32":
        return None
    threshold = f"{settings.cpu_percent}% CPU or {settings.memory_percent}% memory"
    if sys.platform == "darwin":
        threshold += " or memory pressure warn"
    try:
        found = now_reading(seams, settings=settings)
    except Exception:  # a probe is an answer or unknown, never a crash at spawn
        return Signal(SIGNAL_NAME, "on, rlx not measured", threshold, "unknown")
    if found.usage is None:
        return Signal(SIGNAL_NAME, "on, rlx not measured", threshold, "unknown")
    value = f"on, rlx at {found.usage.said()}"
    return Signal(SIGNAL_NAME, value, threshold, "busy" if found.verdict.over else "ok")
