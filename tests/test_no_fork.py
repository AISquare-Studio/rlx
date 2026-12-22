"""``core.no_fork``: a child of rlx starts without a ``fork`` on macOS while rlx draws, and is
the child a ``fork`` would have made; and nothing in rlx starts one a way that still forks.

The first half runs on a Mac alone. The guard reads the source, so it runs everywhere: CI has
no Mac, and a new spawn that would fork there fails here.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import no_fork

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="posix_spawn as macOS has it")


# --- the guard: what would still fork --------------------------------------------------------

_KEYWORDS = frozenset({"preexec_fn", "process_group", "user", "group", "extra_groups", "umask"})
"""``subprocess``'s arguments that ``no_fork`` hands back to CPython's ``fork``."""
_CALLS = frozenset(
    {"os.fork", "os.forkpty", "pty.fork", "pty.spawn"}
    | {f"os.spawn{kind}" for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
)
"""What forks with no ``fork_exec`` for ``no_fork`` to answer."""
_START_METHODS = frozenset({"get_context", "set_start_method"})
"""``multiprocessing``'s: ``spawn``, macOS's default, goes through ``fork_exec``; ``fork`` and
``forkserver`` do not."""

FORKS: Mapping[str, tuple[str, str]] = {}
"""The spawns that may fork on macOS all the same: ``module::function``, then why, and how
often it runs while rlx draws. None today. One added here puts a line over the view each time
it runs, so its reason says why that is better than another way to start it."""


def _would_fork(module: str, source: str) -> set[str]:
    """``module::function`` for each call in ``source`` that forks on macOS whatever
    ``no_fork`` does."""
    found: set[str] = set()

    def visit(node: ast.AST, scope: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            scope = node.name
        if isinstance(node, ast.ImportFrom) and node.module in ("os", "pty"):
            if any(f"{node.module}.{alias.name}" in _CALLS for alias in node.names):
                found.add(f"{module}::{scope}")
        elif isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            called = name.rpartition(".")[2]
            given = {keyword.arg for keyword in node.keywords}
            starts = name.startswith("subprocess.") or called == "Popen"
            method = [ast.unparse(arg) for arg in (*node.args, *(k.value for k in node.keywords))]
            if (
                name in _CALLS
                or (starts and given & _KEYWORDS)
                or "preexec_fn" in given
                or (called in _START_METHODS and method != ["'spawn'"])
            ):
                found.add(f"{module}::{scope}")
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(ast.parse(source), "<module>")
    return found


def _package() -> Iterator[tuple[str, str]]:
    package = Path(no_fork.__file__).parents[1]
    for path in sorted(package.rglob("*.py")):
        yield path.relative_to(package.parent).as_posix(), path.read_text(encoding="utf-8")


def test_nothing_in_rlx_starts_a_child_a_way_that_forks_while_it_draws() -> None:
    """Of the whole package, not only what the UI is known to reach: which that is changes with
    every page, and a spawn it does not reach yet costs nothing to hold to this."""
    found = {site for module, source in _package() for site in _would_fork(module, source)}
    assert found - set(FORKS) == set(), (
        "forks on macOS while rlx draws, and each fork can print a MallocStackLogging line over "
        "the view: start it without these arguments (core/no_fork.py says which), or list it in "
        "FORKS with its reason and how often it runs"
    )
    assert set(FORKS) - found == set(), "listed in FORKS, and no longer in the source"


@pytest.mark.parametrize(
    "line",
    [
        "subprocess.run(['x'], preexec_fn=os.setsid)",
        "subprocess.Popen(['x'], process_group=0)",
        "subprocess.check_output(['x'], umask=0o77)",
        "Popen(['x'], user='nobody')",
        "os.fork()",
        "pty.fork()",
        "os.spawnv(os.P_WAIT, 'x', ['x'])",
        "from os import fork",
        "multiprocessing.get_context('fork')",
        "multiprocessing.get_context()",
        "multiprocessing.set_start_method(method='forkserver')",
        "multiprocessing.get_context(chosen)",
    ],
)
def test_the_guard_sees_each_way_that_forks(line: str) -> None:
    assert _would_fork("m.py", f"def seam():\n    {line}\n") == {"m.py::seam"}


@pytest.mark.parametrize(
    "line",
    [
        "subprocess.run(['git', 'status'], cwd=root, start_new_session=True)",
        "subprocess.Popen(['x'], close_fds=True, pass_fds=(3,))",
        "multiprocessing.get_context('spawn')",
        "settings.save(group='work', user='me')",
    ],
)
def test_the_guard_lets_the_rest_be(line: str) -> None:
    assert _would_fork("m.py", f"def seam():\n    {line}\n") == set()


# --- what is handed back to CPython -----------------------------------------------------------

_PLAIN: tuple[Any, ...] = (
    *([b"x"], [b"/bin/x"], True, (9,), None, None),  # args, paths, close_fds, keep, cwd, env
    *(-1, -1, -1, -1, -1, -1, 8, 9),  # stdin, stdout and stderr's pipes, then the errors' pipe
    *(True, False, -1, None, None, None, -1, None),  # signals, session, group, ids, umask, preexec
)


def _handed_back(call: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch) -> bool:
    monkeypatch.setattr(no_fork, "_posix_spawn", lambda *args, **kwargs: 1)
    return no_fork._without_fork(lambda *args: 2)(*call) == 2


@pytest.mark.parametrize("vfork", [(), (True,)])  # 3.14's shape, then 3.11 to 3.13's
def test_a_plain_child_is_spawned_on_each_cpython(
    monkeypatch: pytest.MonkeyPatch, vfork: tuple[bool, ...]
) -> None:
    assert not _handed_back((*_PLAIN, *vfork), monkeypatch)


@pytest.mark.parametrize(
    ("at", "value"),
    [
        (16, 0),  # process_group
        (17, 20),  # group
        (18, [20]),  # extra_groups
        (19, 501),  # user
        (20, 0o77),  # umask
        (21, print),  # preexec_fn
        (9, 0),  # its stdout is our stdin, which the child's own replaces: CPython reorders them
    ],
)
def test_what_posix_spawn_cannot_do_is_left_to_cpython(
    monkeypatch: pytest.MonkeyPatch, at: int, value: object
) -> None:
    call = list(_PLAIN)
    call[at] = value
    if at == 9:
        call[6] = 5
    assert _handed_back(tuple(call), monkeypatch)


def test_a_call_of_a_shape_no_cpython_here_makes_is_left_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _handed_back((*_PLAIN, True, "new in 3.20"), monkeypatch)


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_off_a_mac_nothing_changes(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    before = getattr(subprocess, "_fork_exec", None)  # Windows has none
    with no_fork.while_drawing():
        assert getattr(subprocess, "_fork_exec", None) is before


# --- on a Mac: the same child ------------------------------------------------------------------

_ABOUT_ME = (
    "import os\n"
    "def there(n):\n"
    "    try: os.fstat(n)\n"
    "    except OSError: return False\n"
    "    return True\n"
    "print([n for n in range(3, 200) if there(n)], os.getsid(0) == os.getpid(), os.getcwd())"
)
_ME = [sys.executable, "-S", "-c", _ABOUT_ME]


@pytest.fixture
def forked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What CPython's own ``fork_exec`` was called with, through either of its names."""
    import _posixsubprocess

    seen: list[Any] = []
    real: Callable[..., int] = vars(_posixsubprocess)["fork_exec"]

    def fork_exec(*call: Any) -> int:
        seen.append(call[0])
        return real(*call)

    monkeypatch.setattr(_posixsubprocess, "fork_exec", fork_exec)
    monkeypatch.setattr(subprocess, "_fork_exec", fork_exec)
    return seen


def _answer(kwargs: dict[str, Any]) -> tuple[Any, ...]:
    streams = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if "input" not in kwargs:
        streams["stdin"] = subprocess.DEVNULL
    try:
        done = subprocess.run(text=True, timeout=30, check=False, **{**streams, **kwargs})
    except (OSError, ValueError) as exc:
        return type(exc), str(exc), getattr(exc, "filename", None)
    return done.returncode, done.stdout, done.stderr


_CASES: dict[str, Callable[[Path], dict[str, Any]]] = {
    "a bare name": lambda tmp: {"args": ["echo", "a b", "é"]},
    "a cwd": lambda tmp: {"args": ["pwd"], "cwd": tmp},
    "a new session": lambda tmp: {"args": _ME, "start_new_session": True},
    "a relative path, from the cwd": lambda tmp: {"args": ["./tool"], "cwd": tmp},
    "found on its own PATH": lambda tmp: {
        "args": ["tool"],
        "env": {"PATH": f"/nowhere:{tmp}", "A": "é", "B": ""},
    },
    "a shell": lambda tmp: {"args": "echo $0 $X; exit 7", "shell": True, "env": {"X": "1"}},
    "an input": lambda tmp: {"args": ["cat"], "input": "in"},
    "stderr with stdout": lambda tmp: {
        "args": ["sh", "-c", "echo e >&2; echo o"],
        "stderr": subprocess.STDOUT,
    },
    # Python ignores SIGPIPE; a child gets it back, or `yes | head` never ends.
    "its signals back": lambda tmp: {"args": ["sh", "-c", "kill -PIPE $$; echo ignored"]},
    "no such name": lambda tmp: {"args": ["no-such-tool"]},
    "no such path": lambda tmp: {"args": ["/no/such"]},
    "no such cwd": lambda tmp: {"args": ["pwd"], "cwd": "/no/such"},
    "a cwd that is a file": lambda tmp: {"args": ["pwd"], "cwd": tmp / "tool"},
    "not executable": lambda tmp: {"args": [str(tmp / "text")]},
    "a null byte": lambda tmp: {"args": ["echo", "a\0b"]},
}


@mac_only
@pytest.mark.parametrize("case", list(_CASES))
def test_a_child_is_the_one_a_fork_makes(tmp_path: Path, forked: list[Any], case: str) -> None:
    (tmp_path / "text").write_text("x", encoding="utf-8")
    tool = tmp_path / "tool"
    tool.write_text('#!/bin/sh\necho "tool $PWD $A $B"\n', encoding="utf-8")
    tool.chmod(0o755)
    call = _CASES[case](tmp_path)
    by_fork = _answer(call)
    assert forked, "the control never forked"
    forked.clear()
    with no_fork.while_drawing():
        assert _answer(call) == by_fork
    assert forked == []


@mac_only
def test_a_child_keeps_no_descriptor_it_is_not_given(forked: list[Any]) -> None:
    """The tmux server a client starts outlives rlx: one inheritable descriptor of rlx's in it
    stayed open until ``kill-server`` (#899). Handed one with ``pass_fds``, a child has it."""
    read, write = os.pipe()
    try:
        os.set_inheritable(write, True)
        with no_fork.while_drawing():
            server = _answer({"args": _ME, "start_new_session": True, "cwd": "/"})
            given = _answer({"args": _ME, "pass_fds": (write,), "cwd": "/"})
    finally:
        os.close(read)
        os.close(write)
    assert server == (0, "[] True /\n", "")
    assert given == (0, f"[{write}] False /\n", "")
    assert forked == []


@mac_only
def test_a_child_draws_on_the_terminal_it_inherits(tmp_path: Path, forked: list[Any]) -> None:
    """``$EDITOR``, or ``tmux attach``: no stream is named, so all three are ours."""
    ours = "import subprocess, sys; sys.path[:0] = [sys.argv[1]]\nfrom aisquare.core import no_fork"
    run = "subprocess.run(['sh', '-c', 'cat; echo o; echo e >&2'], stderr=stderr)"
    src = str(Path(no_fork.__file__).parents[2])
    for stderr in ("None", "subprocess.STDOUT"):
        script = f"{ours}\nstderr = {stderr}\nwith no_fork.while_drawing(): {run}"
        done = subprocess.run(
            [sys.executable, "-c", script, src],
            input="in\n",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        both = ("in\no\n", "e\n") if stderr == "None" else ("in\no\ne\n", "")
        assert (done.stdout, done.stderr) == both


@mac_only
def test_the_block_ends_and_cpythons_own_is_back(forked: list[Any]) -> None:
    import _posixsubprocess

    before = vars(_posixsubprocess)["fork_exec"], vars(subprocess)["_fork_exec"]
    with pytest.raises(KeyError), no_fork.while_drawing():
        assert vars(subprocess)["_fork_exec"] is not before[1]
        raise KeyError
    assert (vars(_posixsubprocess)["fork_exec"], vars(subprocess)["_fork_exec"]) == before


@mac_only
def test_a_python_told_not_to_posix_spawn_forks_as_before(
    monkeypatch: pytest.MonkeyPatch, forked: list[Any]
) -> None:
    monkeypatch.setattr(subprocess, "_USE_POSIX_SPAWN", False)
    with no_fork.while_drawing():
        assert _answer({"args": ["echo", "x"]}) == (0, "x\n", "")
    assert forked
