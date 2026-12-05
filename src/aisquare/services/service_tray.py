"""The rlx service's tray part (#34): the tray icon in a process of its own, kept running.

The service imports this, and nothing of the tray itself: ``services.tray``, its backends and
their libraries (pyobjc, jeepney) load in ``rlx service tray``, the child this part starts,
never in the service, the CLI or a hook (``tests/test_tray_imports.py``). An AppKit in the
service would take it past its idle budget (docs/service.md), and a tray's crash would take
Remote and the handovers with it.

The part, every :data:`TRAY_SECONDS`:

- starts the child when the tray is wanted (``[tray] enabled``, an OS with a tray in this
  release, the ``tray`` extra installed, a session with a place for an icon) and none runs;
- says, in the child's health, which agents run, for the menu's line and *Quit rlx*'s
  question: the one count upgrade and uninstall act on (``lifecycle.running_fleet``);
- starts it again after a crash, but starts it at most :data:`TRAY_TRIES` times per service
  start, the first start included; and never again after an exit that means there is no tray
  here (``tray.NO_TRAY_EXITS``), but for Linux's *no place for an icon*, which a login may
  still bring (below);
- follows App settings' switch: off, it stops the child, and a tick once it is on again
  starts one. The icon, its colour and the terminal the child follows itself, at once, with no
  restart (``services.tray``, #93): stopping it and starting another took up to half a minute,
  and the icon left the menu bar and came back elsewhere in it;
- stops it with the service.

On Linux the desktop is read as it is now, never as the service was started (SV3, the owner's
Fedora KDE). systemd starts the service with this user's manager, at login before the desktop
puts its display and session bus there, or at boot with lingering, so the service's own
environment never has them. :func:`session_env` reads them from systemd's user manager, only
once logind or a display socket says this user has a desktop (a server with none starts no
process for it), and the child gets them, and so does the terminal it opens. Until a desktop
shows, the part looks every :data:`LOOK_SECONDS`.

A StatusNotifierWatcher may come up after the child does, at a login: the child waits for it
(``tray_linux``, :data:`HOST_WAIT_SECONDS`), and its *no place for an icon* exit is tried again
after each of :data:`NO_HOST_WAITS`, then every :data:`NO_HOST_EVERY`, each try first asking
the bus with one ``busctl`` call (``service_login.bus_name_owned``), so GNOME without the
AppIndicator extension pays almost nothing.
"""

from __future__ import annotations

import contextlib
import importlib.util
import logging
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from aisquare.core import selfcli
from aisquare.core.version import PRODUCT_NAME

if TYPE_CHECKING:
    from aisquare.services.service_host import PartHealth

_log = logging.getLogger(__name__)

TRAY_MODULE = "aisquare.services.tray_process"
"""What the child runs, ``python -m`` (``tray.main``): not the CLI, which imports every
command (about 68 MB measured, against about 27 MB for this before the OS's half)."""
TRAY_SECONDS = 30.0
"""How often the part looks at its child and the agents: two wakeups a minute."""
TRAY_FIRST_SECONDS = 2.0
"""The child's start after the service's: Remote and the usage reads first."""
TRAY_TRIES = 5
"""How many times the part starts the tray per service start, the first start included: at the
fifth crash it says so (``error``) and leaves it, until the service starts again."""
STOP_WAIT_SECONDS = 3.0
AGENTS_KEPT = 20
"""Agents' names the status holds for the menu, which names three and counts the rest."""

EXTRA_MODULES = {"darwin": "objc", "linux": "jeepney"}
"""The module whose presence says the ``tray`` extra is installed, by OS: looked for, never
imported (``importlib.util.find_spec``)."""
EXIT_NO_EXTRA = 3
"""``rlx service tray``'s exit when the ``tray`` extra is not installed."""
EXIT_NO_HOST = 4
"""... when there is no place for an icon here: no menu bar in this session (macOS over SSH),
or no StatusNotifierItem host on the session bus (GNOME without the AppIndicator extension)."""
EXIT_NOT_HERE = 5
"""... on an OS with no tray in this release (Windows, native or WSL: 0.10.3's)."""
NO_TRAY_EXITS = {
    EXIT_NO_EXTRA: f"the tray needs {PRODUCT_NAME}'s tray extra, which is not installed",
    EXIT_NO_HOST: "this session has no place for a tray icon",
    EXIT_NOT_HERE: "no tray on this OS in this release",
}
"""What each exit that means *no tray here* says: the part never starts the tray again after
one of them, until the service starts again itself, but for :data:`EXIT_NO_HOST` on Linux
(:data:`NO_HOST_WAITS`). Here, not in ``services.tray``, which the service never imports
(tests/test_tray_imports.py)."""
NO_DESKTOP = "no desktop session here"
NO_BUS = "no session bus here"
GNOME_NO_HOST = "GNOME shows one only with the AppIndicator extension"
"""Said after :data:`NO_TRAY_EXITS`' *no place for a tray icon* on GNOME, where a tray icon
needs that extension: its name in words, never a command (R13)."""

LOOK_SECONDS = 10.0
"""How often the part looks for a desktop on Linux while there is none, so the icon shows
within half a minute of a login that starts one after the service. Each look with no desktop
reads logind's file for this user and lists two folders; it starts no process."""
HOST_WAIT_SECONDS = 45.0
"""How long the Linux child waits for a StatusNotifierWatcher that is not on the bus as it
starts (a login's race: the panel comes up after the desktop's display), before it exits
:data:`EXIT_NO_HOST`."""
NO_HOST_WAITS = (10.0, 30.0, 60.0, 120.0)
"""After Linux's :data:`EXIT_NO_HOST`, the waits before each next try, while a session may
still bring a watcher up; then every :data:`NO_HOST_EVERY`."""
NO_HOST_EVERY = 300.0
WATCHER_NAME = "org.kde.StatusNotifierWatcher"
"""The bus name of the tray host's watcher (``tray_linux.WATCHER``), which the part asks for
by ``busctl`` before a try, so it starts no child for a session with none."""
SESSION_VARS: tuple[str, ...] = (
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    "XDG_SESSION_DESKTOP",
    "DESKTOP_SESSION",
    "KDE_FULL_SESSION",
)
"""What the Linux tray, and the terminal its *Open rlx* starts, take of the desktop session:
its display, its session bus, and which desktop it is (the person's terminal is found by it,
``core.terminal_app``)."""
X11_SOCKETS = Path("/tmp/.X11-unix")
LOGIND_USERS = Path("/run/systemd/users")
"""logind's file per user (what ``sd_uid_get_display`` reads): ``DISPLAY=`` names the user's
graphical session while there is one."""


def why_no_tray(
    *,
    platform: str = sys.platform,
    enabled: bool | None = None,
    env: Mapping[str, str] | None = None,
    remote_session: Callable[[], bool] | None = None,
    has_module: Callable[[str], bool] | None = None,
) -> str | None:
    """Why the service shows no tray, or ``None`` when it does: checked before any process
    is started for it, so a server with no desktop pays nothing. ``env``: this process's
    environment, the default. On Linux the desktop is asked first, by what costs no process
    and no read of App settings' file (:func:`desktop_here`), then the session as it is now
    (:func:`session_env`), which the tray would run in."""
    own = os.environ if env is None else env
    linux = platform.startswith("linux") and not _in_wsl(own)
    if linux and not (_has_display(own) or desktop_here(own)):
        return NO_DESKTOP
    if enabled is None:
        enabled = _enabled()
    if not enabled:
        return "off in App settings"
    if platform == "darwin":
        out_of_reach = remote_session or _remote_session
        if out_of_reach():
            return "the menu bar is in the Mac's login session; this service was started over SSH"
    elif linux:
        session = session_env(own, platform=platform)
        if not _has_display(session):
            return NO_DESKTOP
        if not session.get("DBUS_SESSION_BUS_ADDRESS"):
            return NO_BUS
    else:
        return NO_TRAY_EXITS[EXIT_NOT_HERE]
    module = EXTRA_MODULES["darwin" if platform == "darwin" else "linux"]
    found = has_module or _has_module
    if not found(module):
        return NO_TRAY_EXITS[EXIT_NO_EXTRA]
    return None


def _in_wsl(env: Mapping[str, str]) -> bool:
    from aisquare.core.clipboard import in_wsl

    return in_wsl(env)


def _has_display(env: Mapping[str, str]) -> bool:
    return bool(env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"))


def session_env(
    environ: Mapping[str, str] | None = None,
    *,
    platform: str = sys.platform,
    manager: Callable[[], dict[str, str] | None] | None = None,
) -> dict[str, str]:
    """The environment the tray runs in: this process's (``environ``), and on Linux the desktop
    session's as it is now (SV3). A service systemd started before the desktop has no display
    in its own environment. Once this user has one (:func:`desktop_here`), the session's
    variables (:data:`SESSION_VARS`) come from systemd's user manager (``manager``,
    ``service_login.manager_environment``), where KDE Plasma and GNOME put them as they
    start; from a desktop that puts none there, the display its socket names. A session bus
    named by nothing but its socket (``$XDG_RUNTIME_DIR/bus``, systemd's user bus) is named,
    as the child's D-Bus library reads only ``DBUS_SESSION_BUS_ADDRESS``."""
    found = dict(os.environ if environ is None else environ)
    if not platform.startswith("linux") or _in_wsl(found):
        return found
    if not _has_display(found) and desktop_here(found):
        read = manager or _manager_environment
        now = read() or {}
        if _has_display(now):
            found.update({name: now[name] for name in SESSION_VARS if now.get(name)})
        else:
            found.update(display_sockets(found))
    if not found.get("DBUS_SESSION_BUS_ADDRESS"):
        runtime = found.get("XDG_RUNTIME_DIR")
        if runtime and os.path.exists(os.path.join(runtime, "bus")):
            found["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + os.path.join(runtime, "bus")
    return found


def desktop_here(env: Mapping[str, str], *, uid: int | None = None) -> bool:
    """Whether this user has a desktop now, by what costs no process: logind's file for the
    user names a graphical session (``DISPLAY=``), or a display socket of theirs is there
    (:func:`display_sockets`). A greeter's display is another user's, so it is none."""
    me = my_uid() if uid is None else uid
    with contextlib.suppress(OSError, UnicodeDecodeError):
        text = (LOGIND_USERS / str(me)).read_text(encoding="utf-8")
        if any(line.startswith("DISPLAY=") and line[8:].strip() for line in text.splitlines()):
            return True
    return bool(display_sockets(env, uid=me))


def my_uid() -> int:
    """This process's user id; ``-1`` on Windows, which has none (and no Linux desktop)."""
    if sys.platform == "win32":
        return -1
    return os.getuid()


def display_sockets(env: Mapping[str, str], *, uid: int | None = None) -> dict[str, str]:
    """The display this user's own sockets name: a Wayland compositor's in ``$XDG_RUNTIME_DIR``
    (``wayland-0``), else an X server's in ``/tmp/.X11-unix`` that this user runs (``X0`` is
    ``:0``); the lowest of each. ``{}`` for none."""
    me = my_uid() if uid is None else uid
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        with contextlib.suppress(OSError):
            names = sorted(
                entry.name
                for entry in os.scandir(runtime)
                if entry.name.startswith("wayland-") and not entry.name.endswith(".lock")
            )
            if names:
                return {"WAYLAND_DISPLAY": names[0]}
    with contextlib.suppress(OSError):
        numbers = sorted(
            int(entry.name[1:])
            for entry in os.scandir(X11_SOCKETS)
            if entry.name[1:].isdigit() and entry.stat(follow_symlinks=False).st_uid == me
        )
        if numbers:
            return {"DISPLAY": f":{numbers[0]}"}
    return {}


def _manager_environment() -> dict[str, str] | None:
    from aisquare.services import service_login

    if not service_login._systemd_runs():
        return None
    return service_login.manager_environment()


def _host_here(env: Mapping[str, str]) -> bool | None:
    """Whether a StatusNotifierWatcher is on the session bus ``env`` names: ``None`` when it
    cannot be told without starting the tray (no ``busctl``)."""
    from aisquare.services import service_login

    address = env.get("DBUS_SESSION_BUS_ADDRESS")
    if not address:
        return None
    return service_login.bus_name_owned(address, WATCHER_NAME)


def no_host_words(env: Mapping[str, str]) -> str:
    """Why there is no icon after Linux's :data:`EXIT_NO_HOST`, naming GNOME's extension on
    GNOME."""
    said = NO_TRAY_EXITS[EXIT_NO_HOST]
    if "GNOME" in env.get("XDG_CURRENT_DESKTOP", "").upper().split(":"):
        return f"{said}: {GNOME_NO_HOST}"
    return said


def icon_words(parts: Mapping[str, object] | None, *, platform: str = sys.platform) -> str:
    """Whether the running service's icon is up, in plain words, from its status's tray part
    (``status.json``): what the Doctor's service row says of it (SV3's rule 5, shared with
    SV2). Why not is the part's own detail: no desktop, no place for an icon (naming GNOME's
    extension there), the tray extra missing, off in App settings, started over SSH. Never a
    need: no bell, no needs-you item (the owner's relax principle)."""
    icon = "menu bar icon" if platform == "darwin" else "tray icon"
    tray = (parts or {}).get("tray")
    detail = tray.get("detail") if isinstance(tray, Mapping) else None
    if isinstance(tray, Mapping) and tray.get("state") == "ok":
        return f"its {icon} shows"
    if not isinstance(detail, str) or not detail or detail == "not started":
        return f"its {icon} has not said how it is yet"
    return f"no {icon}: {detail}"


def _enabled() -> bool:
    return tray_settings()[0]


def tray_settings() -> tuple[bool, str, str, str]:
    """``[tray]`` as the part starts the child with it: ``(enabled, icon, colour, terminal)``,
    the defaults for a config that will not load, as everything else reads one."""
    from aisquare.core.config import TraySettings, load_config

    try:
        settings = load_config().tray
    except Exception:
        settings = TraySettings()
    return settings.enabled, settings.icon, settings.colour, settings.terminal


def _remote_session() -> bool:
    from aisquare.core import login_session

    return login_session.remote_session() is True


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _detached(
    command: Sequence[str], env: Mapping[str, str] | None = None
) -> subprocess.Popen[bytes]:
    """The service's own way to start a worker (``service_host._detached``), in ``env``."""
    from aisquare.services import service_host

    return service_host._detached(command, env=env)


def _running_agents() -> list[str]:
    from aisquare.services import lifecycle

    live, _unlistened, _error = lifecycle.running_fleet()
    return list(live)


class TrayPart:
    """The tray, in its child (``rlx service tray``), kept running while it is wanted."""

    name = "tray"
    every = TRAY_SECONDS
    first = TRAY_FIRST_SECONDS

    def __init__(
        self,
        *,
        why_not: Callable[[], str | None] = why_no_tray,
        spawn: Callable[[Sequence[str], Mapping[str, str]], subprocess.Popen[bytes]] | None = None,
        agents: Callable[[], list[str]] = _running_agents,
        settings: Callable[[], tuple[bool, str, str, str]] = tray_settings,
        session: Callable[[], dict[str, str]] = session_env,
        host_here: Callable[[Mapping[str, str]], bool | None] = _host_here,
        platform: str = sys.platform,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._why_not = why_not
        self._spawn = spawn
        self._agents = agents
        self._settings = settings
        self._session = session
        self._host_here = host_here
        self._linux = platform.startswith("linux")
        self._clock = clock
        self.every = TRAY_SECONDS
        """How long until the next tick, as the host reads it after each (``ServiceHost``):
        :data:`LOOK_SECONDS` while Linux has no desktop, the wait for the next try while it
        has no tray host, else :data:`TRAY_SECONDS`."""
        self._child: subprocess.Popen[bytes] | None = None
        self._child_env: Mapping[str, str] = {}
        self._started_at = 0.0
        self._crashes = 0
        self._left: PartHealth | None = None
        """Why the part gave the tray up for this service run, as its health: ``off`` for an
        exit that means no tray here, ``error`` for too many crashes, for the rest of the
        run."""
        self._no_hosts = 0
        """Linux's no-host exits, and the looks that found no watcher, in a row."""
        self._next_try: float | None = None
        self._waiting: PartHealth | None = None
        """While Linux waits for a tray host: when the next try is, and what it says until."""

    def start_part(self) -> None:
        return None

    def tick_part(self) -> PartHealth:
        from aisquare.services.service_host import PartHealth

        if self._left is not None:
            return self._left
        self.every = TRAY_SECONDS
        now = self._clock()
        child = self._child
        if child is not None and child.poll() is not None:
            self._child = None
            code = child.returncode
            if code == EXIT_NO_HOST and self._linux:  # a login may still bring one: tried again
                return self._wait_for_a_host(self._child_env)
            if code in NO_TRAY_EXITS:
                self._left = PartHealth("off", NO_TRAY_EXITS[code])
                return self._left
            self._crashes += 1
            _log.warning("the tray stopped (exit %s), %s time(s)", code, self._crashes)
            if self._crashes >= TRAY_TRIES:
                gave_up = f"the tray stopped {self._crashes} times; it starts with the service"
                self._left = PartHealth("error", gave_up)
                return self._left
        if self._child is not None and not self._settings()[0]:
            self.stop_part()  # switched off in App settings: why_not says so, below
        if self._child is None:
            why = self._why_not()
            if why is not None:
                if why == NO_DESKTOP and self._linux:
                    self.every = LOOK_SECONDS  # a login after the service: seen within 10 s
                return PartHealth("off", why)
            session = self._session()
            if self._next_try is not None and self._waiting is not None:
                if now < self._next_try:
                    self.every = min(max(self._next_try - now, 1.0), TRAY_SECONDS)
                    return self._waiting
                if self._host_here(session) is False:  # asked of the bus, no child started
                    return self._wait_for_a_host(session)
            self._child, self._child_env, self._started_at = self._start(session), session, now
        elif self._no_hosts and now - self._started_at > HOST_WAIT_SECONDS + TRAY_SECONDS:
            # Past its own wait for a watcher, so it found one: a later no-host waits afresh.
            self._no_hosts, self._next_try, self._waiting = 0, None, None
        agents = self._listed()
        return PartHealth(
            "ok",
            f"the tray runs (pid {self._child.pid})",
            extra={"agents": agents[:AGENTS_KEPT], "agents_running": len(agents)},
        )

    def _wait_for_a_host(self, session: Mapping[str, str]) -> PartHealth:
        """No tray host on Linux's session bus: the next try after the next of
        :data:`NO_HOST_WAITS`, then every :data:`NO_HOST_EVERY`; what the part says until."""
        from aisquare.services.service_host import PartHealth

        self._no_hosts += 1
        bounded = self._no_hosts <= len(NO_HOST_WAITS)
        wait = NO_HOST_WAITS[self._no_hosts - 1] if bounded else NO_HOST_EVERY
        if self._no_hosts <= len(NO_HOST_WAITS) + 1:  # said while it tries often, then once
            _log.info("no tray host on the session bus yet; the tray tries again in %.0f s", wait)
        self._next_try = self._clock() + wait
        self._waiting = PartHealth("off", no_host_words(session))
        self.every = min(wait, TRAY_SECONDS)
        return self._waiting

    def _start(self, session: Mapping[str, str]) -> subprocess.Popen[bytes]:
        from aisquare.core import paths
        from aisquare.core.spawn import place_env_vars
        from aisquare.services import service_host

        _enabled, icon, colour, terminal = self._settings()
        args = ["--icon", icon, "--colour", colour, "--terminal", terminal]
        args += ["--status", str(service_host.status_path())]
        args += ["--folder", str(service_host.service_dir())]
        args += ["--config", str(paths.config_path())]  # which it follows, at once (#93)
        args += ["--service-pid", str(os.getpid())]  # the parent it ends with, passed (m2)
        # What Open rlx's .command carries of this service's environment: the tray loads no
        # adapter to read their names off (RB1 of 0.10.2).
        args += ["--carry", ",".join(place_env_vars())]
        spawn = self._spawn or _detached
        # In the session as it is now (SV3): the tray's bus, and the display of the terminal
        # its Open rlx starts, are the desktop's, never the service's from before it.
        return spawn(selfcli.argv_for(args, module=TRAY_MODULE), session)

    def _listed(self) -> list[str]:
        try:
            return self._agents()
        except Exception:  # the fleet unreadable: the menu says no names, the tray runs on
            _log.warning("the tray part could not list the running agents", exc_info=True)
            return []

    def stop_part(self) -> None:
        child, self._child = self._child, None
        if child is None or child.poll() is not None:
            return
        child.terminate()
        try:
            child.wait(STOP_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            child.kill()
