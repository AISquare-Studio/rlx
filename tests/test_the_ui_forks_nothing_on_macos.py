"""No child the fleet UI starts puts a ``MallocStackLogging`` line on the terminal rlx draws on.

``tests/test_a_tick_forks_nothing_on_macos.py`` holds the seams of one tick to ``posix_spawn``,
one by one; here is the whole of ``run_ui``: whatever runs under it, by whatever arguments, is
started without a ``fork`` (``core.no_fork``, whose own tests are ``tests/test_no_fork.py``).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

_LINE = "MallocStackLogging"
_SEAMS = "--- the UI's own spawns ---\n"

_CHILD = textwrap.dedent(
    """
    import ctypes, subprocess, sys
    from pathlib import Path

    def main():
        libc = ctypes.CDLL(None)
        if not hasattr(libc, "malloc_register_stack_logger"):
            print("no-logger")
            return
        libc.malloc_register_stack_logger()
        subprocess.run(["true"], capture_output=True)  # the control: a plain fork
        sys.stderr.write(SEAMS)
        sys.stderr.flush()

        from aisquare.cli.ui import app as ui_app, instance_gate
        from aisquare.core import clipboard, code_index, file_events, ignore, instance_scan
        from aisquare.core import procs, selfcli, tmux_control, workspace
        from aisquare.services import adopt, fleet, git_clone, github_prs, leftovers, star
        from aisquare.services import transcript_facts as facts

        root, tmux = Path(sys.argv[1]), sys.argv[2]
        said = {}

        def control_client():
            client = tmux_control._spawn_client([tmux, "-C", "attach-session"])
            return client.communicate(timeout=20)[0]

        def clone():
            return git_clone._start(["git", "--version"], {"PATH": "/usr/bin:/bin"}, root, "stdout")

        def pool():
            facts.PARALLEL_BYTES = 0
            jobs = [facts._FactJob(str(root / name), 0, "claude-code", 1) for name in "ab"]
            return facts._run_fact_jobs(jobs)

        class App:
            unsaved = []

            def run(self):
                me = subprocess.os.getpid()
                said.update(
                    common_root=workspace.git_common_root(root),
                    head=ignore.head_sha(root),
                    files=code_index._git_files(root),
                    fleet_git=fleet._git(root, "status", "--porcelain"),
                    remote=github_prs.repo_of(root),
                    gh=github_prs._run_gh(["--version"]).stdout,
                    star=star._run_star_gh(["--version"]).stdout,
                    scan=instance_scan._ps(),
                    ancestors=clipboard._ask(["ps", "-A", "-o", "pid=,ppid=,comm="]),
                    listing=adopt._process_args(),
                    fseventsd=file_events._run(["/bin/ps", "-A", "-o", "pid=,ppid=,uid=,comm="]),
                    parent=procs._inspect_ps(me),
                    leftovers=leftovers._ps(["-p", str(me), "-o", "pid="]),
                    control=control_client(),
                    clone=clone().communicate(timeout=20)[0],
                    self=selfcli.run(["--version"], cwd=root).stdout,
                    pool=pool(),
                )

        ui_app.FleetApp = lambda **options: App()
        instance_gate.admit = lambda: None
        ui_app.run_ui()
        print("empty:", sorted(name for name, answer in said.items() if not answer))
        print("asked:", len(said))

    if __name__ == "__main__":  # the pool's workers import this file
        main()
    """
)


@pytest.mark.skipif(sys.platform != "darwin", reason="libmalloc's fork handler is macOS's")
def test_no_spawn_of_the_ui_puts_a_malloc_line_on_fd_2(tmp_path: Path) -> None:
    """A stack logger registered, a plain fork (the control: its line is the one the owner saw),
    then the UI's own spawns under ``run_ui``: a bare name, a ``cwd``, a new session, a pool."""
    root = tmp_path / "project"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    (root / "a").write_text("{}\n", encoding="utf-8")
    (root / "b").write_text("{}\n", encoding="utf-8")
    for args in (
        ["init", "-q"],
        ["remote", "add", "origin", "https://github.com/example/project.git"],
        ["add", "a"],
        ["commit", "-q", "-m", "one"],
    ):
        subprocess.run([*git, *args], check=True, capture_output=True, timeout=30)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("tmux", "gh"):
        (tools / name).write_text('#!/bin/sh\necho "answered: $*"\n', encoding="utf-8")
        (tools / name).chmod(0o755)
    script = tmp_path / "ui_child.py"
    script.write_text(f"SEAMS = {_SEAMS!r}\n{_CHILD}", encoding="utf-8")

    ran = subprocess.run(
        [sys.executable, str(script), str(root), str(tools / "tmux")],
        env={**os.environ, "PATH": f"{tools}:/usr/bin:/bin:/usr/sbin:/sbin"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert ran.returncode == 0, ran.stderr
    if ran.stdout.strip() == "no-logger":
        pytest.skip("this macOS's libmalloc has no malloc_register_stack_logger")
    control, seams = ran.stderr.split(_SEAMS)
    if _LINE not in control:
        pytest.skip("this macOS prints no MallocStackLogging line after a fork")
    assert "empty: []\nasked: 17\n" in ran.stdout, (ran.stdout, seams)  # each one ran
    assert seams.count(_LINE) == 0, seams


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from aisquare.core import no_fork

    seen: list[str] = []

    @contextlib.contextmanager
    def while_drawing() -> Iterator[None]:
        seen.append("no fork from here")
        try:
            yield
        finally:
            seen.append("as before")

    monkeypatch.setattr(no_fork, "while_drawing", while_drawing)
    return seen


def test_run_ui_forks_nothing_from_its_gate_to_its_last_wait(
    monkeypatch: pytest.MonkeyPatch, order: list[str]
) -> None:
    from aisquare.cli.ui import app as ui_app
    from aisquare.cli.ui import instance_gate

    class App:
        def __init__(self, **options: object) -> None:
            self.unsaved: list[str] = []

        def run(self) -> None:
            order.append("the app")

    monkeypatch.setattr(ui_app, "FleetApp", App)
    monkeypatch.setattr(instance_gate, "admit", lambda: order.append("the gate"))
    ui_app.run_ui()
    assert order == ["no fork from here", "the gate", "the app", "as before"]


def test_the_board_forks_nothing_while_it_draws(
    monkeypatch: pytest.MonkeyPatch, order: list[str]
) -> None:
    from aisquare.cli import watch

    class App:
        def run(self) -> None:
            order.append("the board")

    monkeypatch.setattr(watch, "_build_app_class", lambda interval, project: App)
    watch._run_tui(2.0)
    assert order == ["no fork from here", "the board", "as before"]
