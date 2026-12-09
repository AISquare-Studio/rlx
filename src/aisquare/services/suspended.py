"""A suspended agent: told, and resumed (CZ1).

In a terminal, ctrl+z suspends the program in front, and the shell's ``fg`` brings it back. An
agent's pane in rlx has no shell: the agent is the pane's first process (``aisquare launch``
execs it), so nothing there can type ``fg``. asq's own pane never sends an agent the key
(``TerminalPane``, ``AgentAdapter.undo_key``), but an agent still ends up suspended another
way: ctrl+z from a terminal attached to its tmux outside rlx, or a program the agent runs that
stops (``SIGSTOP``, or ``SIGTTIN`` for one that read the terminal from the background).

Two shapes, each measured in a scratch tmux:

- **Stopped**: a process of the pane's tree in ``ps``'s state ``T``. Told from the one ``ps``
  read ``core.process_table`` does (its ``state`` column), never a second reader:
  :func:`stopped_rows` for a listing, kept for :data:`READ_EVERY` seconds, so the listing of
  every agent costs one ``ps`` at most that often, and none with no pane to ask about.
- **Waiting to be continued**: Claude Code given ctrl+z (2.1.340) leaves raw mode, prints
  that it is suspended, and signals itself ``SIGTSTP``. As the pane's first process its group
  has no parent in its session, so the kernel discards that signal: ``ps`` shows it sleeping
  (``Ss+``), and it reads no prompt until a ``SIGCONT``. Only its screen tells it
  (``AgentScreen.suspended_on_screen``), which asq's pane reads off the frames it already has.

**Resume** (:func:`resume`) sends ``SIGCONT`` to the stopped processes of ONE pane's tree, read
afresh at the press, and, where its screen says the agent waits and none of them is stopped,
to the agent itself, the tree's root. Never to any other process: the tree is the pane's pid
and what runs below it in the same read. Claude Code 2.1.340 continued so takes its terminal
back and redraws its prompt, which then takes typing again, as after ``fg``: no resize nudge.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping

from aisquare.core import process_table
from aisquare.core.process_table import Table

READ_EVERY = 10.0
"""Seconds a listing's ``ps`` read is kept (:func:`stopped_rows`). A suspended agent stays so
until someone resumes it, so a sidebar mark ten seconds late costs nothing, and asq's tick, the
service and the watcher each list every few seconds."""

Signaller = Callable[[int, int], None]
"""How a signal is sent: ``os.kill``, or a test's recorder."""

_KEPT: list[tuple[float, Table | None]] = []
_LOCK = threading.Lock()


def stopped_in(table: Table, root: int) -> frozenset[int]:
    """The processes of ``root``'s tree, ``root`` among them, that ``table`` shows stopped
    (``ps`` state ``T``). Walked with a seen set, as ``Table.tree`` is: a pid recycled between
    two lines of one read must not loop the walk."""
    stopped: set[int] = set()
    seen: set[int] = set()
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        proc = table.procs.get(pid)
        if proc is None:
            continue
        if proc.stopped:
            stopped.add(pid)
        stack.extend(table.children.get(pid, ()))
    return frozenset(stopped)


def _kept_table(reader: process_table.Reader | None) -> Table | None:
    """The process table, read at most once per :data:`READ_EVERY` seconds in this process."""
    now = time.monotonic()
    with _LOCK:
        if _KEPT and now - _KEPT[0][0] < READ_EVERY:
            return _KEPT[0][1]
    table = process_table.read(reader)
    with _LOCK:
        _KEPT[:] = [(time.monotonic(), table)]
    return table


def forget() -> None:
    """Drop the kept read: the next listing reads ``ps`` again (after a Resume, and in tests)."""
    with _LOCK:
        _KEPT.clear()


def stopped_rows(
    roots: Mapping[str, int], reader: process_table.Reader | None = None
) -> frozenset[str]:
    """The keys of ``roots`` (a row id → its pane's pid) whose pane's tree holds a stopped
    process, from one kept ``ps`` read; none, and no ``ps`` run at all, when ``roots`` is
    empty or there is no ``ps`` (Windows has no fleet)."""
    if not roots:
        return frozenset()
    table = _kept_table(reader)
    if table is None:
        return frozenset()
    return frozenset(key for key, root in roots.items() if stopped_in(table, root))


def resume(
    root: int,
    *,
    waiting: bool = False,
    reader: process_table.Reader | None = None,
    signaller: Signaller | None = None,
) -> tuple[int, ...]:
    """``SIGCONT`` to each stopped process of the tree under ``root`` (a pane's pid), read
    now, never from the kept read; with none stopped and ``waiting`` (the agent's screen says
    it waits to be continued: ``AgentScreen.suspended_on_screen``), to ``root`` alone. The pids
    it was sent to, deepest first; ``()`` when ``root`` is not running or there is no ``ps``.

    A process that exited, or is not this user's, between the read and the signal is skipped.
    """
    if sys.platform == "win32":
        return ()
    table = process_table.read(reader)
    if table is None or root not in table.procs:
        return ()
    stopped = stopped_in(table, root)
    targets = _deepest_first(table, root, stopped) if stopped else ([root] if waiting else [])
    send = signaller if signaller is not None else os.kill
    sent: list[int] = []
    for pid in targets:
        try:
            send(pid, signal.SIGCONT)
        except (ProcessLookupError, PermissionError):
            continue
        sent.append(pid)
    forget()
    return tuple(sent)


def _deepest_first(table: Table, root: int, wanted: frozenset[int]) -> list[int]:
    """``wanted``, children before their parents: a parent continued finds what it waits on
    already running."""
    order: list[int] = []
    seen: set[int] = set()
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        order.append(pid)
        stack.extend(table.children.get(pid, ()))
    return [pid for pid in reversed(order) if pid in wanted]
