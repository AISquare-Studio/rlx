"""The rlx service under rlxd (#19, SP1; handoff addendum 7.1): rlxd runs the service's
parts as its child, ``rlx service run --under-rlxd``, and the tray that child asks for.

rlxd runs it only when asked (``rlxd serve --service``, ``--at-login``, or ``service.start``
on a running rlxd), and rlx is what asks: ``rlx service start`` (:func:`start`), the login
item's ``rlx service run --at-login`` (:func:`hand_over`), and everything that starts the
service through ``service_host.start_service`` (asq's start, an install's, an upgrade's, the
home's move). ``rlx service stop`` is ``rlxd stop`` (:func:`stop`).

The child (``service_host.run_service(under_rlxd=...)``):

- knows rlxd by :data:`PARENT_ENV`, rlxd's pid, which must be its parent's
  (:func:`supervisor`): run any other way, it refuses, and exits 2;
- holds no ``service.lock``, rlxd's lock being the one per home, but keeps its instance
  record (``core.instances``, kind ``service``): the TUI's ``ServiceClient`` finds the
  service by it, and the version gate counts it;
- speaks to rlxd in JSON lines (:class:`Pipe`; ``rlxd_proto::ServiceOutput`` and
  ``ServiceInput``): its hello, the tray to start or stop, and why it ends when it ends on
  purpose. Its stdin ending says rlxd stops or died: it stops as a quit request stops it;
- keeps the tray's decisions (``service_tray.TrayPart``: whether one can show, the desktop
  session, the waits for a tray host, the five crashes, the menu's names), but never starts
  a tray itself: :meth:`Pipe.tray` asks rlxd, which starts it with a lifeline and says when it
  started and how it ended (:class:`RlxdTray`, what the part holds as its child);
- registers ``remote`` in ``<home>/daemons/`` while its Remote serves
  (:class:`RegisteredRemote`); rlxd registers the child itself as ``service``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from typing import IO, TYPE_CHECKING, Any, NamedTuple, NoReturn

from aisquare.core import daemons, selfcli
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import upgrade_daemons
from aisquare.services.service_host import RemotePart
from aisquare.services.upgrade_daemons import Rlxd, RlxdError

if TYPE_CHECKING:
    from aisquare.services.service_host import PartHealth

_log = logging.getLogger(__name__)

PARENT_ENV = "RLXD_SERVICE_PARENT"
"""rlxd's pid, as rlxd names it to the child (``rlxd/src/service.rs``)."""

UNDER_RLXD_FLAG = "--under-rlxd"
LIFELINE_FLAG = "--lifeline"
"""The tray's flag under rlxd: it ends as its stdin, rlxd's pipe, ends (``services.tray``)."""

NOT_UNDER_RLXD = (
    f"`{PRODUCT_NAME} service run {UNDER_RLXD_FLAG}` is the {PRODUCT_NAME} service as rlxd runs "
    f"it, and only rlxd starts it: `{PRODUCT_NAME} service start` starts the service"
)
NOT_UNDER_RLXD_EXIT = 2

TRAY_WAIT_SECONDS = 10.0
"""How long the child waits for rlxd to say the tray it asked for started."""
SERVE_TIMEOUT_SECONDS = 70.0
"""How long ``rlxd serve --detach --service`` may take: its start (15 s) and its brain's
(35 s), with room."""
STOP_TIMEOUT_SECONDS = 40.0
"""How long ``rlxd stop`` may take: it waits 30 s for rlxd, the service's wind-down in it
(about 23 s at most: rlxd's connections 4 s, the tray 3 s, the child 12 s, the brain 4 s)."""
STOPPING_WAIT_SECONDS = 30.0
"""How long an rlxd whose ``rlxd stop`` gave up is waited for still, as the upgrade waits for
one (``upgrade_daemons.STOP_TIMEOUT_SECONDS``): it took the request, and finishes it."""
STATUS_TIMEOUT_SECONDS = 3.0
"""How long ``rlxd status`` may take for ``rlx service status``."""


class NotUnderRlxd(Exception):
    """``--under-rlxd`` in a process rlxd did not start."""


class RlxdRefused(Exception):
    """rlxd did not do what it was asked: what it said."""


def supervisor(
    environ: Mapping[str, str] | None = None, *, parent: Callable[[], int] = os.getppid
) -> int:
    """rlxd's pid, as rlxd named it (:data:`PARENT_ENV`) and as this process's parent is.
    :class:`NotUnderRlxd` when it names none, or another than the parent: the env var alone
    is not enough, as anything can set it."""
    named = (os.environ if environ is None else environ).get(PARENT_ENV, "")
    if not named.isdigit() or int(named) <= 1 or parent() != int(named):
        raise NotUnderRlxd(NOT_UNDER_RLXD)
    return int(named)


# --- the child's side of rlxd's pipe -------------------------------------------------------------


class Pipe:
    """The lines the child and rlxd speak: what it writes on ``out`` (its stdout), and what it
    hears on ``into`` (its stdin), read by a thread of its own. ``on_end`` is called once as
    ``into`` ends: rlxd stops, or died."""

    def __init__(self, *, out: IO[bytes], into: IO[bytes]) -> None:
        self._out = out
        self._into = into
        self._writing = threading.Lock()
        self._tray = threading.Condition()
        self._asked = False
        self._started: int | None = None
        self._failed: str | None = None
        self._current: RlxdTray | None = None
        self._ended = False
        self.on_end: Callable[[], None] = lambda: None

    @classmethod
    def of_stdio(cls) -> Pipe:
        """The pipe on this process's own stdin and stdout, which nothing else then writes:
        what the child prints goes to its log (``service_host.log_to_file``)."""
        out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
        into = os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0)
        with contextlib.suppress(OSError):  # stdout is rlxd's pipe alone from here on
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        return cls(out=out, into=into)

    def listen(self) -> None:
        """Starts reading rlxd's lines."""
        threading.Thread(target=self._read, name="rlx-service-rlxd", daemon=True).start()

    def _line_to_rlxd(self, line: Mapping[str, Any]) -> None:
        """One line to rlxd, on a pipe of no buffer; nothing once rlxd is gone. Named apart, and
        written with ``writelines``: what ``RlxdTray.terminate`` reaches is this alone
        (``tests/test_config_writes_stay_in_the_cli.py`` reads calls by name)."""
        data = json.dumps(line, separators=(",", ":")).encode("utf-8") + b"\n"
        with self._writing, contextlib.suppress(OSError, ValueError):
            self._out.writelines([data])

    def hello(self, pid: int, version: str) -> None:
        self._line_to_rlxd({"hello": {"pid": pid, "rlx_version": version}})

    def ended(self, why: str) -> None:
        """Why it ends on purpose: rlxd does not start it again until asked."""
        self._line_to_rlxd({"ended": why})

    def tray(self, argv: Sequence[str], env: Mapping[str, str]) -> RlxdTray:
        """``TrayPart``'s spawn, under rlxd: rlxd asked to start ``argv`` in ``env``, and the
        tray it started once it says so. ``OSError`` when it could not, or said nothing in
        :data:`TRAY_WAIT_SECONDS`."""
        deadline = time.monotonic() + TRAY_WAIT_SECONDS
        with self._tray:
            self._asked, self._started, self._failed = True, None, None
            self._line_to_rlxd({"tray": {"argv": list(argv), "env": dict(env)}})
            while self._started is None and self._failed is None and not self._ended:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._tray.wait(left)
            self._asked = False
            if self._started is not None:
                self._current = RlxdTray(self, self._started)
                return self._current
            why = self._failed or ("rlxd is gone" if self._ended else "rlxd did not start it")
        raise OSError(f"the tray did not start: {why}")

    def stop_tray(self) -> None:
        self._line_to_rlxd({"tray": None})

    def autostart_to_rlxd(self, said: Mapping[str, Any]) -> None:
        """Start at login as it stands, for ``status.autostart`` (#19, SP2)."""
        self._line_to_rlxd({"autostart": dict(said)})

    def _read(self) -> None:
        try:
            for raw in self._into:
                try:
                    line = json.loads(raw)
                except ValueError:
                    _log.warning("rlxd said a line of %d bytes this cannot read", len(raw))
                    continue
                if isinstance(line, dict):
                    self._heard(line)
        except (OSError, ValueError):
            pass
        with self._tray:
            self._ended = True
            if self._current is not None and self._current.returncode is None:
                self._current.returncode = -1  # rlxd's end ended it, or will
            self._tray.notify_all()
        self.on_end()

    def _heard(self, line: Mapping[str, Any]) -> None:
        with self._tray:
            started = line.get("tray_started")
            failed = line.get("tray_failed")
            ended = line.get("tray_ended")
            if isinstance(started, dict) and self._asked and isinstance(started.get("pid"), int):
                self._started = started["pid"]
            elif isinstance(failed, dict) and self._asked:
                self._failed = str(failed.get("message") or "rlxd could not start it")
            elif isinstance(ended, dict) and self._current is not None:
                self._current.returncode = returncode_of(ended.get("code"), ended.get("said"))
                self._current = None
            self._tray.notify_all()


def returncode_of(code: object, said: object) -> int:
    """A tray's end as ``Popen.returncode`` says one: its exit code, or minus the signal
    that ended it (``signal: 9 (SIGKILL)``), or -1 when neither is said."""
    if isinstance(code, int):
        return code
    text = said if isinstance(said, str) else ""
    number = text.removeprefix("signal: ").split(" ", 1)[0]
    return -int(number) if text.startswith("signal: ") and number.isdigit() else -1


class RlxdTray:
    """The tray rlxd runs, as ``TrayPart`` holds a child: its pid, whether and how it ended,
    and a stop, which asks rlxd (it ends the tray, then its tree)."""

    def __init__(self, pipe: Pipe, pid: int) -> None:
        self._pipe = pipe
        self.pid = pid
        self.returncode: int | None = None
        self._stopping = False

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._pipe._tray:
            while self.returncode is None:
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    raise subprocess.TimeoutExpired(["tray"], timeout or 0.0)
                self._pipe._tray.wait(left)
            return self.returncode

    def terminate(self) -> None:
        self._ask_rlxd_to_end_it()

    def kill(self) -> None:
        self._ask_rlxd_to_end_it()  # rlxd escalates: its stdin, SIGTERM, then SIGKILL

    def _ask_rlxd_to_end_it(self) -> None:
        if not self._stopping:
            self._stopping = True
            self._pipe.stop_tray()


# --- Remote's record ----------------------------------------------------------------------------


class RegisteredRemote(RemotePart):
    """The service's Remote under rlxd, registered in ``<home>/daemons/`` as ``remote`` while
    it serves (4.1), not restartable: rlxd starts the service again, not an upgrade."""

    record: daemons.Registration | None = None

    def tick_part(self) -> PartHealth:
        health = super().tick_part()
        self.keep_record()
        return health

    def keep_record(self) -> None:
        """Registered while Remote serves, gone when it does not; a registry that cannot be
        written leaves it unregistered until the next tick, as a daemon runs unregistered."""
        serving = self.controller is not None and self.controller.remote_serving
        if serving and self.record is None:
            argv = selfcli.argv_for(["service", "run", UNDER_RLXD_FLAG])
            try:
                self.record = daemons.register("remote", argv=argv, restartable=False)
            except OSError:
                _log.warning("Remote's record could not be written", exc_info=True)
        elif not serving and self.record is not None:
            self.record.deregister()
            self.record = None

    def stop_part(self) -> None:
        try:
            super().stop_part()
        finally:
            if self.record is not None:
                self.record.deregister()
                self.record = None


AUTOSTART_SECONDS = 600.0
"""How often the child reads start at login again for rlxd's ``status.autostart``, the choice
written off when the OS took the item away (:class:`AutostartPart`, #19 SP2)."""


class AutostartPart:
    """Start at login, for rlxd (#19, SP2; handoff addendum 7.2): read as the service starts and
    every :data:`AUTOSTART_SECONDS`, in this process (``service_login.reconcile_the_choice``:
    the choice written off when the OS took the item away, never added back), and told to rlxd
    on the pipe (``{"autostart": {"choice", "registered"}}``), which keeps it as
    ``status.autostart``."""

    name = "autostart"
    every = AUTOSTART_SECONDS
    first = 0.0

    def __init__(self, pipe: Pipe, read: Callable[[], Any] | None = None) -> None:
        self._pipe = pipe
        self._read = read

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        from aisquare.services import service_login
        from aisquare.services.service_host import PartHealth

        autostart, wrote = (self._read or service_login.reconcile_the_choice)()
        said = autostart.to_json()
        self._pipe.autostart_to_rlxd(said)
        detail = "turned off: its login item was taken away outside rlx" if wrote else None
        return PartHealth("ok", detail or "start at login read", extra={"autostart": said})

    def stop_part(self) -> None:
        return None


def parts(pipe: Pipe, rlxd_pid: int) -> list[Any]:
    """What the child hosts: the service's parts, with Remote's record, the tray's decisions
    with rlxd starting the tray (:meth:`Pipe.tray`), and start at login for rlxd's status
    (:class:`AutostartPart`)."""
    from aisquare.services.service_host import NudgePart, ShipPart, SweepPart, UsagePart
    from aisquare.services.service_tray import TrayPart, in_rlxd

    return [
        RegisteredRemote(),
        UsagePart(),
        NudgePart(),
        SweepPart(),
        ShipPart(),
        AutostartPart(pipe),
        TrayPart(spawn=pipe.tray, service_pid=rlxd_pid, lifeline=True, in_rlxd=in_rlxd),
    ]


# --- rlxd, as rlx drives it ---------------------------------------------------------------------


def find(timeout: float = SERVE_TIMEOUT_SECONDS) -> Rlxd | None:
    """The rlxd command line installed beside rlx, which talks to this home's rlxd; ``None``
    when there is none (the service is then 0.10.2's, in rlx alone)."""
    if sys.platform == "win32":
        return None  # no rlx service on native Windows in this release
    installed = upgrade_daemons.installed_rlxd()
    return None if installed is None else Rlxd((str(installed),), timeout)


def status(rlxd: Rlxd) -> dict[str, Any] | None:
    """``rlxd status --json``'s data; ``None`` when no rlxd answers."""
    return rlxd.daemon_status()


def service_of(found: Mapping[str, Any] | None) -> dict[str, Any]:
    """``status.service`` from rlxd's status: ``{}`` for none, or an rlxd before it."""
    service = (found or {}).get("service")
    return service if isinstance(service, dict) else {}


def runs_it(rlxd: Rlxd | None) -> bool:
    """Whether this home's rlxd runs the service: asked to, and not since told it ended."""
    if rlxd is None:
        return False
    return service_of(status(rlxd)).get("wanted") is True


def start(rlxd: Rlxd) -> dict[str, Any]:
    """``rlxd serve --detach --service``: rlxd started with the service, or the running rlxd
    asked to run it. What it printed; :class:`RlxdRefused` with what it said otherwise."""
    try:
        return rlxd.command_data("serve", "--detach", "--service")
    except RlxdError as exc:
        raise RlxdRefused(str(exc)) from exc


def stop(rlxd: Rlxd, *, wait: float = STOPPING_WAIT_SECONDS) -> None:
    """``rlxd stop``, which ends the service's tray and child, then the rest of rlxd. One whose
    command gave up (``stop_timed_out``) is waited for, ``wait`` seconds, until no rlxd
    answers: :class:`RlxdRefused` only when one still does then."""
    try:
        rlxd.stop()
    except RlxdError as exc:
        deadline = time.monotonic() + wait
        while rlxd.daemon_status() is not None:
            if time.monotonic() >= deadline:
                raise RlxdRefused(f"{exc}; it still answers after {wait:.0f} s more") from exc
            time.sleep(0.5)


# --- what rlxd ends when it stops (#101) ---------------------------------------------------------


class InRlxd(NamedTuple):
    """A terminal that runs in rlxd, which ends when rlxd does."""

    id: str
    """Its PTY's, never given again."""
    name: str
    """The fleet agent in it, as the tray and the refusals name one (``coder-1 (rlx)``), else
    the terminal's own label."""


def live_in(rlxd: Rlxd) -> list[InRlxd]:
    """Every terminal that runs in rlxd now, named. :class:`RlxdRefused` when it would not
    say."""
    from aisquare.services import lifecycle

    try:
        ptys = rlxd.call("pty.list").get("ptys")
    except RlxdError as exc:
        raise RlxdRefused(str(exc)) from exc
    found = [p for p in ptys if isinstance(p, dict)] if isinstance(ptys, list) else []
    live = [p for p in found if p.get("pty_id") and not p.get("exited")]
    agents = lifecycle.agents_in_rlxd() if live else {}
    return [
        InRlxd(
            str(p["pty_id"]),
            agents.get(str(p["pty_id"])) or f"the terminal {p.get('label') or 'with no name'}",
        )
        for p in live
    ]


def end_service(rlxd: Rlxd) -> None:
    """``service.stop``: the service's tray and child ended, rlxd and every agent in it left
    running. :class:`RlxdRefused` when it was not done."""
    _service_call(rlxd, "service.stop")


def restart_in(rlxd: Rlxd) -> None:
    """``service.restart``: the service's child ended and started again at once, as the rlx now
    installed, in the same rlxd. :class:`RlxdRefused` when it was not done."""
    _service_call(rlxd, "service.restart")


def _service_call(rlxd: Rlxd, method: str) -> None:
    try:
        rlxd.call(method)
    except RlxdError as exc:
        if exc.code == "unknown_method":  # never a release's: the service came with these
            raise RlxdRefused("an older rlxd runs the service, and can't stop it alone") from exc
        raise RlxdRefused(str(exc)) from exc


def end_terminal(rlxd: Rlxd, terminal: InRlxd) -> None:
    """``pty.kill``; one that ended meanwhile is as killed."""
    try:
        rlxd.call("pty.kill", {"pty_id": terminal.id})
    except RlxdError as exc:
        if exc.code not in ("unknown_pty", "not_running"):
            raise RlxdRefused(str(exc)) from exc


def stop_unless_held(
    rlxd: Rlxd, *, ptys_only: bool = False, wait: float = STOPPING_WAIT_SECONDS
) -> str | None:
    """rlxd stopped if it holds nothing (``stop_if_idle``: its look and its stop one step), and
    waited for: ``None``, or what it holds, in its words. ``ptys_only``: a live terminal alone
    keeps it, for a quit that named each one. :class:`RlxdRefused` when it would not say, or
    was still there ``wait`` seconds after it agreed."""
    try:
        rlxd.call("stop_if_idle", {"ptys_only": True} if ptys_only else None)
    except RlxdError as exc:
        if exc.code == "not_idle":
            return str(exc)
        if exc.code == "not_running":
            return None
        raise RlxdRefused(str(exc)) from exc
    deadline = time.monotonic() + wait
    while rlxd.daemon_status() is not None:
        if time.monotonic() >= deadline:
            raise RlxdRefused(f"it agreed to stop, and still answers after {wait:.0f} s")
        time.sleep(0.2)
    return None


def hand_over(*, at_login: bool) -> bool:
    """``rlx service run`` (and the login item's ``--at-login``) where rlxd is installed: this
    process becomes ``rlxd serve --service`` (``--at-login``), in the foreground, so the OS
    that started it keeps rlxd. ``False`` where there is no rlxd: the service is then 0.10.2's,
    in this process. Never returns otherwise."""
    rlxd = find()
    if rlxd is None:
        return False
    flag = "--at-login" if at_login else "--service"
    _exec_rlxd([*rlxd.command, "serve", flag])


def _exec_rlxd(argv: Sequence[str]) -> NoReturn:
    """A registered spawn seam (``core.spawn.SEAMS``): this process replaced by rlxd, told the
    home this rlx reads (``core.spawn.rlxd_env``), with no agent's tracing identity."""
    from aisquare.core.spawn import rlxd_env, untraced_env

    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(argv[0], list(argv), rlxd_env(untraced_env()))
