"""#88: a host rlx starts is its own responsible process on macOS (``core.responsible``), as a
detached rlxd is (#869); elsewhere, and on a macOS without the two private functions, a host
starts as before and the log says so in one line."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from aisquare.core import responsible
from aisquare.core import tmux as tmux_core
from aisquare.core.tmux import TmuxError, TmuxServer

macos = pytest.mark.skipif(sys.platform != "darwin", reason="responsibility is macOS's alone")


def _without(name: str) -> responsible.Resolve:
    """The ``dlsym`` of a macOS that lacks ``name`` alone: an address for the other function,
    whatever this platform has (Linux has neither), never called, as nothing is started."""
    return lambda wanted: None if wanted == name else 1


@pytest.mark.parametrize("name", [responsible.GET, responsible.DISCLAIM])
def test_a_missing_function_is_named_and_nothing_is_started(name: str) -> None:
    assert responsible.find(_without(name)) == name
    with pytest.raises(LookupError, match=name):
        responsible.spawn_disclaimed(["/bin/true"], {}, _without(name))
    line = responsible.missing_line("the tmux server asq", name)
    assert line == (
        f"responsibility: this macOS has no {name}, so the tmux server asq starts as before, "
        "belonging to the process that started it (macOS may end it with that app)"
    )


@macos
def test_this_macos_has_both_functions_and_reads_a_responsible_pid() -> None:
    assert not isinstance(responsible.find(), str)
    held = responsible.responsible_for(os.getpid())
    assert held is not None and held > 0
    mine = responsible.owner(os.getpid())
    assert mine is not None and mine.word() in ("own", mine.name)


@macos
def test_a_process_started_disclaimed_by_a_test_parent_is_its_own_responsible_process() -> None:
    """As #869's tests do: a non-platform program (this venv's Python), started by this test,
    whose own responsible process is not this one's."""
    parent = responsible.responsible_for(os.getpid())
    pid = responsible.spawn_disclaimed(
        [sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ)
    )
    try:
        deadline = time.monotonic() + 5
        held = responsible.responsible_for(pid)
        while held != pid and time.monotonic() < deadline:
            time.sleep(0.05)
            held = responsible.responsible_for(pid)
        assert held == pid, f"responsible: {held}, this test's: {parent}"
        assert responsible.owner(pid) == responsible.Owner(own=True, name="own")
        assert held != parent
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, 15)


@pytest.fixture
def private_tmux(tmp_path_factory: pytest.TempPathFactory) -> Iterator[TmuxServer]:
    """A real tmux server on a private socket, under the private ``TMUX_TMPDIR`` every test
    has (``tests/conftest.py``'s ``no_real_fleet``), killed whatever the test did."""
    if shutil.which("tmux") is None:
        pytest.skip("tmux is not installed")
    server = TmuxServer(f"resp-{os.getpid()}")
    try:
        yield server
    finally:
        with contextlib.suppress(TmuxError):
            server.kill_server()


@macos
def test_a_tmux_server_rlx_starts_is_its_own_responsible_process(
    private_tmux: TmuxServer, caplog: pytest.LogCaptureFixture
) -> None:
    version = private_tmux.version()
    if version is not None and version < (3, 2):
        pytest.skip("tmux before 3.2 has no -D")
    with caplog.at_level(logging.INFO, logger=tmux_core.__name__):
        window = private_tmux.spawn_window(
            "resp", name="w", cwd=Path("/tmp"), command=["sleep", "30"], width=80, height=24
        )
    assert window.pane_id
    pid = private_tmux.server_pid()
    assert pid is not None
    assert responsible.owner(pid) == responsible.Owner(own=True, name="own")
    assert any("is its own responsible process" in r.getMessage() for r in caplog.records)
    # exit-empty on again (-D turned it off): its last session gone, the server ends.
    private_tmux.kill_session("resp")
    deadline = time.monotonic() + 5
    while not private_tmux.server_absent() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert private_tmux.server_absent(), "a server with no session ends, as every other does"


def test_a_tmux_server_starts_as_before_where_no_function_is(
    private_tmux: TmuxServer, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(responsible, "find", lambda resolve=None: responsible.DISCLAIM)
    with caplog.at_level(logging.WARNING, logger=tmux_core.__name__):
        started = private_tmux.start_disclaimed()
    assert started is False
    if sys.platform == "darwin" and private_tmux.server_absent():
        assert [r.getMessage() for r in caplog.records] == [
            responsible.missing_line(f"the tmux server {private_tmux.socket}", responsible.DISCLAIM)
        ]
    window = private_tmux.spawn_window(
        "resp", name="w", cwd=Path("/tmp"), command=["sleep", "30"], width=80, height=24
    )
    assert window.pane_id, "the window opens all the same, on a server started as before"


def test_a_fake_runner_never_starts_a_server_disclaimed() -> None:
    calls: list[list[str]] = []

    def runner(argv: object, stdin: object) -> tmux_core.Completed:
        calls.append(list(argv))  # type: ignore[call-overload]
        return tmux_core.Completed(returncode=1, stdout="", stderr="no server running")

    assert TmuxServer("fake", runner=runner).start_disclaimed() is False
    assert calls == []
