"""The rlx service under rlxd (#19, SP1; ``services.service_rlxd``): rlxd runs the service's
parts as its child, ``rlx service run --under-rlxd``, and the tray that child asks for.

Each check runs in this process, on the suite's isolated home: the child's ``run_service`` in
a thread, its pipe to rlxd two OS pipes, and rlxd a fake (:class:`FakeRlxd`) that records what
rlx asks of it. rlxd's own half, the supervisor, is ``rlxd/crates/rlxd/tests/service.rs``.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import select
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import daemons, instances, locking
from aisquare.core.version import __version__
from aisquare.services import service_host, service_rlxd, service_tray, tray, upgrade_daemons
from aisquare.services.service_host import PartHealth, ServiceError
from aisquare.services.service_rlxd import Pipe, RegisteredRemote
from aisquare.services.upgrade_daemons import RlxdError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason=service_host.NOT_HERE)

RLXD_PID = 4242


def _until(done: Callable[[], bool], what: str, *, within: float = 10.0) -> None:
    deadline = time.monotonic() + within
    while not done():
        if time.monotonic() >= deadline:
            raise AssertionError(f"not within {within:.0f} s: {what}")
        time.sleep(0.02)


class Probe:
    """A part that says it runs, and whether it was stopped."""

    name, every, first = "probe", 5.0, 0.0

    def __init__(self) -> None:
        self.stopped = False

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        return PartHealth("ok", "runs")

    def stop_part(self) -> None:
        self.stopped = True


class Wire:
    """The child's pipe to rlxd as two OS pipes: what the child says, read here (:meth:`line`),
    and what rlxd says, written here (:meth:`tell`, :meth:`close`)."""

    def __init__(self) -> None:
        said_r, said_w = os.pipe()
        heard_r, heard_w = os.pipe()
        self._said = said_r
        self._heard = heard_w
        self.pipe = Pipe(
            out=os.fdopen(said_w, "wb", buffering=0), into=os.fdopen(heard_r, "rb", buffering=0)
        )
        self._buffer = b""

    def line(self, within: float = 10.0) -> dict[str, Any]:
        """The child's next line."""
        deadline = time.monotonic() + within
        while b"\n" not in self._buffer:
            left = deadline - time.monotonic()
            assert left > 0, f"no line from the child: {self._buffer!r}"
            ready, _, _ = select.select([self._said], [], [], left)
            if ready:
                chunk = os.read(self._said, 4096)
                assert chunk, "the child's stdout ended"
                self._buffer += chunk
        raw, self._buffer = self._buffer.split(b"\n", 1)
        value = json.loads(raw)
        assert isinstance(value, dict)
        return value

    def nothing_more(self, within: float = 0.3) -> bool:
        """Whether the child said nothing more within ``within`` seconds."""
        if b"\n" in self._buffer:
            return False
        ready, _, _ = select.select([self._said], [], [], within)
        return not ready

    def tell(self, line: dict[str, Any]) -> None:
        os.write(self._heard, json.dumps(line).encode() + b"\n")

    def close(self) -> None:
        """rlxd's end of the child's stdin closed: rlxd stops, or died."""
        with contextlib.suppress(OSError):
            os.close(self._heard)


@pytest.fixture
def wire() -> Iterator[Wire]:
    made = Wire()
    yield made
    made.close()


@pytest.fixture
def child() -> Iterator[Callable[..., threading.Thread]]:
    """The child's ``run_service`` under rlxd, in a thread; asked to quit at teardown."""
    threads: list[threading.Thread] = []

    def run(wire: Wire, parts: list[Any] | None = None) -> threading.Thread:
        failed: list[BaseException] = []

        def body() -> None:
            try:
                service_host.run_service(
                    parts=[Probe()] if parts is None else parts,
                    signals=False,
                    under_rlxd=wire.pipe,
                    rlxd_pid=RLXD_PID,
                )
            except BaseException as exc:
                failed.append(exc)

        thread = threading.Thread(target=body, daemon=True)
        thread.failed = failed  # type: ignore[attr-defined]
        thread.start()
        threads.append(thread)
        return thread

    yield run
    service = service_host.running_service()
    if service is not None:
        instances.request_quit(service, by=instances.describe_this_process())
    for thread in threads:
        thread.join(20)


class FakeRlxd:
    """rlxd's command line as rlx drives it: what it was asked, in order, in ``calls``.
    ``serve --detach --service`` brings it up running the service (``on_serve``: what the real
    one's child does then, such as register); ``stop`` ends it, with every terminal in it.

    ``ptys`` are its live terminals, by id, and ``holds`` what else keeps it from being idle, in
    its words. ``lost`` are those that ended with it and nobody ended by name: what a test looks
    at to see an agent survive (#101)."""

    command = ("/fake/rlxd",)

    def __init__(
        self,
        *,
        up: bool = False,
        runs: bool = False,
        calls: list[str] | None = None,
        on_serve: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.up, self.runs = up, runs
        self.calls = [] if calls is None else calls
        self.on_serve, self.on_stop = on_serve, on_stop
        self.ptys: dict[str, str] = {}
        self.holds: str | None = None
        self.killed: list[str] = []
        self.lost: list[str] = []
        self.before_stop: Callable[[], None] | None = None
        """Run once, as the next ``stop_if_idle`` comes: what another rlx does just then."""

    def _down(self) -> None:
        self.lost += list(self.ptys)
        self.up = self.runs = False
        self.ptys.clear()
        if self.on_stop is not None:
            self.on_stop()

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.calls.append(method)
        if not self.up:
            raise RlxdError("not_running", "rlxd is not running for this home")
        if method == "pty.list":
            live = [{"pty_id": i, "label": n, "exited": False} for i, n in self.ptys.items()]
            return {"ptys": [*live, {"pty_id": "0", "label": "over", "exited": True}]}
        if method == "pty.kill":
            assert params is not None
            self.killed.append(params["pty_id"])
            del self.ptys[params["pty_id"]]
        elif method == "service.stop":
            self.runs = False
            if self.on_stop is not None:
                self.on_stop()
        elif method == "service.restart":
            if self.on_stop is not None:
                self.on_stop()
            self.runs = True
            if self.on_serve is not None:
                self.on_serve()
        else:
            assert method == "stop_if_idle", method
            if self.before_stop is not None:
                just_then, self.before_stop = self.before_stop, None
                just_then()
            if self.ptys:
                n = len(self.ptys)
                raise RlxdError("not_idle", f"rlxd holds {n} live PTY{'' if n == 1 else 's'}")
            if self.holds is not None and not (params or {}).get("ptys_only"):
                raise RlxdError("not_idle", self.holds)
            assert not self.runs or (params or {}).get("ptys_only"), "the service was left wanted"
            self._down()
        return {}

    def daemon_status(self) -> dict[str, Any] | None:
        if not self.up:
            return None
        service: dict[str, Any] = {"wanted": self.runs, "restarts": 0}
        if self.runs:
            service["pid"] = 1000
        return {"pid": 999, "version": __version__, "service": service}

    def command_data(self, *args: str) -> dict[str, Any]:
        self.calls.append(" ".join(args))
        self.up = self.runs = True
        if self.on_serve is not None:
            self.on_serve()
        return {"pid": 999}

    def stop(self) -> None:
        self.calls.append("stop")
        self._down()


@pytest.fixture
def rlxd(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeRlxd]:
    """rlxd installed beside rlx, as a fake; the service's record its child writes, kept here."""
    held: list[instances.Registration] = []

    def child_registers() -> None:
        with instances.gate():
            held.append(instances.register(instances.describe_this_process(kind="service")))

    def child_ends() -> None:
        while held:
            held.pop().deregister()

    fake = FakeRlxd(on_serve=child_registers, on_stop=child_ends)
    monkeypatch.setattr(service_rlxd, "find", lambda timeout=0.0: fake)
    yield fake
    child_ends()


# --- the child knows rlxd, and refuses anything else ----------------------------------------------


def test_the_child_knows_rlxd_by_the_pid_it_names_which_must_be_its_parent() -> None:
    env = {service_rlxd.PARENT_ENV: "4242"}
    assert service_rlxd.supervisor(env, parent=lambda: 4242) == 4242
    for named, pid in [({}, 4242), (env, 1), ({service_rlxd.PARENT_ENV: "x"}, 4242)]:
        with pytest.raises(service_rlxd.NotUnderRlxd):
            service_rlxd.supervisor(named, parent=_returning(pid))
    with pytest.raises(service_rlxd.NotUnderRlxd):
        service_rlxd.supervisor({service_rlxd.PARENT_ENV: "1"}, parent=lambda: 1)


def _returning(pid: int) -> Callable[[], int]:
    return lambda: pid


def test_run_under_rlxd_by_anything_but_rlxd_refuses_and_exits_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(service_rlxd.PARENT_ENV, raising=False)
    result = CliRunner().invoke(app, ["service", "run", "--under-rlxd"])
    assert result.exit_code == 2, result.output
    assert "only rlxd starts it" in result.output, result.output
    monkeypatch.setenv(service_rlxd.PARENT_ENV, str(os.getpid()))  # this, not its parent
    named = CliRunner().invoke(app, ["--json", "service", "run", "--under-rlxd"])
    assert named.exit_code == 2, named.output
    assert json.loads(named.stdout)["error"] == "not_under_rlxd"


def test_a_child_refused_its_start_tells_rlxd_why_and_exits_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[str] = []
    monkeypatch.setattr(service_rlxd, "supervisor", lambda: RLXD_PID)
    monkeypatch.setattr(
        Pipe, "of_stdio", classmethod(lambda cls: SimpleNamespace(ended=told.append))
    )
    monkeypatch.setattr(service_host, "log_to_file", lambda: None)

    def refused(**_: Any) -> None:
        raise ServiceError("not started: rlx 0.9.2 runs another release on this home")

    monkeypatch.setattr(service_host, "run_service", refused)
    result = CliRunner().invoke(app, ["service", "run", "--under-rlxd"])
    assert result.exit_code == 0, result.output
    assert told == ["not started: rlx 0.9.2 runs another release on this home"]


def test_on_native_windows_the_child_says_why_and_rlx_finds_no_rlxd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    told: list[str] = []
    monkeypatch.setattr(service_rlxd, "supervisor", lambda: RLXD_PID)
    monkeypatch.setattr(
        Pipe, "of_stdio", classmethod(lambda cls: SimpleNamespace(ended=told.append))
    )
    monkeypatch.setattr(service_host, "log_to_file", lambda: None)
    monkeypatch.setattr(sys, "platform", "win32")
    result = CliRunner().invoke(app, ["service", "run", "--under-rlxd"])
    found = service_rlxd.find()
    monkeypatch.undo()
    assert result.exit_code == 0, result.output
    assert told == [service_host.NOT_HERE]
    assert found is None, "no rlx service on native Windows: start says NOT_HERE, as before"


# --- the child: no service.lock, its record kept, rlxd's pipe its lifeline -----------------------


def test_the_child_says_hello_registers_writes_its_status_and_holds_no_service_lock(
    wire: Wire, child: Callable[..., threading.Thread]
) -> None:
    held = locking.open_lock_file(service_host.service_dir() / service_host.LOCK_NAME, mode=0o600)
    locking.lock_exclusive(held)  # rlxd's lock is the one per home: the child takes none
    try:
        child(wire)
        hello = wire.line()
        assert hello == {"hello": {"pid": os.getpid(), "rlx_version": __version__}}
        service = service_host.running_service()
        assert service is not None and service.kind == "service", "the TUI's ServiceClient reads it"
        _until(lambda: (service_host.read_status() or {}).get("parts", {}).get("probe"), "status")
        assert service_host.read_status()["instance"] == service.id  # type: ignore[index]
    finally:
        os.close(held)


def test_the_child_ends_as_its_stdin_ends_and_says_nothing_of_it(
    wire: Wire, child: Callable[..., threading.Thread]
) -> None:
    part = Probe()
    thread = child(wire, [part])
    wire.line()  # its hello
    wire.close()  # rlxd stops, or was killed
    thread.join(10)
    assert not thread.is_alive(), "the child outlived rlxd's pipe"
    assert part.stopped and service_host.running_service() is None
    assert wire.nothing_more(), "no 'ended': rlxd stops, it was not asked to quit"


def test_a_quit_request_ends_the_child_and_it_tells_rlxd_not_to_start_it_again(
    wire: Wire, child: Callable[..., threading.Thread]
) -> None:
    thread = child(wire)
    wire.line()
    service = service_host.running_service()
    assert service is not None
    instances.request_quit(service, by=instances.describe_this_process())
    thread.join(10)
    assert not thread.is_alive()
    ended = wire.line()
    assert set(ended) == {"ended"} and ended["ended"].endswith("asked it to quit"), ended


def test_the_child_refuses_beside_another_live_service(wire: Wire) -> None:
    other = replace(instances.describe_this_process(kind="service"), pid=os.getppid())
    with instances.gate():
        registration = instances.register(other)
    try:
        with pytest.raises(ServiceError, match=r"already runs on this home \(pid "):
            service_host.run_service(parts=[], signals=False, under_rlxd=wire.pipe, rlxd_pid=1)
    finally:
        registration.deregister()


# --- one tray: the child decides, rlxd starts it ------------------------------------------------


def test_the_childs_parts_are_the_services_with_the_tray_started_by_rlxd(wire: Wire) -> None:
    parts = service_rlxd.parts(wire.pipe, RLXD_PID)
    assert [part.name for part in parts] == [
        "remote",
        "usage",
        "nudges",
        "sweep",
        "ship",
        "autostart",
        "tray",
    ]
    assert isinstance(parts[0], RegisteredRemote)
    tray_part = parts[-1]
    assert isinstance(tray_part, service_tray.TrayPart)
    assert tray_part._spawn == wire.pipe.tray, "rlxd starts the tray, never the child"
    assert [p.name for p in service_host.default_parts()][-1] == "tray", "0.10.2's, unchanged"


def test_under_rlxd_the_child_starts_no_tray_itself_and_asks_rlxd_once(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_tray_here(*_: Any, **__: Any) -> Any:
        raise AssertionError("the child started a tray process itself")

    monkeypatch.setattr(service_tray, "_detached", no_tray_here)
    monkeypatch.setattr(service_host, "_detached", no_tray_here)
    wire.pipe.listen()
    part = service_rlxd.parts(wire.pipe, RLXD_PID)[-1]
    part._why_not = lambda session: None
    part._session = lambda: {"PATH": "/usr/bin"}
    part._settings = lambda: (True, "backslash", "default", "")
    part._list_agents = lambda: []
    part._linux = False
    asked: list[dict[str, Any]] = []

    def rlxd_answers() -> None:
        asked.append(wire.line())
        wire.tell({"tray_started": {"pid": 5150}})

    answering = threading.Thread(target=rlxd_answers, daemon=True)
    answering.start()
    health = part.tick_part()
    answering.join(5)

    assert health.state == "ok" and "pid 5150" in health.detail, health
    assert len(asked) == 1 and set(asked[0]) == {"tray"}, asked
    argv = asked[0]["tray"]["argv"]
    assert argv[argv.index("-m") + 1] == service_tray.TRAY_MODULE, argv
    assert argv[argv.index("--service-pid") + 1] == str(RLXD_PID), "it ends with rlxd"
    assert "--lifeline" in argv
    assert asked[0]["tray"]["env"] == {"PATH": "/usr/bin"}
    assert part.tick_part().state == "ok"
    assert wire.nothing_more(), "a tray that runs is asked for once"

    wire.tell({"tray_ended": {"code": None, "said": "signal: 9 (SIGKILL)"}})
    _until(lambda: part._child is not None and part._child.poll() is not None, "its end heard")
    assert part._child is not None and part._child.poll() == -9


def test_a_tray_rlxd_could_not_start_is_an_oserror_and_a_stop_asks_rlxd(wire: Wire) -> None:
    wire.pipe.listen()

    def answer(said: dict[str, Any]) -> threading.Thread:
        def rlxd() -> None:
            wire.line()
            wire.tell(said)

        thread = threading.Thread(target=rlxd, daemon=True)
        thread.start()
        return thread

    answering = answer({"tray_failed": {"message": "no such file"}})
    with pytest.raises(OSError, match="no such file"):
        wire.pipe.tray(["/nowhere/python"], {})
    answering.join(5)

    answering = answer({"tray_started": {"pid": 77}})
    running = wire.pipe.tray(["/usr/bin/python3"], {})
    answering.join(5)
    running.terminate()
    assert wire.line() == {"tray": None}
    with pytest.raises(Exception, match="timed out"):
        running.wait(0.1)
    wire.tell({"tray_ended": {"code": 0, "said": "exit status: 0"}})
    assert running.wait(5) == 0


def test_the_tray_ends_as_its_lifeline_does() -> None:
    ended = threading.Event()
    watching = tray.follow_lifeline(io.BytesIO(b"rlxd's pipe, then its end"), end=ended.set)
    watching.join(5)
    assert ended.is_set()


def test_a_tray_end_is_read_as_popen_says_one() -> None:
    assert service_rlxd.returncode_of(4, "exit status: 4") == 4
    assert service_rlxd.returncode_of(None, "signal: 15 (SIGTERM)") == -15
    assert service_rlxd.returncode_of(None, "its end was not seen") == -1


# --- the registry: service and remote, which rlxd stops and starts --------------------------------


def test_remote_is_registered_while_it_serves_and_gone_when_it_does_not() -> None:
    part = RegisteredRemote()
    part.controller = SimpleNamespace(remote_serving=True)  # type: ignore[assignment]
    part.keep_record()
    live = daemons.list_live(kind="remote")
    assert [(d.pid, d.restartable) for d in live] == [(os.getpid(), False)]
    part.controller = SimpleNamespace(remote_serving=False)  # type: ignore[assignment]
    part.keep_record()
    assert daemons.list_live(kind="remote") == []
    part.controller = SimpleNamespace(remote_serving=True)  # type: ignore[assignment]
    part.keep_record()
    part.controller = None
    part.stop_part()
    assert daemons.list_live(kind="remote") == [], "gone with the service"


def test_a_reader_keeps_the_service_kind_and_one_it_does_not_know() -> None:
    assert "service" in daemons.KINDS
    for kind in ("service", "a_later_kind"):
        record = {**daemons.describe_this_process("watch", argv=["x"], restartable=False)
                  .to_record(), "kind": kind}  # fmt: skip
        read = daemons.Daemon.from_record(record["id"], record)
        assert read is not None and read.kind == kind


def test_rlxds_children_stop_and_start_with_it_and_are_never_left_running() -> None:
    def record(kind: str, pid: int) -> daemons.Daemon:
        made = daemons.describe_this_process("watch", argv=["x"], restartable=False)
        return replace(made, kind=kind, pid=pid)

    service, remote = record("service", 10), record("remote", 10)
    stray_remote, watch = record("remote", 11), record("watch", 12)
    live = [service, remote, stray_remote, watch]
    assert [upgrade_daemons.rlxds_child(d, live) for d in live] == [True, True, False, False]
    assert upgrade_daemons.rlxds_child(record("brain", 13), live)


def test_an_rlxd_the_service_brought_back_counts_as_started_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = replace(
        daemons.describe_this_process("watch", argv=["/r/rlxd", "serve", "--detach"],
                                      restartable=True), kind="rlxd", pid=500)  # fmt: skip
    up: Any = FakeRlxd(up=True, runs=True)
    down: Any = FakeRlxd()

    def no_spawn(daemon: Any) -> None:
        raise AssertionError("a second rlxd started")

    monkeypatch.setattr(upgrade_daemons, "spawn_daemon", no_spawn)
    assert upgrade_daemons.rlxd_up_already(stopped, up, __version__)
    assert upgrade_daemons.start_again(stopped, up) is None
    assert not upgrade_daemons.rlxd_up_already(stopped, up, "0.0.1")
    still = replace(stopped, pid=999)
    assert not upgrade_daemons.rlxd_up_already(still, up, None), "the one it stopped answers"
    assert not upgrade_daemons.rlxd_up_already(stopped, down, None)


# --- rlx service start, stop, restart and status drive rlxd ---------------------------------------


def test_start_asks_rlxd_to_run_the_service_and_waits_for_its_child(rlxd: FakeRlxd) -> None:
    result = CliRunner().invoke(app, ["--json", "service", "start"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["started"] is True and data["pid"] == os.getpid()
    assert rlxd.calls == ["serve --detach --service"]
    again = CliRunner().invoke(app, ["--json", "service", "start"])
    assert json.loads(again.stdout)["started"] is False, "runs already: nothing asked"
    assert rlxd.calls == ["serve --detach --service"]


def test_stop_ends_the_service_then_an_idle_rlxd_and_restart_leaves_rlxd(rlxd: FakeRlxd) -> None:
    CliRunner().invoke(app, ["service", "start"])
    stopped = CliRunner().invoke(app, ["--json", "service", "stop"])
    assert stopped.exit_code == 0, stopped.output
    said = json.loads(stopped.stdout)
    assert said["stopped"] is True and said["rlxd"]["running"] is False
    assert rlxd.calls[-2:] == ["service.stop", "stop_if_idle"] and not rlxd.up
    assert service_host.running_service() is None
    assert service_host.stopped_by_you(), "a stop the person asked for, as before"
    nothing = CliRunner().invoke(app, ["--json", "service", "stop"])
    assert json.loads(nothing.stdout) == {"stopped": False}, "an rlxd not running it is left"
    CliRunner().invoke(app, ["service", "start"])
    restarted = CliRunner().invoke(app, ["--json", "service", "restart"])
    assert restarted.exit_code == 0, restarted.output
    assert rlxd.calls[-1] == "service.restart" and rlxd.up, "in the same rlxd (#101)"


STATUS_FIELDS = {
    "running", "pid", "version", "this_version", "version_mismatch", "host", "started_at",
    "uptime_s", "parts", "at_login",
}  # fmt: skip
"""Every field ``rlx service status --json`` printed before rlxd ran the service."""


def test_status_keeps_every_field_and_adds_what_rlxd_says(rlxd: FakeRlxd) -> None:
    CliRunner().invoke(app, ["service", "start"])
    result = CliRunner().invoke(app, ["--json", "service", "status"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert set(data) == STATUS_FIELDS | {"supervisor"}, set(data) ^ STATUS_FIELDS
    assert data["running"] is True and data["pid"] == os.getpid()
    assert data["supervisor"] == {
        "rlxd_pid": 999,
        "service": {"wanted": True, "restarts": 0, "pid": 1000},
    }
    text = CliRunner().invoke(app, ["service", "status"])
    assert "  rlxd runs it (rlxd pid 999)" in text.stdout.splitlines(), text.stdout


def test_without_rlxd_status_is_as_before_and_its_supervisor_none() -> None:
    result = CliRunner().invoke(app, ["--json", "service", "status"])
    data = json.loads(result.stdout)
    assert set(data) == STATUS_FIELDS | {"supervisor"} and data["supervisor"] is None


def test_an_old_python_service_is_stopped_by_its_quit_request_not_rlxd(
    wire: Wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.10.2's service, started without rlxd, still running beside an rlxd that does not run
    the service: stopped as 0.10.2 stops it, and rlxd left alone."""
    fake = FakeRlxd(up=True, runs=False)
    monkeypatch.setattr(service_rlxd, "find", lambda timeout=0.0: fake)
    part = Probe()

    def old() -> None:
        service_host.run_service(parts=[part], signals=False)

    thread = threading.Thread(target=old, daemon=True)
    thread.start()
    _until(lambda: service_host.running_service() is not None, "the old service runs")
    # Asked by another process, as rlx is: this one's own instance is the service's here, and
    # its end is the thread's, as a process's end is what the real wait waits for.
    monkeypatch.setattr(instances, "this_instance", lambda: None)

    def thread_gone(instance: Any, timeout: float, **_: Any) -> bool:
        thread.join(timeout)
        return not thread.is_alive()

    monkeypatch.setattr(instances, "wait_gone", thread_gone)
    assert service_host.stop_service() is True
    thread.join(10)
    assert part.stopped and "stop" not in fake.calls


# --- lifetimes: a TUI's quit leaves rlxd and its children ----------------------------------------


def test_quitting_a_tui_leaves_rlxd_and_the_service_running(
    rlxd: FakeRlxd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.cli.ui.app import FleetApp
    from tests.test_ui_shell import seed, settle

    CliRunner().invoke(app, ["service", "start"])
    seed(tmp_path, ("prj_a", "alpha", None))

    async def run() -> None:
        shell = FleetApp(refresh_seconds=3600, doctor=lambda: [])
        async with shell.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await settle(shell)
            await shell.action_quit()

    asyncio.run(run())
    assert "stop" not in rlxd.calls, rlxd.calls
    assert service_host.running_service() is not None, "the service outlives every TUI"


# --- the login item's `rlx service run`: rlxd's where it is installed, 0.10.2's where not -------


def test_run_hands_over_to_rlxd_where_installed_and_is_0102s_host_where_not(
    rlxd: FakeRlxd, monkeypatch: pytest.MonkeyPatch
) -> None:
    execs: list[list[str]] = []

    def exec_rlxd(argv: Any) -> None:
        execs.append(list(argv))
        raise SystemExit(0)  # what execve's replacement of this process looks like here

    hosted: list[dict[str, Any]] = []
    monkeypatch.setattr(service_rlxd, "_exec_rlxd", exec_rlxd)
    monkeypatch.setattr(service_host, "run_service", lambda **kw: hosted.append(kw))
    monkeypatch.setattr(service_host, "log_to_file", lambda: None)
    for words in (["service", "run"], ["service", "run", "--at-login"]):
        result = CliRunner().invoke(app, words)
        assert result.exit_code == 0, result.output
    assert execs == [["/fake/rlxd", "serve", "--service"], ["/fake/rlxd", "serve", "--at-login"]]
    assert hosted == [], "rlxd's: no service of rlx's own"

    monkeypatch.setattr(service_rlxd, "find", lambda timeout=0.0: None)  # no rlxd installed
    result = CliRunner().invoke(app, ["service", "run", "--at-login"])
    assert result.exit_code == 0, result.output
    assert len(execs) == 2 and hosted == [{}], "0.10.2's host, in this process"


def test_a_stop_rlxd_gave_up_on_is_waited_out_and_refused_only_if_it_still_answers() -> None:
    class GivesUp(FakeRlxd):
        def stop(self) -> None:
            self.calls.append("stop")
            raise upgrade_daemons.RlxdError("stop_timed_out", "rlxd still stops")

    answers = iter([{"pid": 1}, None])
    finishing: Any = GivesUp(up=True, runs=True)
    finishing.daemon_status = lambda: next(answers)
    service_rlxd.stop(finishing, wait=5)  # it finished the stop it took: no refusal
    still: Any = GivesUp(up=True, runs=True)
    with pytest.raises(service_rlxd.RlxdRefused, match="still answers after 0 s more"):
        service_rlxd.stop(still, wait=0)
