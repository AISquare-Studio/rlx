"""The rlx service (S1, #32): one headless rlx per home that keeps alive what the TUI took down
with it when the last one quit.

The owner kept a TUI open on the Mac only so that rlx stayed live, and so that the usage reads
through the login Keychain kept working (the brief, rlx-service-and-tray.md). What lived in
the TUI process and died with it (the inventory, board #1265):

- Remote: its server, its ngrok and the watchdog that revives it, and its auto-off. Only a
  TUI start brought it back, and only the TUI that served it kept it.
- The 60 s usage read: the readings on record, and every agent's status line
  (``cache/statusline/fleet.json``), which the before-limit hand-over and the status lines
  read. Five minutes after the last TUI quit, the fleet figure went from every status line.
- The retry of a manager nudge that a draft or a dialog held back (``fleet.
  retry_deferred_nudges``): with no TUI, only the next board write sent it.
- The usage sweep and the usage shipper.
- Power saver's tick (PS1, ``services.power_saver``), which a TUI ran only while it was open.

``rlx service run`` hosts them (:class:`ServiceHost`), one process per home. A TUI that finds
it live leaves them to it, and takes them back when it dies (``cli.ui.app``).

Not here: the daily active ping (a service up every day would count days on which nobody
opened rlx), the release check (its answer is a TUI's to show), the captain's ui socket (its
actions are on screen), the limit hand-overs (an agent's own hooks run them, in a detached
process of their own), the login item (S2, ``services.service_login``) and the tray (S3).

The service is one more instance in the registry (``core.instances``, kind ``service``): the
version gate counts it, a quit request stops it, and :func:`stop` and :func:`start` are what
the home migration and ``rlx upgrade`` call. Beside its record it keeps ``<home>/service/``:
``service.lock``, held while it runs (one service per home), and ``status.json``, what
``rlx service status`` reads, rewritten every :data:`STATUS_SECONDS`. Its log is
``<logs>/service.log``.

POSIX only in 0.10.2 (macOS, Linux, and Windows through WSL, where the fleet runs); rlxd
brings native Windows in 0.10.3.

Under rlxd (#19, SP1; ``services.service_rlxd``): where rlxd is installed, the service is
rlxd's child, ``rlx service run --under-rlxd``, which holds no ``service.lock`` (rlxd's lock is
the one per home) and starts no tray of its own (rlxd starts the one it asks for). It keeps
its instance record, ``status.json`` and every part, so what reads them reads it as before.
:func:`start_service` asks rlxd to run it, and :func:`stop_service` stops rlxd.
"""

from __future__ import annotations

import contextlib
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import IO, TYPE_CHECKING, Any, Literal, Protocol

from aisquare.core import atomic, experimental, instances, locking, paths, selfcli
from aisquare.core.version import PRODUCT_NAME, release_name

if TYPE_CHECKING:
    from aisquare.cli.ui.remote_control import RemoteController
    from aisquare.models import HeadroomSummary
    from aisquare.services.service_rlxd import Pipe

_log = logging.getLogger(__name__)

KIND: instances.Kind = "service"
"""The service's kind in the instance registry."""
SERVICE = f"{PRODUCT_NAME} service"
"""What it is called in what it says: the product's name and the word (never a command)."""
FOLDER = "service"
"""``<home>/service/``: the lock and the status."""
LOCK_NAME = "service.lock"
STATUS_NAME = "status.json"
LOG_NAME = "service.log"

STATUS_SECONDS = 5.0
"""How often ``status.json`` is rewritten: as often as the registry's heartbeat."""
REMOTE_FOLLOW_SECONDS = 2.0
"""How often Remote follows its saved switch, which a TUI flips (:class:`RemotePart`)."""
REMOTE_RETRY_SECONDS: tuple[float, ...] = (2.0, 4.0, 8.0, 16.0, 32.0)
"""The waits before each try again of a Remote the switch asks for that would not start: the
first try, one more after each wait, about a minute in all; then the service stops trying,
saves the switch off and says why (#1717). It tried every follow, for ever, a WARNING each
time, and the switch stayed on with no way off from a TUI."""
REMOTE_TRIES = len(REMOTE_RETRY_SECONDS) + 1
EXPERIMENTAL_OFF = "Remote is experimental and off"
"""The Remote part's ``off`` detail while Remote is off in Settings' *Experimental* (#46)."""
EXPERIMENTAL_OFF_REASON = "Remote turned off in Experimental"
"""Why the service turned off a Remote it served, as its controller tells it."""
LOG_BYTES = 1_000_000
"""``service.log`` is rolled over at this size, one old file kept: a service runs for weeks."""
REMOTE_WATCH_SECONDS = 30.0
"""How often ngrok is revived if it died, and Remote's auto-off looked at, as a TUI does."""
USAGE_SECONDS = 60.0
"""How often the accounts' usage is read, as a TUI's headroom read does."""
NUDGE_SECONDS = 5.0
"""How often a manager nudge held back is retried (a TUI's frame retries every 2 s)."""
SWEEP_FIRST_SECONDS = 45.0
SHIP_FIRST_SECONDS = 60.0
SHIP_CHECK_SECONDS = 300.0
"""The usage sweep and shipper, at a TUI's housekeeping times (``cli.ui.app``)."""
START_WAIT_SECONDS = 10.0
"""How long :func:`start` waits for the service it started to be live."""
STOP_WAIT_SECONDS = 15.0
"""How long :func:`stop` waits for it to be gone: the instance gate's wait for an asq."""
PART_STOP_SECONDS = 30.0
"""How long a part's stop may take: Remote's server and ngrok wind down in seconds."""

NOT_HERE = f"the {SERVICE} runs on macOS and Linux, and on Windows inside WSL, where the fleet runs"
"""Why ``rlx service`` refuses on native Windows."""

NOT_STARTED = f"the {SERVICE} did not start"
"""How :func:`start_service`'s failure begins: a caller that says the start failed passes these
words on (:func:`not_started`), never wraps them in its own (review of #788, n1)."""

PartState = Literal["ok", "off", "waiting", "error"]


class ServiceError(Exception):
    """Something the service, or a command about it, could not do; the message is the line
    to say."""


@dataclass
class PartHealth:
    """How one hosted part is: ``ok``, ``off`` (not wanted), ``waiting`` (wanted, held by
    something else) or ``error``, with a line saying how, and when it last ran."""

    state: PartState
    detail: str | None = None
    last_run: datetime | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"state": self.state, "detail": self.detail}
        out["last_run"] = None if self.last_run is None else self.last_run.isoformat()
        out.update(self.extra)
        return out


class Part(Protocol):
    """One thing the service hosts: started once, ticked every :attr:`every` seconds (the
    first :attr:`first` seconds after the start), stopped once."""

    name: str
    every: float
    first: float

    def start_part(self) -> None: ...

    def tick_part(self) -> PartHealth: ...

    def stop_part(self) -> None: ...


# --- the parts ---------------------------------------------------------------------------------


class RemotePart:
    """Remote, through the controller a TUI drives (``cli.ui.remote_control``, which imports
    no Textual), following the switch saved in ``state.json``: on as the service starts if
    the switch is on, and on or off within :data:`REMOTE_FOLLOW_SECONDS` when a TUI flips
    it. Every :data:`REMOTE_WATCH_SECONDS`, ngrok revived if it died and the auto-off
    enforced, as a TUI's housekeeping does. Stopped with the service, the switch kept: the
    next start serves again.

    Remote is experimental (#46, ``core.experimental``): while it is off, nothing of Remote is
    imported and no controller made, and each follow asks again, so turning it on in Settings
    starts the part within :data:`REMOTE_FOLLOW_SECONDS`, and turning it off stops a Remote
    this part serves (:data:`EXPERIMENTAL_OFF_REASON`), its switch kept for when it is on again.
    """

    name = "remote"
    every = REMOTE_FOLLOW_SECONDS
    first = 0.0

    def __init__(
        self,
        controller: Callable[[], RemoteController] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._make = controller
        self._clock = clock
        self.controller: RemoteController | None = None
        self._watched_at: float | None = None
        self._failures = 0
        """Tries in a row that left Remote off while its switch asks for it on."""
        self._retry_at: float | None = None
        """When the next of those tries is due, on ``clock``; ``None``: at the next follow."""
        self.gave_up: tuple[str, datetime] | None = None
        """Why the service stopped trying, and when: told to a TUI (``status.json``) until the
        switch is turned on again."""
        self._logged: str | None = None
        self._waits_for_the_switch = False
        """Not started because Remote was off in Experimental: made at the follow that finds it
        on, where a controller that would not start stays an error, as it was."""

    def start_part(self) -> None:
        if experimental.remote_enabled():
            self._load()
        else:
            self._waits_for_the_switch = True

    def _load(self) -> RemoteController:
        """Remote's controller, and with it Remote's modules: only once Remote is on. Made once:
        one that raises is the part's error from then on, as at a start, not a traceback in
        ``service.log`` every follow."""
        from aisquare.cli.ui import remote_control

        self._waits_for_the_switch = False
        controller = (self._make or remote_control.RemoteController)()
        controller.on_news = self._hear
        self.controller = controller
        return controller

    def _hear(self, news: str, trouble: bool) -> None:
        """The controller's news, to ``service.log`` once per change: each try of a start resets
        the controller's own once-only, and a Remote that would not start wrote the same
        WARNING every :data:`REMOTE_FOLLOW_SECONDS` (#1717)."""
        if news == self._logged:
            return
        self._logged = news
        _log.log(logging.WARNING if trouble else logging.INFO, "remote: %s", news)

    def tick_part(self) -> PartHealth:
        if not experimental.remote_enabled():
            return self._experimental_off()
        controller = self.controller
        if controller is None and self._waits_for_the_switch:
            controller = self._load()
        if controller is None:
            return PartHealth("error", "not started")
        from aisquare.cli.ui import remote_control

        saved = remote_control.load_remote_state()
        minutes = controller.state.auto_off_minutes
        controller.state = saved  # the switches as any rlx on this home saved them last
        if not saved.remote_enabled:
            self._failures, self._retry_at = 0, None  # turned on again: tries afresh
            if controller.remote_serving:
                controller.turn_off(wait=True, persist=False, reason="remote switched off")
        elif not controller.remote_serving:
            self.gave_up = None
            self._try_start(controller)
        elif saved.auto_off_minutes != minutes:
            # A TUI's auto-off picker, as its client saved it: a new deadline from now.
            controller.set_auto_off(saved.auto_off_minutes, wait=True)
        now = self._clock()
        if self._watched_at is None or now - self._watched_at >= REMOTE_WATCH_SECONDS:
            self._watched_at = now
            if controller.remote_serving:
                controller.revive_tunnel_if_dead()
                controller.enforce_auto_off(wait=True)
        return self.health()

    def _try_start(self, controller: RemoteController) -> None:
        """Start the Remote the switch asks for, when a try is due: again after each of
        :data:`REMOTE_RETRY_SECONDS`, then no more, the switch saved off, why told once.
        Another rlx serving this home is waited for, not counted: it takes nothing to fix."""
        now = self._clock()
        if self._retry_at is not None and now < self._retry_at:
            return
        controller.restore(wait=True)
        if controller.remote_serving or not controller.state.remote_enabled:
            self._failures, self._retry_at = 0, None  # up; or its missed auto-off saved it off
            return
        if controller.served_elsewhere_now():
            self._failures, self._retry_at = 0, None
            return
        self._failures += 1
        if self._failures < REMOTE_TRIES:
            self._retry_at = now + REMOTE_RETRY_SECONDS[self._failures - 1]
            return
        why = controller.message or "Remote would not start"
        self._failures, self._retry_at = 0, None
        controller.switch_off_unstarted()
        self.gave_up = (why, datetime.now(UTC))
        self._hear(f"{why}; tried {REMOTE_TRIES} times, so its switch is saved off", True)

    def _experimental_off(self) -> PartHealth:
        """Remote off in Experimental: one this part serves turned off (its saved switch kept,
        no device revoked, as a quit leaves them), said in ``service.log``, and no try to start
        it until it is on."""
        controller = self.controller
        if controller is not None and controller.remote_serving:
            why = EXPERIMENTAL_OFF_REASON
            self._hear(why, False)  # and what turning off could not do, as trouble, after it
            controller.turn_off(wait=True, persist=False, reason=why, status=why)
        self._failures, self._retry_at, self.gave_up = 0, None, None
        facts: dict[str, Any] = {"on": False, "public_origin": None, "auto_off_at": None}
        return PartHealth("off", EXPERIMENTAL_OFF, extra=facts)

    def health(self) -> PartHealth:
        controller = self.controller
        if controller is None:
            return PartHealth("error", "not started")

        facts: dict[str, Any] = {
            "on": controller.remote_serving,
            "public_origin": controller.public_origin,
            "auto_off_at": (
                None if controller.auto_off_at is None else controller.auto_off_at.isoformat()
            ),
        }
        if controller.remote_serving:
            where = controller.public_origin or "this machine only (ngrok not up)"
            return PartHealth("ok", f"serving: {where}", extra=facts)
        if not controller.state.remote_enabled:
            if self.gave_up is None:
                return PartHealth("off", "switched off", extra=facts)
            why, when = self.gave_up
            facts.update(problem=why, problem_at=when.isoformat())
            return PartHealth("off", f"switched off: {why}", extra=facts)
        if controller.served_elsewhere_now():
            return PartHealth("waiting", "served by another rlx on this home", extra=facts)
        detail = controller.message or "not serving"
        if self._failures:
            detail = f"{detail} (try {self._failures} of {REMOTE_TRIES})"
        return PartHealth("error", detail, extra=facts)

    def stop_part(self) -> None:
        controller = self.controller
        if controller is None:
            return
        controller.shutdown_for_exit(wait=True)  # its switch kept: the next start serves again
        controller.wait_until_off(PART_STOP_SECONDS)
        controller.writes_done(PART_STOP_SECONDS)
        pushes = sys.modules.get("aisquare.services.remote_push")  # loaded by all that push
        if pushes is not None:
            with contextlib.suppress(Exception):
                pushes.push_drain()


ReadHeadroom = Callable[..., "HeadroomSummary"]


KEYCHAIN_OUT_OF_REACH = (
    "Keychain locked: this service was started from an SSH login, and macOS keeps the login "
    "Keychain from that session, so Claude Code's usage reads come back empty; start it from "
    "a terminal at the Mac"
)
"""The usage part's health, and ``rlx service start``'s warning, for a service in an SSH
login's session on macOS (design A.3 of #32)."""


FROM_AN_SSH_LOGIN = (
    "rlx was opened from an SSH login, where the Mac's login Keychain and menu bar are out of "
    "reach, and the OS did not start it for the login at the Mac; it starts there"
)
"""Why asq's start leaves the service to the OS from an SSH login (:func:`start_when_meant`)."""


def keychain_out_of_reach() -> bool:
    """Whether this process runs in a macOS security session an SSH login established
    (``core.login_session``), where the login Keychain does not answer: every process started
    from it, a detached service included, inherits that session. ``False`` off macOS, or when
    macOS cannot be asked."""
    from aisquare.core import login_session

    return login_session.remote_session() is True


class UsagePart:
    """The accounts' usage, every :data:`USAGE_SECONDS`, through the cache a TUI reads
    (``claude_accounts.read_fleet_headroom``): the network is asked only for a reading over
    five minutes old, the readings are recorded, and ``fleet.json`` is written for every
    agent's status line. One read per agent that has accounts, as a TUI's dots are. In the
    login session only does the Keychain answer: a service started over SSH says so in its
    health, and never writes a figure over the Mac's (``write_statusline_fleet``)."""

    name = "usage"
    every = USAGE_SECONDS
    first = 0.0

    def __init__(
        self,
        read: ReadHeadroom | None = None,
        *,
        out_of_reach: Callable[[], bool] = keychain_out_of_reach,
    ) -> None:
        self._read = read
        self._out_of_reach = out_of_reach
        self._locked = False

    def start_part(self) -> None:
        self._locked = self._out_of_reach()  # a process's session is its own for good

    def tick_part(self) -> PartHealth:
        from aisquare.services import claude_accounts as accounts_service

        read = self._read or accounts_service.read_fleet_headroom
        accounts = accounts_service.list_accounts()
        agents = sorted({account.agent for account in accounts})
        said: list[str] = []
        room = 0
        for agent in agents or [accounts_service.AGENT]:
            summary = read(agent=agent)
            line = f"{agent}: {summary.level}, {summary.usable} usable"
            if summary.needs_login:
                line += f", {summary.needs_login} to sign in"
            said.append(line)
            lefts = getattr(summary, "left_by_slot", None) or {}
            room += sum(1 for left in lefts.values() if left > 0)
        # The tray's "Accounts with room: k of n" (#34): an account with any of its limiting
        # window left, of the enabled ones.
        counts = {"room": room, "accounts": sum(1 for a in accounts if not a.disabled)}
        if self._locked:
            return PartHealth("error", f"{KEYCHAIN_OUT_OF_REACH} ({'; '.join(said)})", extra=counts)
        return PartHealth("ok", "; ".join(said), extra=counts)

    def stop_part(self) -> None:
        return None


class NudgePart:
    """A manager nudge a draft or a dialog held back, sent once its input box is clear, every
    :data:`NUDGE_SECONDS` (``fleet.retry_deferred_nudges``: one indexed read when nothing is
    held back)."""

    name = "nudges"
    every = NUDGE_SECONDS
    first = 0.0

    def __init__(self, retry: Callable[[], int] | None = None) -> None:
        self._retry = retry
        self.sent = 0

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        from aisquare.services import fleet as fleet_service

        self.sent += (self._retry or fleet_service.retry_deferred_nudges)()
        return PartHealth("ok", f"{self.sent} sent since the service started")

    def stop_part(self) -> None:
        return None


POWER_SAVER_STOP_WAIT = 20.0
"""How long the service's stop waits for a power saver tick still running (a turn-off resuming
agents, a pause in its grace): past it the service ends, and the next one takes it up."""


def _in_a_worker(run: Callable[[], None]) -> None:
    threading.Thread(target=run, name="power-saver-tick", daemon=True).start()


class PowerSaverPart:
    """Power saver (PS1), every :data:`~aisquare.services.power_saver.TICK_SECONDS`:
    ``power_saver.tick_power_saver``, which reads the switch, measures rlx with one ``ps`` and
    takes its steps while it is on, and does nothing more than read the config while it is
    off. A TUI leaves it to the service while one runs (``cli.ui.app``); the tick's lock keeps
    any two from both acting.

    The tick runs in a worker of its own, as the TUI's does: a pause waits out its grace and a
    turn-off restarts the agents it paused, which on the host's one thread would hold every
    other part (the nudges, the usage read). A tick is not started while one still runs; the
    health is the last finished tick's. ``start`` is the seam: how a tick is run. Its methods
    have names of their own: the config-write guard follows calls by bare name, and a
    ``_run`` here chained a hook through the store broker's method of that name to a config
    write."""

    name = "power-saver"
    first = 0.0

    def __init__(
        self,
        tick: Callable[[], object] | None = None,
        *,
        start: Callable[[Callable[[], None]], None] = _in_a_worker,
    ) -> None:
        from aisquare.services import power_saver

        self.every = power_saver.TICK_SECONDS
        self._power_saver_tick = tick
        self._start_a_tick = start
        self._idle = threading.Event()
        self._idle.set()
        self._health = PartHealth("waiting", "its first tick is running")

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        if self._idle.is_set():  # only the host's thread starts one: no race to clear it
            self._idle.clear()
            try:
                self._start_a_tick(self._tick_in_its_worker)
            except Exception:
                self._idle.set()
                raise
        return self._health

    def _tick_in_its_worker(self) -> None:
        try:
            self._health = self._power_saver_health()
        except Exception as exc:  # the host's own catch is on its thread, not this one
            _log.exception("the service's power-saver failed")
            self._health = PartHealth("error", _said(exc))
        finally:
            self._idle.set()

    def _power_saver_health(self) -> PartHealth:
        from aisquare.services import power_saver

        report = (
            self._power_saver_tick()
            if self._power_saver_tick
            else power_saver.tick_power_saver(by="service")
        )
        if not isinstance(report, power_saver.Report):
            return PartHealth("ok", "ticked")
        if report.skipped == "off":
            return PartHealth("off", "power saver is off")
        state = report.state
        extra: dict[str, Any] = {"over": state.over, "paused": len(state.paused)}
        if state.problem or state.undo_failed:  # said by report.said(), as the CLI's Now line
            return PartHealth("error", report.said(), extra=extra)
        if state.left_to_undo:  # off, with processes kept low until they end: said, no error
            return PartHealth("off", report.said(), extra=extra)
        return PartHealth("ok", report.said(), extra=extra)

    def stop_part(self) -> None:
        """Waits for a tick still running, at most :data:`POWER_SAVER_STOP_WAIT`."""
        if not self._idle.wait(POWER_SAVER_STOP_WAIT):
            _log.warning("the service stopped with a power saver tick still running")


SWEEP_COMMAND = ("service", "sweep")
"""What :class:`SweepPart` runs in a process of its own: a hidden ``rlx service`` verb, which is
no feature (``cli.app._NOT_FEATURES``). It ran ``metrics stats``, a counted command, whose
close sends the day's active ping: every day the service was up sent it with nobody at rlx,
which the ruling on #32 (Q2) keeps out (#1842)."""


SWEEP_SLACK_SECONDS = 30.0
"""What :class:`SweepPart` waits past ``usage_stats.SWEEP_EVERY`` between two children. Each
child's ``maybe_sweep`` checks that throttle after its Python start-up, so a child every
exactly ``SWEEP_EVERY`` ran or skipped on start-up jitter: live, 4 of 9 +10-minute children
skipped, a cadence of 10 or 20 minutes and a Python process each for nothing (#32's tester)."""


class SweepPart:
    """The usage sweep the *Usage & stats* page reads, in a process of its own: ``metrics stats``
    sweeps first (``usage_stats.maybe_sweep``, at most every ten minutes, one process at a
    time). In this process it would keep what it read, about 140 MB, for as long as the
    service runs (measured for #32's idle budget), and hold the other parts up for as long as
    a first sweep takes."""

    name = "sweep"
    first = SWEEP_FIRST_SECONDS

    def __init__(self, sweep: Callable[[], object] | None = None) -> None:
        from aisquare.services import usage_stats

        self.every = usage_stats.SWEEP_EVERY.total_seconds() + SWEEP_SLACK_SECONDS
        self._sweep = sweep
        self._child: subprocess.Popen[bytes] | None = None

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        if self._sweep is not None:
            self._sweep()
            return PartHealth("ok", "swept")
        child = self._child
        if child is not None and child.poll() is None:
            return PartHealth("ok", f"a sweep runs (pid {child.pid})")
        self._child = _detached(selfcli.argv_for(list(SWEEP_COMMAND)))
        return PartHealth("ok", f"started a sweep (pid {self._child.pid})")

    def stop_part(self) -> None:
        return None


class ShipPart:
    """The anonymous usage shipment, when sharing is on and one is due, as every feature command
    starts it (``sharing.start_background_ship``: a detached ``metrics ship``, due every 6 h);
    nothing at all while sharing is off."""

    name = "ship"
    every = SHIP_CHECK_SECONDS
    first = SHIP_FIRST_SECONDS

    def __init__(self, ship: Callable[[], object] | None = None) -> None:
        self._ship = ship

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        from aisquare.core import sharing

        if not sharing.enabled():
            return PartHealth("off", "usage sharing is off")
        if self._ship is not None:
            self._ship()
            return PartHealth("ok", "looked for a shipment due")
        started = sharing.start_background_ship()
        return PartHealth("ok", "started a shipment" if started else "no shipment due")

    def stop_part(self) -> None:
        return None


def _detached(
    command: Sequence[str], *, env: Mapping[str, str] | None = None
) -> subprocess.Popen[bytes]:
    """``command`` in a session of its own, its output in the service's log, reaped when it ends
    (a thread waits for it), so that it leaves no zombie in a process that lives on. In ``env``
    when given (the tray's, the desktop session's as it is now, SV3), else this process's; never
    with an agent's tracing identity."""
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    from aisquare.core import spawn

    with open(log, "ab") as out:
        child = subprocess.Popen(
            list(command),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=out,
            start_new_session=True,
            close_fds=True,
            env=spawn.untraced_env(env),
        )
    reaper = threading.Thread(target=child.wait, name="rlx-service-child", daemon=True)
    reaper.start()
    return child


def default_parts() -> list[Part]:
    """What the service hosts, in the order they start (and stop in reverse). The tray last
    (#34): its child reads what the others wrote."""
    from aisquare.services.service_tray import TrayPart

    return [
        RemotePart(),
        UsagePart(),
        NudgePart(),
        PowerSaverPart(),
        SweepPart(),
        ShipPart(),
        TrayPart(),
    ]


# --- the host ----------------------------------------------------------------------------------


@dataclass
class _Hosted:
    part: Part
    due: float
    health: PartHealth


class ServiceHost:
    """Runs :class:`Part` s on one thread: each ticks when it is due, and the thread sleeps
    until the next is, so an idle service wakes only for what it does. A part that raises
    is an ``error`` in the status, said in the log, and ticks again next time: never the
    end of the service."""

    def __init__(
        self,
        parts: Sequence[Part],
        *,
        clock: Callable[[], float] = time.monotonic,
        status_path: Path | None = None,
        describe: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._clock = clock
        self._status_path = status_path
        self._describe = describe or dict
        self._hosted = [_Hosted(part, 0.0, PartHealth("waiting", "not started")) for part in parts]
        self._status_due = 0.0
        self.started_at = datetime.now(UTC)

    @property
    def parts(self) -> list[Part]:
        return [hosted.part for hosted in self._hosted]

    def health(self) -> dict[str, PartHealth]:
        return {hosted.part.name: hosted.health for hosted in self._hosted}

    def start_parts(self) -> None:
        now = self._clock()
        for hosted in self._hosted:
            try:
                hosted.part.start_part()
            except Exception as exc:
                _log.exception("the service could not start %s", hosted.part.name)
                hosted.health = PartHealth("error", f"did not start: {_said(exc)}")
            hosted.due = now + hosted.part.first
        self._status_due = now

    def tick_parts(self) -> float:
        """Tick every part that is due, write the status if it is due; how many seconds until
        the next thing is."""
        for hosted in self._hosted:
            if self._clock() < hosted.due:
                continue
            try:
                health = hosted.part.tick_part()
                health.last_run = datetime.now(UTC)
                hosted.health = health
            except Exception as exc:
                _log.exception("the service's %s failed", hosted.part.name)
                hosted.health = PartHealth("error", _said(exc), last_run=datetime.now(UTC))
            hosted.due = self._clock() + hosted.part.every
        if self._clock() >= self._status_due:
            self.write_status()
            self._status_due = self._clock() + STATUS_SECONDS
        soonest = min([self._status_due, *(hosted.due for hosted in self._hosted)])
        return max(0.0, soonest - self._clock())

    def stop_parts(self) -> None:
        for hosted in reversed(self._hosted):
            try:
                hosted.part.stop_part()
            except Exception:
                _log.exception("the service could not stop %s", hosted.part.name)
            hosted.health = PartHealth("off", "the service stopped")

    def run_until(self, stop: threading.Event) -> None:
        """Start the parts, tick them until ``stop`` is set, then stop them."""
        self.start_parts()
        try:
            while not stop.is_set():
                stop.wait(self.tick_parts())
        finally:
            self.stop_parts()

    def status_record(self) -> dict[str, Any]:
        return {
            **self._describe(),
            "started_at": self.started_at.isoformat(),
            "written_at": datetime.now(UTC).isoformat(),
            "parts": {name: health.to_json() for name, health in self.health().items()},
        }

    def write_status(self) -> None:
        if self._status_path is None:
            return
        try:
            self._status_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            body = json.dumps(self.status_record())
            atomic.write_replacing(self._status_path, body, durable=False, owner_only=True)
        except OSError:
            _log.warning("the service's status could not be written", exc_info=True)
        roll_log_if_due()  # every STATUS_SECONDS: lines on fd 1 and 2 count too


def _said(exc: BaseException) -> str:
    text = str(exc).strip()
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


# --- where it keeps things ---------------------------------------------------------------------


def service_dir() -> Path:
    """``<home>/service/``, this user's only (``0700``)."""
    folder = paths.aisquare_home() / FOLDER
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    return folder


def status_path() -> Path:
    return paths.aisquare_home() / FOLDER / STATUS_NAME


def log_path() -> Path:
    return paths.log_dir() / LOG_NAME


STOPPED_NAME = "stopped-by-you"
"""``<home>/service/stopped-by-you``: a stop the person asked for (:func:`mark_stopped_by_you`)."""

STOPPED_BY_YOU = "stopped by you"


def mark_stopped_by_you() -> None:
    """A stop the person asked for (``rlx service stop``, and so the tray's *Quit rlx now*),
    recorded as it is asked (SV2): it holds until they start it again (``rlx service start``,
    the Doctor's or App settings' start), an install, an update or the home's move starts it
    (:func:`start_service` clears it), or the next login does (:func:`run_service` clears it as
    any service starts). asq's start honours it (:func:`start_when_meant`), and the Doctor reads
    it as an ok row with the start button, never a warning: nothing failed."""
    (service_dir() / STOPPED_NAME).write_text(f"{datetime.now(UTC).isoformat()}\n", "utf-8")


def stopped_by_you() -> bool:
    """Whether the person's stop holds (:func:`mark_stopped_by_you`). Reads only."""
    try:
        return (paths.aisquare_home() / FOLDER / STOPPED_NAME).exists()
    except OSError:
        return False


def forget_the_stop() -> None:
    """The person's stop no longer holds (:func:`mark_stopped_by_you`): the service is started
    again, or a quit stopped nothing after all."""
    with contextlib.suppress(OSError):
        (paths.aisquare_home() / FOLDER / STOPPED_NAME).unlink(missing_ok=True)


QUIT_SAID_NAME = "quit-said.json"
"""In the service's folder: why the tray's last *Quit rlx* stopped nothing, for its menu."""


def say_the_quit(refused: NotNamed) -> None:
    """A quit that found an agent its question had not named, told where the person looks next
    (#101): the tray's menu, its next question naming that agent too, and the service's log.
    The quit runs detached from the tray, so it is left in the service's folder."""
    live = [{"id": one.id, "name": one.name} for one in refused.live]
    said = {"said": str(refused), "in_rlxd": live, "at": time.time()}
    with contextlib.suppress(OSError):
        (service_dir() / QUIT_SAID_NAME).write_text(json.dumps(said), encoding="utf-8")
    line = f"{datetime.now().isoformat(sep=' ', timespec='seconds')} INFO quit: {refused}\n"
    with contextlib.suppress(OSError):
        log_path().parent.mkdir(parents=True, exist_ok=True)
        with log_path().open("a", encoding="utf-8") as log:
            log.write(line)


# --- running it: ``rlx service run`` -----------------------------------------------------------


@contextlib.contextmanager
def _one_per_home() -> Iterator[None]:
    """Hold ``service.lock`` for the block: one service per home. :class:`ServiceError` when
    another holds it."""
    fd = locking.open_lock_file(service_dir() / LOCK_NAME, mode=0o600)
    try:
        try:
            locking.lock_exclusive(fd)
        except OSError:
            other = running_service()
            pid = f" (pid {other.pid})" if other is not None else ""
            raise ServiceError(f"the {SERVICE} already runs on this home{pid}") from None
        yield
    finally:
        os.close(fd)


def _register(*, alone: bool = False) -> instances.Registration:
    """Register as the service, past the version gate: beside a live rlx of another release
    the service starts nothing (two releases would race on the store's migrations), and
    says which one; it never asks a TUI to quit. ``alone`` (under rlxd, which holds no
    ``service.lock``): nor beside another live service, such as 0.10.2's started without rlxd,
    which says so."""
    me = instances.describe_this_process(kind=KIND)
    with instances.gate() as roll:
        other = next((i for i in roll.live if i.differs_from(me)), None)
        if other is not None:
            raise ServiceError(_another_release(other, me))
        if alone:
            service = next((i for i in roll.live if i.kind == KIND), None)
            if service is not None:
                raise ServiceError(f"the {SERVICE} already runs on this home (pid {service.pid})")
        return instances.register(me)


def _another_release(other: instances.Instance, me: instances.Instance) -> str:
    """Why the service of ``me``'s release does not start beside ``other``, a live rlx of another
    release on this home (:func:`_register`, :func:`held_back`)."""
    return (
        f"not started: {other.label} runs another release on this home; the service "
        f"runs {release_name(me.version)}. Quit that rlx, or start the service of its "
        "release"
    )


def held_back() -> str | None:
    """Why a service of this release would not start now: a live rlx of another release on this
    home, which :func:`_register` refuses it beside (SV2). ``None`` when nothing holds it back,
    and when the registry cannot be read. Reads only: registers nothing and prunes nothing."""
    me = instances.describe_this_process(kind=KIND)
    try:
        live = instances.live_instances(prune=False)
    except OSError:
        return None
    other = next((i for i in live if i.differs_from(me)), None)
    return None if other is None else _another_release(other, me)


Stopping = Callable[[str], None]


@contextlib.contextmanager
def _stopped_by_signals(stop: Stopping) -> Iterator[None]:
    """SIGTERM, SIGINT and SIGHUP stop the service cleanly, as a quit request does: its
    Remote and ngrok first. Signal handlers are the main thread's; elsewhere, nothing."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def handle(signum: int, frame: FrameType | None) -> None:
        stop(signal.Signals(signum).name)

    names = ("SIGTERM", "SIGINT", "SIGHUP")
    before = {name: signal.getsignal(signal.Signals[name]) for name in names}
    for name in names:
        signal.signal(signal.Signals[name], handle)
    try:
        yield
    finally:
        for name, handler in before.items():
            signal.signal(signal.Signals[name], handler)


def run_service(
    *,
    stop: threading.Event | None = None,
    parts: Sequence[Part] | None = None,
    signals: bool = True,
    under_rlxd: Pipe | None = None,
    rlxd_pid: int | None = None,
) -> None:
    """``rlx service run``: host the parts until a quit request, a signal or ``stop``.

    One per home (``service.lock``), registered as the ``service`` instance past the version
    gate, its status kept in ``status.json`` while it runs and removed as it ends. Raises
    :class:`ServiceError` when it cannot start.

    ``under_rlxd`` (``rlx service run --under-rlxd``, rlxd's child, rlxd's pid ``rlxd_pid``):
    no ``service.lock``, and refused beside another live service; the parts of
    ``service_rlxd.parts``, the tray started by rlxd; its stdin's end (rlxd stops, or died)
    stops it as a quit request does; and a quit request it ends on is said to rlxd, which then
    does not start it again until asked."""
    if sys.platform == "win32":
        raise ServiceError(NOT_HERE)
    stopping = stop if stop is not None else threading.Event()
    asked_to_quit: list[str] = []

    def stop_now(why: str) -> None:
        _log.info("the %s stops: %s", SERVICE, why)
        stopping.set()

    def quit_asked(who: str) -> None:
        asked_to_quit.append(f"{who} asked it to quit")
        stop_now(asked_to_quit[-1])

    alone = under_rlxd is not None
    with contextlib.nullcontext() if alone else _one_per_home():
        registration = _register(alone=alone)
        forget_the_stop()  # it runs: at login, or however it was started
        try:
            registration.deliver_quits_to(lambda asked: quit_asked(asked.who))
            registration.start()
            me = registration.instance
            if under_rlxd is not None:
                under_rlxd.on_end = lambda: stop_now("rlxd stops, or ended")
                under_rlxd.listen()
                if parts is None:
                    from aisquare.services import service_rlxd

                    parts = service_rlxd.parts(under_rlxd, rlxd_pid or os.getppid())
            host = ServiceHost(
                default_parts() if parts is None else parts,
                status_path=status_path(),
                describe=lambda: {
                    "pid": me.pid,
                    "version": me.version,
                    "schema": me.schema,
                    "host": me.host,
                    "instance": me.id,
                },
            )
            _log.info("the %s runs: %s", SERVICE, me.label)
            if under_rlxd is not None:
                under_rlxd.hello(me.pid, me.version)
            with _stopped_by_signals(stop_now) if signals else contextlib.nullcontext():
                host.run_until(stopping)
            if under_rlxd is not None and asked_to_quit:
                under_rlxd.ended(asked_to_quit[0])
        finally:
            with contextlib.suppress(OSError):
                status_path().unlink(missing_ok=True)
            registration.deregister()
            _log.info("the %s stopped", SERVICE)


# --- asking about it, starting and stopping it -------------------------------------------------


@dataclass(frozen=True)
class ServiceRemote:
    """The Remote the service hosts, as its ``status.json`` says it: for a TUI that is the
    service's client (``RemoteController.service``)."""

    on: bool
    public_origin: str | None = None
    auto_off_at: datetime | None = None
    problem: str | None = None
    """Why the service stopped trying to start Remote, its switch saved off (#1717)."""
    problem_at: datetime | None = None


@dataclass(frozen=True)
class Hosting:
    """A live service of this release, which hosts what a TUI would: the TUI is its client
    (``cli.ui.service_client``)."""

    instance: instances.Instance
    remote: ServiceRemote


def hosting(live: Sequence[instances.Instance] | None) -> Hosting | None:
    """The service among ``live`` (a TUI's frame's registry read) that hosts for this rlx: of
    this release and store schema, with its Remote as its status says. ``None`` when none
    runs, or the one that runs is of another release (the gate's to settle)."""
    from aisquare.core.store import SCHEMA_VERSION
    from aisquare.core.version import __version__

    found = next((i for i in live or () if i.kind == KIND), None)
    if found is None or found.version != __version__ or found.schema != SCHEMA_VERSION:
        return None
    status = read_status() or {}
    parts = status.get("parts") if status.get("instance") == found.id else None
    remote = parts.get("remote") if isinstance(parts, dict) else None
    if not isinstance(remote, dict):
        return Hosting(found, ServiceRemote(on=False))
    origin = remote.get("public_origin")
    problem = remote.get("problem")
    return Hosting(
        found,
        ServiceRemote(
            on=remote.get("on") is True,
            public_origin=origin if isinstance(origin, str) else None,
            auto_off_at=_when(remote.get("auto_off_at")),
            problem=problem if isinstance(problem, str) else None,
            problem_at=_when(remote.get("problem_at")),
        ),
    )


def _when(value: object) -> datetime | None:
    """A time ``status.json`` holds, as written; ``None`` for none or a damaged one."""
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def running_service(*, prune: bool = False) -> instances.Instance | None:
    """The live rlx service on this home, if one runs (the registry's ``service`` record)."""
    return next((i for i in instances.live_instances(prune=prune) if i.kind == KIND), None)


def read_status() -> dict[str, Any] | None:
    """What the running service last wrote in ``status.json``; ``None`` when there is none or
    it cannot be read."""
    try:
        data = json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass(frozen=True)
class ServiceStatus:
    """``rlx service status``: whether it runs, and how."""

    instance: instances.Instance | None
    status: dict[str, Any] | None
    this_version: str
    supervisor: dict[str, Any] | None = None
    """rlxd, when it runs the service (#19, SP1): its pid and its ``status.service``, as
    ``rlxd status --json`` says them; ``None`` when no rlxd answers, or none was asked."""

    @property
    def live(self) -> bool:
        return self.instance is not None

    @property
    def mismatch(self) -> str | None:
        """``version mismatch: the service runs rlx X, this rlx is Y`` when they differ."""
        if self.instance is None or self.instance.version == self.this_version:
            return None
        return (
            f"version mismatch: the service runs {release_name(self.instance.version)}, this "
            f"rlx is {self.this_version}"
        )

    def uptime(self, now: datetime | None = None) -> float | None:
        if self.instance is None:
            return None
        return max(0.0, ((now or datetime.now(UTC)) - self.instance.started_at).total_seconds())

    def to_json(self, now: datetime | None = None) -> dict[str, Any]:
        instance = self.instance
        parts = (self.status or {}).get("parts") if instance is not None else None
        return {
            "running": instance is not None,
            "pid": None if instance is None else instance.pid,
            "version": None if instance is None else instance.version,
            "this_version": self.this_version,
            "version_mismatch": self.mismatch,
            "host": None if instance is None else instance.host,
            "started_at": None if instance is None else instance.started_at.isoformat(),
            "uptime_s": None if instance is None else round(self.uptime(now) or 0.0),
            "parts": parts if isinstance(parts, dict) else {},
            "supervisor": self.supervisor,
        }


def service_status(*, supervisor: bool = False) -> ServiceStatus:
    """How the service is. ``supervisor``: rlxd asked too (``rlx service status``), one
    ``rlxd status`` more, for :attr:`ServiceStatus.supervisor`."""
    from aisquare.core.version import __version__

    instance = running_service()
    status = read_status() if instance is not None else None
    return ServiceStatus(instance, status, __version__, _supervisor() if supervisor else None)


def _supervisor() -> dict[str, Any] | None:
    """rlxd's pid and ``status.service``, when an rlxd answers and runs the service."""
    from aisquare.services import service_rlxd

    rlxd = service_rlxd.find(service_rlxd.STATUS_TIMEOUT_SECONDS)
    found = None if rlxd is None else service_rlxd.status(rlxd)
    service = service_rlxd.service_of(found)
    if found is None or (not service.get("wanted") and service.get("pid") is None):
        return None
    return {"rlxd_pid": found.get("pid"), "service": service}


def start_service(
    *, timeout: float = START_WAIT_SECONDS, argv: Sequence[str] | None = None
) -> instances.Instance:
    """Start the service in the background, unless one runs; the running one either way.

    ``rlx service run`` in a session of its own, so the terminal that started it can close,
    its output appended to ``service.log``. Waits at most ``timeout`` seconds for its record
    to be live, then :class:`ServiceError`, with what the log's end says.

    Every caller is a start someone asked for (``rlx service start``, the Doctor's and App
    settings' start, an install's, an update's, the home's move): a stop the person asked for
    ends here (:func:`mark_stopped_by_you`), and so does what asq's last start met
    (:func:`last_start_why`). asq's start never comes here while a stop holds."""
    if sys.platform == "win32":
        raise ServiceError(NOT_HERE)
    global _last_start
    forget_the_stop()
    _last_start = None  # asq's last start's why is past once another start is asked for
    already = running_service()
    if already is not None:
        return already
    # Set to start at login (S2, #33): the OS starts it from its login item, so the service that
    # holds the lock is the one the OS keeps alive, not a copy it does not know. Started here
    # when the OS will not (no item, or one turned off), or did not within ``timeout``. Where
    # rlxd is installed, the item's `rlx service run --at-login` hands over to rlxd (#19).
    from aisquare.services import service_login, service_rlxd

    if service_login.start_through_the_os():
        found = service_login.wait_for(running_service, timeout)
        if found is not None:
            return found
        _log.warning("the OS did not start the %s in %.0f s; starting it here", SERVICE, timeout)
    rlxd = service_rlxd.find()
    if rlxd is not None:
        # rlxd runs it (#19, SP1): the install's own rlx, whatever ``argv`` names, as rlxd runs
        # the rlx installed beside it, the new install's after an upgrade.
        return _start_under_rlxd(rlxd, timeout)
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    command = list(argv) if argv is not None else selfcli.argv_for(["service", "run"])
    with open(log, "ab") as out:
        said_from = out.tell()  # what the log held before: an earlier run's lines, not this one's
        child = _spawn_service(command, out)
    # Reaped once it ends, so that a caller that lives on (a TUI's restart) leaves no zombie,
    # which reads as alive to :func:`stop`'s wait; a CLI caller exits first and hands it on.
    reaper = threading.Thread(target=child.wait, name="rlx-service-reaper", daemon=True)
    reaper.start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = running_service()
        if found is not None:
            return found
        if child.poll() is not None:
            raise ServiceError(f"{NOT_STARTED}: {_its_reason(_log_tail(log, since=said_from))}")
        time.sleep(0.1)
    said = _its_reason(_log_tail(log, since=said_from))
    raise ServiceError(f"{NOT_STARTED} within {timeout:.0f} s (pid {child.pid}): {said}")


def _start_under_rlxd(rlxd: Any, timeout: float) -> instances.Instance:
    """``rlxd serve --detach --service`` (rlxd started with the service, or the running one
    asked to run it), then the service's record waited for, ``timeout`` seconds."""
    from aisquare.services import service_login, service_rlxd

    try:
        service_rlxd.start(rlxd)
    except service_rlxd.RlxdRefused as exc:
        raise ServiceError(f"{NOT_STARTED}: rlxd said {exc}") from exc
    found = service_login.wait_for(running_service, timeout)
    if found is not None:
        return found
    error = service_rlxd.service_of(service_rlxd.status(rlxd)).get("error")
    why = error.get("message") if isinstance(error, dict) else None
    said = why or "rlxd runs it, and it has not said it runs yet"
    raise ServiceError(f"{NOT_STARTED} within {timeout:.0f} s: {said}")


def _its_reason(tail: str) -> str:
    """A failed child's log end with its own failure line (``rlx service run``'s ``✗ not
    started: <why>``) said as the why alone: the start's words say it did not start already
    ("did not start: ✗ not started: …", the tester's NIT 1, seq 8825)."""
    return " / ".join(
        line.removeprefix("✗ ").removeprefix("not started: ") for line in tail.split(" / ")
    )


def not_started(why: str, *, again: bool = False) -> str:
    """A failed start, said once: ``why`` as it is when it says so already (a start's own
    :class:`ServiceError`, :data:`NOT_STARTED`), else after those words (:data:`NOT_HERE`, a
    stand-in's reason). ``again`` for one stopped to be started again (an upgrade, the home's
    move): "did not start again", and the rest of ``why``."""
    said = why if why.startswith(NOT_STARTED) else f"{NOT_STARTED}: {why}"
    return f"{NOT_STARTED} again{said.removeprefix(NOT_STARTED)}" if again else said


def _spawn_service(command: Sequence[str], out: IO[bytes]) -> subprocess.Popen[bytes]:
    """The one place an rlx service process is started (``core.spawn.SEAMS``): ``command`` in
    a session of its own, so the terminal that started it can close, its output appended to
    ``out`` (``service.log``), and without any agent's tracing identity: a service started from
    an agent's pane hosts the home's work, not that agent's. The suite replaces this
    (``tests/conftest.py::no_real_service``): a real one outlives the test that started it."""
    from aisquare.core import spawn

    return subprocess.Popen(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
        env=spawn.untraced_env(),
    )


@dataclass(frozen=True)
class Stopped:
    """What :func:`stop_the_service` did."""

    ran: bool
    """Whether the service ran."""
    rlxd_runs: bool | None = None
    """Whether its rlxd runs on; ``None`` where the service was not rlxd's."""
    holds: str | None = None
    """What keeps rlxd running, in its words."""
    agents: tuple[str, ...] = ()
    """The agents and terminals that run on in it, named."""
    ended: tuple[str, ...] = ()
    """Those ended with it, named: never one that was not named first."""

    def to_json(self) -> dict[str, Any]:
        """``rlx service stop --json``: ``stopped``, as ever, and ``rlxd`` where the service was
        rlxd's."""
        said: dict[str, Any] = {"stopped": self.ran}
        if self.rlxd_runs is not None:
            said["rlxd"] = {
                "running": self.rlxd_runs,
                "holds": self.holds,
                "agents": list(self.agents),
                "ended": list(self.ended),
            }
        return said


class NotNamed(ServiceError):
    """A quit that found an agent in rlxd its question had not named: nothing was stopped."""

    def __init__(self, unnamed: Sequence[Any], live: Sequence[Any]) -> None:
        names = _phrase([one.name for one in unnamed])
        verb, them = ("runs", "it") if len(unnamed) == 1 else ("run", "them")
        super().__init__(
            f"not quit: {names} {verb} in {PRODUCT_NAME} too, which the question did not say. "
            f"Quit again to end {them} as well"
        )
        self.live = tuple(live)


def _phrase(names: Sequence[str]) -> str:
    """``names`` as one phrase: ``a``, ``a and b``, ``a, b and c``."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def stop_the_service(
    *,
    force: bool = False,
    named: Collection[str] | None = None,
    say: Callable[[str], None] | None = None,
    timeout: float = STOP_WAIT_SECONDS,
) -> Stopped:
    """``rlx service stop`` (#101): the service stopped, and the rlxd that ran it only if it then
    holds nothing (``stop_if_idle``). One that holds an agent of the fleet, or anything else,
    runs on, and what it holds is in the answer: no agent ends that nobody was told of.

    ``force`` ends rlxd with everything in it: each agent and terminal is told to ``say`` first,
    then ended by its id, and one that starts meanwhile is named and ended in its turn.
    ``named`` is a quit's (the tray's *Quit rlx*): the ids its question named. rlxd holding any
    other is :class:`NotNamed`, with nothing stopped; one that starts after that look is left
    running, and rlxd with it.

    :class:`ServiceError` when the service is still there after ``timeout`` seconds, or rlxd
    would not say; it is never killed."""
    from aisquare.services import service_rlxd

    rlxd = service_rlxd.find(service_rlxd.STOP_TIMEOUT_SECONDS)
    up = rlxd is not None and service_rlxd.status(rlxd) is not None
    under = rlxd is not None and up and service_rlxd.runs_it(rlxd)
    if rlxd is None or not (under or (force and up)):
        return Stopped(_stop_the_one_of_0102(timeout))
    try:
        if not force:
            service_rlxd.end_service(rlxd)
            holds = service_rlxd.stop_unless_held(rlxd)
            if holds is None:
                return Stopped(under, rlxd_runs=False)
            live = service_rlxd.live_in(rlxd)
            return Stopped(under, True, holds, tuple(one.name for one in live))
        live = service_rlxd.live_in(rlxd)
        unnamed = [one for one in live if named is not None and one.id not in named]
        if unnamed:
            raise NotNamed(unnamed, live)
        if under:
            service_rlxd.end_service(rlxd)
        ended: list[str] = []
        for _ in range(FORCED_ROUNDS):
            for one in live:
                if say is not None:
                    say(one.name)
                service_rlxd.end_terminal(rlxd, one)
                ended.append(one.name)
            holds = service_rlxd.stop_unless_held(rlxd, ptys_only=True)
            if holds is None:
                return Stopped(under, rlxd_runs=False, ended=tuple(ended))
            live = service_rlxd.live_in(rlxd)
            if named is not None:
                break  # it started after the look: never ended unnamed
        return Stopped(under, True, holds, tuple(one.name for one in live), tuple(ended))
    except service_rlxd.RlxdRefused as exc:
        raise ServiceError(f"the {SERVICE} could not be stopped: rlxd said {exc}") from exc


FORCED_ROUNDS = 5
"""How often a forced stop ends what started in rlxd since its last look."""


def stop_service(
    *, timeout: float = STOP_WAIT_SECONDS, rlxd: Literal["keep", "end"] = "end"
) -> bool:
    """Stop the running service as a quit request does: its parts wound down cleanly, its
    Remote's switch kept. Whether one ran. :class:`ServiceError` when it is still there after
    ``timeout`` seconds; it is never killed.

    What its rlxd does (#19, SP1) is the caller's (#101): ``keep`` stops the service alone, for
    an upgrade, whose own step stops rlxd once it has asked what runs in it; ``end`` stops rlxd
    with it (``rlxd stop``), for the uninstall and the home's move, which refuse while an agent
    runs. A person's stop is :func:`stop_the_service`. One of 0.10.2, started without rlxd, is
    stopped by a quit request, as before."""
    from aisquare.services import service_rlxd

    found = service_rlxd.find(service_rlxd.STOP_TIMEOUT_SECONDS)
    if found is not None and service_rlxd.runs_it(found):
        try:
            if rlxd == "keep":
                service_rlxd.end_service(found)
            else:
                service_rlxd.stop(found)
        except service_rlxd.RlxdRefused as exc:
            raise ServiceError(f"the {SERVICE} could not be stopped: rlxd said {exc}") from exc
        return True
    return _stop_the_one_of_0102(timeout)


def _stop_the_one_of_0102(timeout: float) -> bool:
    """A service started without rlxd, stopped by a quit request: whether one ran."""
    service = running_service()
    if service is None:
        return False
    me = instances.this_instance() or instances.describe_this_process()
    try:
        instances.request_quit(service, by=me)
    except OSError as exc:
        raise ServiceError(f"the {SERVICE} could not be asked to stop: {exc}") from exc
    if not instances.wait_gone(service, timeout):
        raise ServiceError(
            f"the {SERVICE} (pid {service.pid}) did not stop within {timeout:.0f} s; it may "
            "still be finishing Remote's writes"
        )
    return True


def restart_service(*, timeout: float = STOP_WAIT_SECONDS) -> instances.Instance:
    """The service stopped, if it runs, and started again, as the rlx now installed. One rlxd
    runs is started again in the same rlxd (``service.restart``, #101), which goes on with every
    agent in it."""
    from aisquare.services import service_login, service_rlxd

    rlxd = service_rlxd.find(service_rlxd.STOP_TIMEOUT_SECONDS)
    if rlxd is None or not service_rlxd.runs_it(rlxd):
        stop_service(timeout=timeout)
        return start_service()
    global _last_start
    forget_the_stop()
    _last_start = None
    before = running_service()
    try:
        service_rlxd.restart_in(rlxd)
    except service_rlxd.RlxdRefused as exc:
        raise ServiceError(f"the {SERVICE} was not restarted: rlxd said {exc}") from exc

    def another() -> instances.Instance | None:
        now = running_service()
        return now if now is not None and (before is None or now.id != before.id) else None

    found = service_login.wait_for(another, START_WAIT_SECONDS)
    if found is not None:
        return found
    error = service_rlxd.service_of(service_rlxd.status(rlxd)).get("error")
    why = error.get("message") if isinstance(error, dict) else None
    said = why or "rlxd runs it, and it has not said it runs yet"
    raise ServiceError(f"{NOT_STARTED} within {START_WAIT_SECONDS:.0f} s: {said}")


def start_as_set(*, ran: bool) -> str | None:
    """The service after an install or an update's refresh (SV1): started when it ran before
    (``ran``), or when it starts at login (``service_login.starts_at_login``), as the next
    login would start it, so the tray shows now and not only from that login; or when it is on
    by default with no item yet (``service_login.on_by_default``, SV2), started directly, as
    asq's start would. ``None`` when none: a service the person turned off stays off. One that
    runs already is left as it is. Started as :func:`start_service` starts it, through the OS
    where its login item is set up. What to say of it."""
    from aisquare.services import service_login

    by_default = False
    if not ran and not service_login.starts_at_login():
        if not service_login.on_by_default():
            return None
        by_default = True
    before = running_service()
    try:
        service = start_service()
    except ServiceError as exc:
        return not_started(str(exc))
    if before is not None:
        return f"the {SERVICE} runs (pid {service.pid})"
    if ran:
        return f"the {SERVICE} runs again (pid {service.pid})"
    return f"the {SERVICE} runs now (pid {service.pid}), {why_it_runs_now(by_default)}"


def why_it_runs_now(by_default: bool) -> str:
    """Why a service that did not run was started (:func:`start_as_set`, an update's, the home's
    move's), in a start's line."""
    return "as it is on by default" if by_default else "as it starts at login"


@dataclass(frozen=True)
class AtStart:
    """What asq's start did about the service (:func:`start_when_meant`)."""

    started: bool = False
    """This start started it."""
    why_not: str | None = None
    """It is meant to run and does not: why, in a start's words (:func:`not_started`)."""


def start_when_meant() -> AtStart:
    """asq's start (SV2): the service started when it is meant to run
    (``service_login.meant_to_run``), none runs, and the person did not stop it
    (:func:`stopped_by_you`), as :func:`start_service` starts it: through the OS where its login
    item is set up, which loads one launchd has not loaded yet, else directly. On the default
    home with no item yet, the item is set up first, as the installers set it up
    (``service_login.register_by_default``), so the service is launchd's, and comes back after a
    reboot. Quiet: what it did is for the Doctor's service row (:func:`last_start_why`), never a
    toast or a need (rlx healing itself is no need).

    Not tried beside an rlx of another release (:func:`held_back`), which the start would be
    refused beside after waiting for the OS. Only through the OS from an SSH login, as a copy
    started directly there would hold the home's one service in a session whose login Keychain
    does not answer and whose menu bar is not the Mac's; and from a checkout, a development venv
    or uvx's cache (``service_login.not_an_install``), whose code must never become the home's
    service. Never raises."""
    global _last_start
    outcome = _start_when_meant()
    _last_start = outcome
    return outcome


_last_start: AtStart | None = None
"""What this process's last :func:`start_when_meant` did."""


def last_start_why() -> str | None:
    """Why asq's last start did not start the service, in a start's words: for the Doctor's
    service row, which recomputes what holds it back but not what a start met (its log's end, a
    failed bootstrap). ``None`` before any, and after one that started it or had nothing to do."""
    last = _last_start
    return None if last is None else last.why_not


def _start_when_meant() -> AtStart:
    from aisquare.services import service_login

    try:
        if sys.platform == "win32" or running_service() is not None:
            return AtStart()
        if stopped_by_you() or not service_login.meant_to_run():
            return AtStart()
        if (held := held_back()) is not None:
            return AtStart(why_not=not_started(held.removeprefix("not started: ")))
        not_an_install = service_login.not_an_install()
        if not_an_install is not None or keychain_out_of_reach():
            if service_login.start_through_the_os():
                found = service_login.wait_for(running_service, START_WAIT_SECONDS)
                if found is not None:
                    return AtStart(started=True)
            if not_an_install is None:
                return AtStart(why_not=not_started(FROM_AN_SSH_LOGIN))
            item = service_login.starts_at_login()
            return AtStart(why_not=not_started(_not_an_install(not_an_install, item=item)))
        if service_login.on_by_default():
            service_login.register_by_default()  # its item, then launchd starts it
        start_service()
    except Exception as exc:  # a start that failed is the Doctor's to say, never a crash
        with contextlib.suppress(Exception):
            if running_service() is not None:  # another asq's start won the race
                return AtStart()
        return AtStart(why_not=not_started(str(exc) or type(exc).__name__))
    return AtStart(started=True)


def _not_an_install(how: str, *, item: bool) -> str:
    """Why asq's start left the service to the OS, which did not start it: this rlx is ``how``
    (a checkout, a development venv, uvx's cache), whose code never becomes the home's service;
    with its login item set up (``item``) the OS did not start it from there, else none is."""
    lead = f"this rlx is {how}, which starts the home's service only through its login item"
    if item:
        return f"{lead}, and the OS did not start it from there; an installed rlx starts it"
    return f"{lead}, and none is set up; an installed rlx sets one up and starts it"


def after_an_install() -> str | None:
    """The installers' step (``rlx service install --if-undecided``, SV1), run by the install
    they just put in place: a service that runs another release, whose code the installer
    replaced under it, started again on this one; one that does not run started when it
    starts at login (:func:`start_as_set`). ``None`` when nothing was to do. What to say of
    it: a stop that failed leaves the old release running, and a start that failed after the
    stop leaves none, each said so (review of #788, m2)."""
    from aisquare.core.version import __version__

    running = running_service()
    if running is None or running.version == __version__:
        return start_as_set(ran=running is not None)
    try:
        # One rlxd runs is started again in it, and no agent in it ends (#101).
        service = restart_service()
    except ServiceError as exc:
        if running_service() is not None:
            return f"the {SERVICE} still runs {release_name(running.version)}: {exc}"
        return (
            f"nothing runs now: the {SERVICE} of {release_name(running.version)} stopped, then "
            f"{not_started(str(exc))}"
        )
    return f"the {SERVICE} runs again (pid {service.pid}), on {release_name(service.version)}"


def _log_tail(path: Path, lines: int = 3, *, since: int = 0) -> str:
    """The last ``lines`` of ``path`` from byte ``since`` on: what one run wrote, not the lines
    an earlier run left above it, which a failed start quoted before its own reason (#1743)."""
    try:
        with path.open("rb") as log:
            log.seek(since)
            text = log.read().decode("utf-8", errors="replace")
    except OSError:
        return "its log cannot be read"
    tail = text.strip().splitlines()[-lines:]
    return " / ".join(tail) if tail else "it wrote nothing in its log"


class _ServiceLog(logging.handlers.RotatingFileHandler):
    """``service.log``, rolled over at :data:`LOG_BYTES` with one old file kept, and this
    process's fd 1 and 2 moved with it while they are that file. :func:`start_service` hands the
    service its log as stdout and stderr: what is written there (uvicorn's own lines, a
    traceback) went on into the rolled-over file, and after a second roll into an unlinked
    one, growing with no bound (#1842)."""

    def __init__(self, path: Path, *, follow: tuple[int, ...]) -> None:
        super().__init__(path, maxBytes=LOG_BYTES, backupCount=1, encoding="utf-8")
        self._follow = follow
        self.unrollable: str | None = None
        """Why the last rollover failed: the log goes on in the file it has, unrolled, until the
        service starts again (a log folder it cannot write, #1889)."""
        self._point_fds()

    def doRollover(self) -> None:
        """Roll over; or, when the folder will not take the rename (``0o500``), keep logging
        to the file it had and say so once. The failure ended the service, its stream closed
        by the failed roll (review of #32, #1889): under S2's KeepAlive, a crash loop."""
        try:
            super().doRollover()
        except OSError as exc:
            self.unrollable = str(exc)
            if self.stream is None:  # the failed roll closed it first
                with contextlib.suppress(OSError):
                    self.stream = self._open()
            stream = self.stream
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.write(
                        f"service.log could not be rolled over ({exc}): it grows on until the "
                        f"{SERVICE} starts again\n"
                    )
                    stream.flush()
        self._point_fds()

    def shouldRollover(self, record: logging.LogRecord) -> int:
        if self.unrollable is not None:
            return 0
        return super().shouldRollover(record)

    def _point_fds(self) -> None:
        stream = self.stream
        if not self._follow or stream is None:
            return
        for pending in (sys.stdout, sys.stderr):  # what they hold goes where it was written
            with contextlib.suppress(Exception):
                pending.flush()
        for fd in self._follow:
            os.dup2(stream.fileno(), fd)

    def roll_if_due(self) -> None:
        """Roll over once the file is :data:`LOG_BYTES` long, whoever wrote it: lines on fd 1
        and 2 pass no handler, which looks at the size only as it writes a record."""
        if self.unrollable is not None:
            return
        try:
            due = Path(self.baseFilename).stat().st_size >= LOG_BYTES
        except OSError:
            return
        if due:
            with self.lock or contextlib.nullcontext():
                self.doRollover()


_service_log: _ServiceLog | None = None


def roll_log_if_due() -> None:
    """:meth:`_ServiceLog.roll_if_due` for this process's ``service.log``, when it has one."""
    handler = _service_log
    if handler is not None:
        handler.roll_if_due()


def _is_the_file(fd: int, path: Path) -> bool:
    try:
        return os.path.samestat(os.fstat(fd), path.stat())
    except OSError:
        return False


def log_to_file() -> None:
    """Send this process's log lines to ``service.log`` (``rlx service run``'s), each with its
    time; INFO and up. Its fd 1 and 2, when :func:`start_service` made them that file, follow
    each rollover; on a terminal (a ``run`` in the foreground) they stay there."""
    global _service_log
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    log.touch(exist_ok=True)
    follow = tuple(fd for fd in (1, 2) if _is_the_file(fd, log))
    handler = _ServiceLog(log, follow=follow)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    _service_log = handler
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)


__all__ = [
    "KEYCHAIN_OUT_OF_REACH",
    "KIND",
    "NOT_HERE",
    "SWEEP_COMMAND",
    "Hosting",
    "NudgePart",
    "Part",
    "PartHealth",
    "RemotePart",
    "ServiceError",
    "ServiceHost",
    "ServiceRemote",
    "ServiceStatus",
    "ShipPart",
    "SweepPart",
    "UsagePart",
    "after_an_install",
    "default_parts",
    "hosting",
    "keychain_out_of_reach",
    "read_status",
    "restart_service",
    "roll_log_if_due",
    "run_service",
    "running_service",
    "service_status",
    "start_as_set",
    "start_service",
    "stop_service",
    "why_it_runs_now",
]
