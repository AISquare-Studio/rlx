"""Background processes an ended agent left running: found and said, never ended (FS1).

An agent's tools start processes of their own, and one put in the background outlives the
agent: its parent becomes ``launchd`` (``init``), and nothing ever ends it. One such script ran
for 2 days 18 hours after its agent, writing a 955 MB log and holding 1.1 GB, and nothing said
so. The watcher's tick (:func:`after_tick`) notes what each live fleet agent runs, in every
project, and once an agent has ended for good says what it left, in one quiet line on its board.
The Doctor's row (:func:`found_now`) lists them while they run.

**Nothing here sends a signal.** rlx says what it found and leaves it to the person: telling a
leftover from something the person, or another agent, uses by now cannot be certain (manager's
ruling on #936).

**Whose a process is.** One of three marks says it, never what it looks like:

- **It was seen under the agent.** Every tick notes the processes below each live agent's own
  (``agent_tmp``'s owner record has its pid), each by its pid and start, and the process groups
  they lead, each by its leader's start, for what a noted shell started and left between two
  ticks. Kept in ``~/.rlx/watch/agent-processes.json``. This finds any program.
- **Its temporary directory is the agent's.** ``TMPDIR`` is ``<home>/tmp/<key>`` in everything an
  agent starts (``agent_tmp.prepare``), so it names the agent and this home. Read from the
  kernel's own copy of the environment (``procs.invocation``), where each variable is apart:
  never from an argument, or another variable's value, that merely names one. macOS shows no
  environment of its own programs (``/bin/bash``, ``/usr/bin/tail``, ``/bin/sleep``): there this
  finds a ``python``, a ``node``, a ``java`` or a Homebrew tool, and nothing of macOS's own.
- **It works in the agent's own worktree**, the one rlx made for it: where an agent's commands
  run unless they go elsewhere. Readable of any program. An agent that runs in the project's
  own folder has no such mark: the person works there too.

**What is never said**, marked or not (:func:`spared`): a process whose parent still runs;
anything in a terminal; the person's apps and the system's own services; tmux and what else
serves more than its starter; rlx's own processes; a coding agent; and anything with one of
those, or a live agent, below it.

**When.** :data:`agent_tmp.GRACE` after the agent's END, however it ended and whether or not a
watcher ran then. A restart, a switch or a hand-over keeps the agent's key, so its processes are
its own still, and so are a paused agent's.

**What is missed.** A program of macOS's own (``bash``, ``tail``) that was started and detached
between two ticks by a command that ended between them too, unless it works in the agent's own
worktree. Everything of an agent whose ``TMPDIR`` is not rlx's (its binding or ``--env`` sets one,
or the home's path is too long for it, ``agent_tmp.MAX_BYTES``), but what works in its worktree:
such a launch leaves no owner record, so rlx has no pid to look below. Windows runs no fleet,
and nothing is read there.

**What can be said wrongly.** An app or a shared server this module does not know; and what the
person started in an agent's worktree, and detached. Each costs a line, and nothing else.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aisquare.core import atomic, paths, process_table, procs
from aisquare.models import FleetAgent
from aisquare.services import agent_tmp

if TYPE_CHECKING:
    from aisquare.core.store import ContextStore

PROGRAMS = frozenset({"aisquare", "asq", "relax", "rlx"})
"""Every name rlx's CLI is started as (``pyproject.toml``'s scripts)."""

SHARED = frozenset(
    {"tmux", "screen", "zellij", "ssh-agent", "gpg-agent", "dirmngr", "keyboxd", "scdaemon"}
    | {"watchman", "adb", "sccache", "bazel", "dockerd", "colima", "limactl", "gvproxy", "vfkit"}
    | {"git-credential-cache--daemon"}
)
"""Programs that go to the background to serve whoever asks next, not only the agent that
happened to start them. Matched without case: GNU screen's server calls itself ``SCREEN``."""

SHARED_BY_ARGUMENT: dict[str, tuple[str, ...]] = {
    "java": ("org.gradle.launcher.daemon", "org.jetbrains.kotlin.daemon"),
    "git": ("fsmonitor--daemon", "credential-cache--daemon"),
    "emacs": ("--daemon", "--bg-daemon", "--fg-daemon"),
}
"""The same, told by an argument: what the program's name starts with, and what one of its
arguments does. Gradle's and Kotlin's build daemons, git's, and Emacs's server."""

SYSTEM = ("/System/", "/usr/libexec/", "/usr/sbin/", "/sbin/", "/usr/lib/systemd/")
"""Where the system's own services run from. The shells and tools an agent runs are not there."""

APP_FOLDERS = ("/Applications/", "/opt/google/", "/snap/", "/app/", "/usr/share/code/")
APPS = frozenset(
    {"firefox", "firefox-bin", "firefox-esr", "chrome", "google-chrome", "chromium", "brave"}
    | {"chromium-browser", "msedge", "vivaldi-bin", "opera", "epiphany", "thunderbird"}
    | {"code", "code-insiders", "codium", "zed", "zed-editor", "subl", "sublime_text", "gedit"}
    | {"idea", "pycharm", "webstorm", "goland", "clion", "nautilus", "dolphin", "evince", "okular"}
    | {"gnome-terminal", "gnome-terminal-server", "konsole", "xfce4-terminal", "tilix", "xterm"}
    | {"alacritty", "kitty", "wezterm", "wezterm-gui", "ghostty", "foot", "terminator"}
    | {"slack", "discord", "spotify", "obsidian", "soffice.bin", "vlc", "mpv"}
)
"""The person's apps on Linux, by name: nothing in their path says they are one. An agent's
command that opens a link may be what starts the browser, which is the person's from then on."""

_XCODE_TOOLS = re.compile(r"^/(?:[^/]+/)*?Xcode[^/]*\.app/Contents/Developer/")
"""Xcode's developer tools: ``git``, ``python3`` and the compilers, kept inside an app."""
_PYTHON_APP = re.compile(r"/Python\.app/Contents/MacOS/[^/]+$")
"""The program of a framework Python, Apple's, Homebrew's and python.org's ``python3`` alike:
they run from inside a bundle of their own, and are no app of the person's."""

_TAKES_A_VALUE = frozenset({"-X", "-W"})
"""Python's options whose value is the next argument."""

GROUPS_KEPT = timedelta(minutes=2)
"""A noted process group is trusted only while ticks keep seeing someone in it, so after a
longer gap between two ticks none is: its number may be another group's by then, a live agent's
tool shell's among them (each leads a group of its own). Two ticks of the watcher's; a busy Mac
was measured to come round to a number again after three and a half minutes."""

SAY_EVERY = timedelta(days=1)
"""The least time between two lines about one agent."""

NAMED = 5
"""How many processes the Doctor's row names before it counts the rest."""

_PS = "/bin/ps"


@dataclass(frozen=True)
class Proc:
    """One of this user's processes, as one listing has it."""

    pid: int
    ppid: int
    pgid: int
    started: str
    """When it started, as ``core.procs`` writes it: with the pid, which process it is."""
    argv: tuple[str, ...]
    """What it was started as: the program, then each argument."""
    tty: bool = False
    """It has a controlling terminal: someone may be at it."""
    elapsed: int | None = None
    """Seconds since it started."""

    @property
    def program(self) -> str:
        """Its program, as it was started, less what a server writes after its name there
        (``ssh: /x/y [mux]``, ``tmux: server``)."""
        program = self.argv[0] if self.argv else ""
        return program if program.startswith("/") else program.partition(": ")[0]

    @property
    def name(self) -> str:
        """Its program's own name: ``bash`` for ``/bin/bash`` and for ``-bash``."""
        return self.program.rsplit("/", 1)[-1].lstrip("-").rstrip(":")


@dataclass
class Noted:
    """What the ticks have seen one agent run, by its key."""

    agent: str
    """The fleet row's id: when it ended, though its label is another agent's by now."""
    procs: dict[int, str] = field(default_factory=dict)
    """pid → start."""
    groups: dict[int, str] = field(default_factory=dict)
    """Process group → its leader's start."""
    said_at: datetime | None = None


@dataclass(frozen=True)
class Left:
    """What one ended agent left running, now."""

    key: str
    project: str
    label: str
    procs: tuple[Proc, ...]

    def said(self) -> str:
        """The board's line: the programs' names, never an argument, which may hold a secret."""
        count = len(self.procs)
        names = _listed(list(dict.fromkeys(_shown(proc.name) for proc in self.procs)))
        ages = [proc.elapsed for proc in self.procs if proc.elapsed is not None]
        oldest = f", the oldest for {age_said(max(ages))}" if ages else ""
        what = f"{count} background processes it started" if count != 1 else "a background process"
        runs = "still run" if count != 1 else "it started still runs"
        return (
            f"{self.label} has ended, and {what} {runs}: {names}{oldest}. rlx's Doctor lists "
            "what agents left behind; rlx ends none of it by itself."
        )


def ledger_path() -> Path:
    """Where the ticks keep what each agent was seen to run."""
    return paths.watch_dir() / "agent-processes.json"


def after_tick(now: datetime) -> list[Left]:
    """One tick: note what every live fleet agent runs, then say what the ended ones left, on
    each one's board, at most once in :data:`SAY_EVERY` an agent. What was said."""
    table = _table()
    if table is None:
        return []
    from aisquare.core.store import store_session

    ledger = _load(now)
    with store_session() as store:
        left = _look(ledger, store, table, now)
    said = []
    for found in left:
        noted = ledger[found.key]
        last = noted.said_at
        if last is not None and last <= now and now - last < SAY_EVERY:
            continue
        if _say(found):
            noted.said_at = now
            said.append(found)
    _save(ledger, now)
    return said


def found_now(now: datetime) -> list[Left] | None:
    """What ended agents left that still runs, for the Doctor: nothing is written or said.
    ``None`` where no watcher has noted anything, or the processes cannot be read."""
    if not ledger_path().exists():
        return None
    table = _table()
    if table is None:
        return None
    from aisquare.core.store import store_session

    with store_session() as store:
        return _look(_load(now), store, table, now)


def _look(
    ledger: dict[str, Noted], store: ContextStore, table: Mapping[int, Proc], now: datetime
) -> list[Left]:
    """Note what is there in ``ledger``, and what the ended agents among it left."""
    heads = store.fleet_label_heads()
    newest = _newest(heads)
    roots = _note_live(ledger, newest, table)
    _note_marked(ledger, newest, table, [row.cwd for row in heads if row.ended_at is None])
    left = []
    for key, noted in list(ledger.items()):
        row = newest.get(key) or store.get_fleet_agent(noted.agent)
        if not noted.procs and not noted.groups and key not in newest:
            del ledger[key]  # ended, and nothing of it runs
        elif row is not None and agent_tmp.fleet_agent_gone(key, row, now):
            found = _left_of(noted, table, roots)
            if found:
                left.append(Left(key, row.project_id, row.label, tuple(found)))
            elif not noted.procs:
                del ledger[key]
    return left


def _newest(heads: Iterable[FleetAgent]) -> dict[str, FleetAgent]:
    """Each key's row: its live one, else its newest."""
    newest: dict[str, FleetAgent] = {}
    for row in heads:
        key = row.launch_spec.tmp_key if row.launch_spec is not None else None
        if key is not None and (key not in newest or _later(row, newest[key])):
            newest[key] = row
    return newest


def _later(row: FleetAgent, other: FleetAgent) -> bool:
    return (row.ended_at is None, row.created_at) >= (other.ended_at is None, other.created_at)


# --- whose a process is -------------------------------------------------------------------------


def _note_live(
    ledger: dict[str, Noted], newest: Mapping[str, FleetAgent], table: Mapping[int, Proc]
) -> set[int]:
    """Note what runs below each live agent; the live agents' own pids."""
    peopled = {proc.pgid for proc in table.values()}
    for noted in ledger.values():  # what ended is forgotten, and so is a group that did
        noted.procs = {pid: at for pid, at in noted.procs.items() if _is(table, pid, at)}
        noted.groups = {
            group: at
            for group, at in noted.groups.items()
            if group in peopled and (group not in table or _is(table, group, at))
        }
    roots: dict[str, int] = {}
    for key, row in newest.items():
        if row.ended_at is not None:
            continue
        owner = agent_tmp.read_owner(key)
        if owner is None or owner.kind != "fleet" or owner.started is None:
            continue
        if _is(table, owner.pid, owner.started):
            roots[key] = owner.pid
    everyone = set(roots.values())
    for key, root in roots.items():
        noted = ledger.setdefault(key, Noted(newest[key].id))
        noted.agent = newest[key].id
        for pid in _below(root, table, stop=everyone - {root}):
            proc = table[pid]
            noted.procs[pid] = proc.started
            if proc.pgid == pid:
                noted.groups[pid] = proc.started
    return everyone


def _note_marked(
    ledger: dict[str, Noted],
    newest: Mapping[str, FleetAgent],
    table: Mapping[int, Proc],
    live: Iterable[Path],
) -> None:
    """Note each orphan in a noted group, or whose ``TMPDIR`` or working folder is a fleet
    agent's own. ``live``: the folders the live agents run in."""
    known = {pid for noted in ledger.values() for pid in noted.procs}
    by_group = {group: noted for noted in ledger.values() for group in noted.groups}
    asked = []
    for proc in table.values():
        if proc.pid in known or not _orphan(proc, table):
            continue
        if proc.pgid in by_group:
            by_group[proc.pgid].procs[proc.pid] = proc.started
        elif not spared(proc):
            asked.append(proc)
    marked = _keys_carried(asked)
    rest = [proc for proc in asked if proc.pid not in marked]
    marked.update(_keys_by_folder(rest, newest, live))
    for pid, key in marked.items():
        row = newest.get(key)
        if key not in ledger:
            if row is None:
                continue  # a launch by hand, or an agent too long gone to know: not said
            ledger[key] = Noted(row.id)
        ledger[key].procs[pid] = table[pid].started


def _keys_by_folder(
    asked: Iterable[Proc], newest: Mapping[str, FleetAgent], live: Iterable[Path]
) -> dict[int, str]:
    """pid → the key of the agent in whose own worktree each of ``asked`` works. An ended
    agent's tree that is, or holds, the folder a ``live`` one runs in says nothing: what works
    there may be the live one's."""
    pids = [proc.pid for proc in asked]
    if not pids or not any(row.worktree for row in newest.values()):
        return {}
    taken = [os.path.realpath(folder) for folder in live]
    trees: dict[str, str] = {}
    for key, row in newest.items():
        tree = os.path.realpath(row.cwd) if row.worktree else ""
        if tree and (row.ended_at is None or not any(_within(each, tree) for each in taken)):
            trees[tree] = key
    found: dict[int, str] = {}
    for pid, folder in process_table.working_dirs(pids).items():
        inside = [tree for tree in trees if _within(folder, tree)]
        if inside:
            found[pid] = trees[max(inside, key=len)]
    return found


def _within(folder: str, tree: str) -> bool:
    """Whether ``folder`` is ``tree``, or somewhere in it."""
    return folder == tree or folder.startswith(tree.rstrip(os.sep) + os.sep)


def spared(proc: Proc) -> bool:
    """Whether ``proc`` is never said to be a leftover, whoever started it (the module's list):
    by its program, never by an argument or a folder that only has such a name."""
    return (
        proc.tty
        or proc.program.startswith(SYSTEM)
        or _serves_anyone(proc)
        or _is_an_app(proc)
        or _is_an_agent(proc)
        or _is_rlx(proc)
    )


def _serves_anyone(proc: Proc) -> bool:
    name = proc.name.lower()
    if name.partition("(")[0] in SHARED:  # a Bazel server is ``bazel(<workspace>)``
        return True
    if name == "ssh" and any(word.endswith("[mux]") for word in proc.argv):
        return True  # a connection kept open for the next ``ssh`` there
    return any(
        name.startswith(program) and any(word.startswith(marks) for word in proc.argv[1:])
        for program, marks in SHARED_BY_ARGUMENT.items()
    )


def _is_an_app(proc: Proc) -> bool:
    place = _PYTHON_APP.sub("/", _XCODE_TOOLS.sub("/", proc.program))
    return (
        proc.name in APPS
        or place.startswith(APP_FOLDERS)
        or ".app/Contents/" in place  # a bundle, wherever it is kept
    )


def _is_an_agent(proc: Proc) -> bool:
    """A coding agent: by its program's name, by its version's own file
    (``…/<agent>/versions/<n>``), or as the script a ``node`` runs."""
    from aisquare.core.agent_adapters import adapters

    agents = {adapter.binary for adapter in adapters()}
    path = proc.program.split("/")
    script = next((word for word in proc.argv[1:] if not word.startswith("-")), "")
    return (
        proc.name in agents
        or (len(path) > 2 and path[-2] == "versions" and path[-3] in agents)
        or (proc.name in ("node", "bun", "deno") and Path(script).stem in agents)
    )


def _is_rlx(proc: Proc) -> bool:
    """rlx's CLI by any name, or a Python that runs it or one of its helpers
    (``python -m aisquare.services.…``)."""
    if proc.name in PROGRAMS:
        return True
    if not proc.name.lower().startswith("python"):
        return False
    words = iter(proc.argv[1:])
    for word in words:
        if word == "-m":
            return next(words, "").partition(".")[0] == "aisquare"
        if word in _TAKES_A_VALUE:
            next(words, "")
        elif word == "-c" or not word.startswith("-"):
            return word.rsplit("/", 1)[-1] in PROGRAMS
    return False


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


def _left_of(noted: Noted, table: Mapping[int, Proc], roots: Collection[int]) -> list[Proc]:
    """The orphans among what ``noted`` holds, each with everything below it, by pid: a tree
    with a live agent, or anything :func:`spared`, in it is left out whole."""
    left: dict[int, Proc] = {}
    for pid in noted.procs:
        tree = {pid, *_below(pid, table)}
        if not _orphan(table[pid], table) or not tree.isdisjoint(roots):
            continue
        if not any(spared(table[each]) for each in tree):
            left.update((each, table[each]) for each in tree)
    return [left[pid] for pid in sorted(left)]


# --- saying it ----------------------------------------------------------------------------------


def age_said(seconds: int) -> str:
    """``2 days 18 hours``, ``3 hours``, ``12 minutes``: how long a process has run."""
    days, rest = divmod(max(seconds, 0), 86_400)
    hours, minutes = rest // 3600, rest % 3600 // 60
    if days:
        return _count(days, "day") + (f" {_count(hours, 'hour')}" if hours else "")
    return _count(hours, "hour") if hours else _count(max(minutes, 1), "minute")


def _count(count: int, what: str, many: str | None = None) -> str:
    return f"{count} {what if count == 1 else many or what + 's'}"


def _listed(words: list[str]) -> str:
    """``bash``, ``bash and awk``, ``bash, awk and tail``."""
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


def _shown(name: str) -> str:
    """A program's name with nothing in it but a name."""
    return re.sub(r"[^\w.+-]", "", name)[:40] or "a program"


def row_said(left: Iterable[Left], names: Mapping[str, str]) -> str:
    """The Doctor's row: how many, each with its number and age, and whose. ``names``: each
    project's name, by id."""
    parts: list[str] = []
    count = named = 0
    for each in left:
        shown = each.procs[: NAMED - named]
        count, named = count + len(each.procs), named + len(shown)
        if shown:
            whose = f"{each.label} in {names.get(each.project, 'a project')}"
            parts.append(f"{whose}: {_listed([_one_said(proc) for proc in shown])}")
    if count > named:
        parts.append(f"and {count - named} more")
    return f"{_count(count, 'process', 'processes')} still running. {'; '.join(parts)}"


def _one_said(proc: Proc) -> str:
    """``bash (process 511, for 2 days 18 hours)``."""
    age = f", for {age_said(proc.elapsed)}" if proc.elapsed is not None else ""
    return f"{_shown(proc.name)} (process {proc.pid}{age})"


def _say(found: Left) -> bool:
    """One plain note on the agent's board, to no one: it wakes nobody. Whether it was said."""
    from aisquare.core import orchestrator
    from aisquare.core.store import store_session
    from aisquare.services import team as team_service

    if not orchestrator.team_enabled():
        return False
    try:
        with store_session() as store:
            team_service._emit(store, found.project, "note", found.said())
    except Exception:  # a board that will not take it: the next tick tries again
        return False
    return True


# --- reading the machine ------------------------------------------------------------------------


def _table() -> dict[int, Proc] | None:
    """This user's processes by pid; ``None`` when they cannot be read."""
    text = _listing()
    if text is None:
        return None
    found = {}
    for proc in parse(text):
        started = proc.started
        if sys.platform.startswith("linux"):  # ps works lstart out: it can move by a second
            info = procs.inspect(proc.pid)
            if info is None:
                continue
            started = info.started
        exact = procs.invocation(proc.pid)  # ps writes the arguments as one line
        argv = exact.argv if exact is not None and exact.argv else proc.argv
        found[proc.pid] = replace(proc, started=started, argv=argv)
    return found


_COLUMNS = "pid=,ppid=,pgid=,tty=,etime=,lstart=,command="


def parse(text: str) -> list[Proc]:
    """``ps -o`` :data:`_COLUMNS`' lines: ``lstart`` is five words, a process with no terminal
    has ``??`` (macOS) or ``?`` (Linux) for one."""
    found = []
    for line in text.splitlines():
        words = line.split(None, 10)
        if len(words) == 11 and all(word.isdigit() for word in words[:3]):
            pid, ppid, pgid = (int(word) for word in words[:3])
            found.append(
                Proc(
                    pid,
                    ppid,
                    pgid,
                    " ".join(words[5:10]),
                    tuple(words[10].split()),
                    tty=words[3].strip("?-") != "",
                    elapsed=process_table.parse_etime(words[4]),
                )
            )
    return found


def _listing() -> str | None:
    """This user's processes, as ``ps`` lists them; ``None`` on Windows or when it fails."""
    if sys.platform == "win32":
        return None
    return _ps(["-U", str(os.getuid()), "-ww", "-o", _COLUMNS])


def _keys_carried(asked: Iterable[Proc]) -> dict[int, str]:
    """pid → the key of this home's agent whose temporary directory its ``TMPDIR`` names, for
    each of ``asked`` whose environment the kernel shows."""
    found: dict[int, str] = {}
    for proc in asked:
        started_with = procs.invocation(proc.pid)
        if started_with is not None:
            own = agent_tmp.own_dir(started_with.env)
            if own is not None:
                found[proc.pid] = own.name
    return found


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
    return completed.stdout if completed.returncode == 0 else None


# --- the ledger ---------------------------------------------------------------------------------


def _load(now: datetime) -> dict[str, Noted]:
    """What earlier ticks noted; empty when there is nothing that can be read. Its groups only
    when the last tick was within :data:`GROUPS_KEPT`."""
    try:
        data: Any = json.loads(ledger_path().read_text(encoding="utf-8"))
        fresh = timedelta(0) <= now - datetime.fromisoformat(data["at"]) < GROUPS_KEPT
        return {
            str(key): Noted(
                agent=str(each["agent"]),
                procs={int(pid): str(at) for pid, at in each["procs"].items()},
                groups={int(g): str(at) for g, at in each["groups"].items()} if fresh else {},
                said_at=datetime.fromisoformat(each["said_at"]) if each["said_at"] else None,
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
            "agent": noted.agent,
            "procs": {str(pid): at for pid, at in sorted(noted.procs.items())},
            "groups": {str(group): at for group, at in sorted(noted.groups.items())},
            "said_at": noted.said_at.isoformat() if noted.said_at is not None else None,
        }
        for key, noted in sorted(ledger.items())
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({"at": now.isoformat(), "agents": agents})
    atomic.write_replacing(path, body, durable=False, keep_mode=False)
