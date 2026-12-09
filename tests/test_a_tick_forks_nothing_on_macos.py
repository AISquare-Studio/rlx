"""What asq runs on every tick starts with ``posix_spawn`` on macOS, never ``fork``.

A forked child runs the parent's fork handlers before its ``exec``. On macOS, once the
process has a malloc stack logger, libmalloc's handler prints ``MallocStackLogging: can't
turn off malloc stack logging because it was not enabled.`` on fd 2 in the child, BEFORE
CPython points the child's fd 2 at its pipe, so ``capture_output`` does not hold it: asq draws
on that fd, and every tmux question put a line over the fleet view's panes.
``core.spawn.spawn_close_fds`` hands CPython ``close_fds=False`` there, which (with a path, and
no ``cwd``, ``preexec_fn``, ``pass_fds`` or new session) is its ``posix_spawn`` path: one
system call, no handler. A tmux command that may start the fleet's server keeps ``fork``
(``core.tmux._close_fds``): the server outlives asq and would keep its inheritable fds.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts, load, memory, process_table, spawn, tmux

#: What keeps CPython 3.11 to 3.13 off ``posix_spawn`` (``Popen._execute_child``), besides
#: ``close_fds`` and an executable without a directory.
_FORK_ONLY = (
    "cwd",
    "preexec_fn",
    "pass_fds",
    "start_new_session",
    "process_group",
    "user",
    "group",
    "extra_groups",
    "umask",
)

_LINE = "MallocStackLogging"


@pytest.fixture
def on_a_mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sys.platform`` reads ``darwin`` and CPython says it may ``posix_spawn``."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", True, raising=False)


# --- the rule -------------------------------------------------------------------------------


@pytest.mark.usefixtures("on_a_mac")
@pytest.mark.parametrize(
    ("argv", "close_fds"),
    [
        (["/opt/homebrew/bin/tmux", "list-panes"], False),
        (["/usr/bin/security", "find-generic-password"], False),
        (["bin/ps"], False),
        (["ps", "-A"], True),  # no directory: CPython would fork it anyway
        ([], True),
    ],
)
def test_on_a_mac_a_path_is_spawned_and_a_bare_name_keeps_the_default(
    argv: list[str], close_fds: bool
) -> None:
    assert spawn.spawn_close_fds(argv) is close_fds


@pytest.mark.parametrize("platform", ["linux", "win32", "freebsd14"])
def test_off_a_mac_every_spawn_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """Linux ``vfork``s, which runs no fork handler; Windows does not fork."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", True, raising=False)
    assert spawn.spawn_close_fds(["/usr/bin/tmux", "list-panes"]) is True


def test_a_python_that_will_not_posix_spawn_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3.13's ``_PYTHON_SUBPROCESS_USE_POSIX_SPAWN=0``: it would fork, so nothing is left open."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", False, raising=False)
    assert spawn.spawn_close_fds(["/usr/bin/tmux", "list-panes"]) is True


_TMUX = "/opt/homebrew/bin/tmux"
_ON = [_TMUX, "-L", "asq", "-f", "/x/tmux.conf"]


@pytest.mark.usefixtures("on_a_mac")
@pytest.mark.parametrize(
    ("argv", "close_fds"),
    [
        ([*_ON, "list-panes", "-a", "-F", "#{pane_id}"], False),
        ([*_ON, "capture-pane", "-p", "-t", "%3", "-e"], False),
        ([*_ON, "display-message", "-p", "-t", "%3", "#{pane_pid}"], False),
        ([*_ON, "has-session", "-t", "=asq-coder"], False),
        ([*_ON, "send-keys", "-t", "%3", "-H", "61", "74", "0d"], False),
        ([_TMUX, "-V"], False),
        # a command that starts the server when none runs, by name, alias or prefix
        ([*_ON, "new-session", "-d", "-s", "x"], True),
        ([*_ON, "new", "-d"], True),
        ([*_ON, "new-s", "-d"], True),
        ([*_ON, "attach-session", "-t", "=x"], True),
        ([*_ON, "attach"], True),
        (
            [_TMUX, "-L", "asq-check", "-f", "/dev/null", "start-server", ";", "source-file", "c"],
            True,
        ),
        ([*_ON, "start-server;", "list-panes"], True),
        ([*_ON, "start"], True),
    ],
)
def test_a_tmux_question_is_spawned_and_a_command_that_may_start_the_server_forks(
    argv: list[str], close_fds: bool
) -> None:
    assert tmux._close_fds(argv) is close_fds


# --- each seam asq runs on a tick -------------------------------------------------------------


def _record(
    monkeypatch: pytest.MonkeyPatch, returncode: int = 0
) -> list[tuple[list[str], dict[str, Any]]]:
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        seen.append((list(argv), kwargs))
        empty: Any = "" if kwargs.get("text") else b""
        return subprocess.CompletedProcess(argv, returncode, empty, empty)

    monkeypatch.setattr(subprocess, "run", run)
    return seen


_SEAMS: dict[str, Callable[[], object]] = {
    "core/tmux.py::_tmux": lambda: tmux._tmux([_TMUX, "-L", "asq", "list-panes", "-a"], None),
    "core/claude_accounts.py::_ask_keychain": lambda: claude_accounts._ask_keychain("svc", "me"),
    "core/claude_accounts.py::_run_security": lambda: claude_accounts._run_security(
        ["delete-generic-password", "-a", "me", "-s", "svc"]
    ),
    "core/process_table.py::ps_text": process_table.ps_text,
    "core/process_table.py::work": lambda: process_table._run(["ps", "-A", "-o", "pid=,ppid="]),
    "core/memory.py::_sysctl": lambda: memory._sysctl("hw.memsize"),
    "core/memory.py::_vm_stat": memory._vm_stat,
    "core/load.py::_notifyutil": lambda: load._notifyutil("com.apple.system.thermalpressurelevel"),
}


@pytest.fixture
def stand_in_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Every tool found at a path of its own, and the Keychain tool a stand-in's path: nothing
    here runs (``subprocess.run`` is recorded), and nothing names the real ``security``."""
    monkeypatch.setattr(claude_accounts, "KEYCHAIN_TOOL", str(tmp_path / "security"))
    monkeypatch.setattr(
        "shutil.which", lambda name, *args, **kwargs: str(tmp_path / "bin" / Path(name).name)
    )


@pytest.mark.usefixtures("on_a_mac", "stand_in_tools")
@pytest.mark.parametrize("seam", sorted(_SEAMS))
def test_each_seam_a_tick_runs_takes_the_spawn_path_on_a_mac(
    monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    seen = _record(monkeypatch)
    _SEAMS[seam]()
    [(argv, kwargs)] = seen
    assert kwargs.get("close_fds") is False, seam
    assert not set(_FORK_ONLY) & set(kwargs), seam
    assert os.path.dirname(kwargs.get("executable") or argv[0]), (seam, argv)


@pytest.mark.usefixtures("stand_in_tools")
@pytest.mark.parametrize("seam", sorted(_SEAMS))
def test_off_a_mac_each_seam_keeps_closing_fds(monkeypatch: pytest.MonkeyPatch, seam: str) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    seen = _record(monkeypatch)
    _SEAMS[seam]()
    [(_argv, kwargs)] = seen
    assert kwargs.get("close_fds", True) is True, seam


@pytest.mark.usefixtures("on_a_mac")
def test_a_server_the_tmux_seam_may_start_is_forked_with_its_fds_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _record(monkeypatch)
    tmux._tmux([*_ON, "new-session", "-d", "-s", "x", "-P"], None)
    [(_argv, kwargs)] = seen
    assert kwargs["close_fds"] is True


# --- on a real Mac -----------------------------------------------------------------------------

mac_only = pytest.mark.skipif(
    sys.platform != "darwin", reason="libmalloc's fork handler is macOS's"
)


def _stand_in_tmux(tmp_path: Path) -> Path:
    tool = tmp_path / "tmux"
    tool.write_text('#!/bin/sh\necho "asked: $*"\necho "its own stderr" >&2\n', encoding="utf-8")
    tool.chmod(0o755)
    return tool


@mac_only
def test_on_a_mac_a_tmux_question_never_forks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Fork refused outright: before the fix the question raised here."""
    tool = _stand_in_tmux(tmp_path)
    spawned: list[str] = []
    # Looked up, not named: mypy checks the suite as Windows too, whose os has no posix_spawn.
    real_spawn: Callable[..., int] = vars(os)["posix_spawn"]

    def no_fork(*args: object, **kwargs: object) -> int:
        raise AssertionError(f"forked for {args!r}")

    def spawn_seen(path: str, *args: Any, **kwargs: Any) -> int:
        spawned.append(path)
        return real_spawn(path, *args, **kwargs)

    monkeypatch.setattr(subprocess, "_fork_exec", no_fork)
    monkeypatch.setattr(os, "posix_spawn", spawn_seen)

    done = tmux._tmux([str(tool), "-L", "asq", "list-panes", "-a"], None)

    assert (done.returncode, done.stdout, done.stderr) == (
        0,
        "asked: -L asq list-panes -a\n",
        "its own stderr\n",
    )
    assert spawned == [str(tool)]


@mac_only
def test_on_a_mac_a_tmux_question_puts_no_malloc_line_on_fd_2(tmp_path: Path) -> None:
    """The report's repro, in a child: a stack logger registered, then a fork (the control)
    and the tmux seam. The control's line is what each tick printed over the panes."""
    tool = _stand_in_tmux(tmp_path)
    child = textwrap.dedent(
        f"""
        import ctypes, subprocess, sys
        libc = ctypes.CDLL(None)
        if not hasattr(libc, "malloc_register_stack_logger"):
            print("no-logger"); sys.exit(0)
        libc.malloc_register_stack_logger()
        from aisquare.core import tmux
        subprocess.run([{str(tool)!r}, "-V"], capture_output=True)  # the control: a fork
        sys.stderr.write("--- the seam ---\\n"); sys.stderr.flush()
        for _ in range(3):
            done = tmux._tmux([{str(tool)!r}, "-L", "asq", "list-panes"], None)
        print(done.stdout.strip())
        """
    )
    ran = subprocess.run(
        [sys.executable, "-c", child], capture_output=True, text=True, timeout=60, check=False
    )
    assert ran.returncode == 0, ran.stderr
    if ran.stdout.strip() == "no-logger":
        pytest.skip("this macOS's libmalloc has no malloc_register_stack_logger")
    control, seam = ran.stderr.split("--- the seam ---\n")
    if _LINE not in control:
        pytest.skip("this macOS prints no MallocStackLogging line after a fork")
    assert ran.stdout.strip() == "asked: -L asq list-panes"
    assert _LINE not in seam, seam
