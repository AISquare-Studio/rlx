"""The Linux tray shows on the desktop as it is now, and after a login's race (SV3, the owner's
Fedora KDE: no rlx icon, and no way to tell whether the service ran).

systemd starts the service with the user's manager, before KDE Plasma puts its display and
session bus there (at login, or at boot with lingering), so the service's own environment never
had them, and the tray was "no desktop session here" for the service's whole life
(``service_tray.session_env``). A tray started before the panel's StatusNotifierWatcher exited
"no place for an icon", which the part never tried again (``TrayPart``, ``tray_linux``).

No real tray, bus, systemd or desktop: systemd's answers are the suite's stand-in for
``service_login._service_manager`` (``tests/conftest.py::LoginOs``), the bus is
``tests/test_tray_live.py``'s stand-in, its messages jeepney's own, and logind's folder and the X
sockets are the test's (``tests/conftest.py::no_real_tray``). The end-to-end run, a real systemd
user manager, Xvfb and a session bus with a stand-in watcher, is ``install.yml``'s
``linux-service-tray`` job (``tests/install/sni_watcher.py``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from jeepney import DBusAddress, HeaderFields, Message, MessageType, new_signal

from aisquare.core import paths
from aisquare.core.terminal_app import Found, detect
from aisquare.services import service_host, service_login, service_tray, tray_linux, tray_watch
from aisquare.services.service_tray import (
    EXIT_NO_EXTRA,
    EXIT_NO_HOST,
    HOST_WAIT_SECONDS,
    LOOK_SECONDS,
    NO_DESKTOP,
    NO_HOST_EVERY,
    NO_HOST_WAITS,
    NO_TRAY_EXITS,
    SHOWN_FILE,
    SHOWN_LOOK_SECONDS,
    SHOWN_LOOK_UNTIL,
    TRAY_SECONDS,
    WAITING_FOR_A_PLACE,
    TrayPart,
    session_env,
    why_no_tray,
)
from aisquare.services.tray import Tray
from tests.conftest import LoginOs
from tests.test_asq_names_no_command import GUARD as COMMAND_NAMED
from tests.test_terminal_app import KDEGLOBALS, fake
from tests.test_tray import Recorder, Spawner, _status
from tests.test_tray_live import Bus

KDE_SESSION = {
    "WAYLAND_DISPLAY": "wayland-0",
    "DISPLAY": ":1",
    "XAUTHORITY": "/run/user/1000/xauth_abc",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    "XDG_CURRENT_DESKTOP": "KDE",
    "XDG_SESSION_TYPE": "wayland",
    "KDE_FULL_SESSION": "true",
}
"""What KDE Plasma puts in systemd's user manager as it starts."""


def _logind_says_a_desktop(session: str = "2") -> None:
    folder = service_tray.LOGIND_USERS
    folder.mkdir(parents=True, exist_ok=True)
    (folder / str(service_tray.my_uid())).write_text(
        f"NAME=someone\nSTATE=active\nDISPLAY={session}\nSESSIONS=2 5\n", encoding="utf-8"
    )


def _never(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("not asked")


# --- (a) the session's environment, as systemd's user manager has it now ----------------------


def test_systemds_environment_is_read_as_it_gives_it_to_its_services(
    no_real_login_item: LoginOs,
) -> None:
    said = "HOME=/home/someone\n" + "".join(f"{k}={v}\n" for k, v in KDE_SESSION.items())
    said += "ODD=$'two\\nlines'\nQUOTED='a b'\n"
    # A home with a name outside ASCII: systemd writes its UTF-8 bytes escaped, or as they are.
    said += "XAUTHORITY=$'/home/j\\303\\270rn/.Xauthority'\nRAW=$'j\u00f8rn\\t\\x41\\''\n"
    no_real_login_item.reply("systemctl", "--user", "show-environment", said=said)
    found = service_login.manager_environment()
    assert found is not None
    assert {name: found[name] for name in KDE_SESSION if name != "XAUTHORITY"} == {
        name: value for name, value in KDE_SESSION.items() if name != "XAUTHORITY"
    }
    assert found["ODD"] == "two\nlines" and found["QUOTED"] == "a b", "read back as quoted"
    assert found["XAUTHORITY"] == "/home/j\u00f8rn/.Xauthority", "UTF-8, never byte by byte"
    assert found["RAW"] == "j\u00f8rn\tA'"
    assert ("systemctl", "--user", "show-environment") in no_real_login_item.calls
    no_real_login_item.reply("systemctl", "--user", "show-environment", code=1, said="no bus")
    assert service_login.manager_environment() is None


def test_a_service_started_before_the_desktop_takes_the_desktops_session_from_systemd(
    tmp_path: Path,
) -> None:
    """The owner's case: the service's own environment (systemd's at login, before Plasma) has
    no display. Once logind names a desktop, the session's variables come from systemd's user
    manager, and nothing else of it does."""
    _logind_says_a_desktop()
    own = {"PATH": "/usr/bin", "HOME": "/home/someone", "XDG_RUNTIME_DIR": str(tmp_path)}
    # What decides which code the tray runs stays the service's own (tester-stability's MINOR 1
    # on #874): another program on the path, a library preloaded, another Python's modules.
    runs_code = {
        "PATH": "/tmp/elsewhere/bin",
        "LD_PRELOAD": "/tmp/elsewhere/lib.so",
        "LD_LIBRARY_PATH": "/tmp/elsewhere/lib",
        "PYTHONPATH": "/tmp/elsewhere/py",
        "PYTHONHOME": "/tmp/elsewhere",
        "PYTHONSTARTUP": "/tmp/elsewhere/start.py",
    }
    manager = {**KDE_SESSION, **runs_code, "HOME": "/elsewhere", "SECRET_TOKEN": "x"}
    session = session_env(own, platform="linux", manager=lambda: manager)
    assert {name: session[name] for name in KDE_SESSION} == KDE_SESSION
    assert session["HOME"] == "/home/someone" and "SECRET_TOKEN" not in session
    assert session["PATH"] == "/usr/bin", "the rest is the service's own"
    assert not set(runs_code) - {"PATH"} & set(session), "none of them, where it had none"
    assert not set(runs_code) & set(service_tray.SESSION_VARS)


def test_with_no_desktop_nothing_is_asked_and_app_settings_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server with no desktop pays nothing: no systemd call, no read of config.toml, a folder
    listing at most. The part looks again in 10 s, so a login after the service shows within
    half a minute."""
    monkeypatch.setattr(service_tray, "_enabled", _never)
    monkeypatch.setattr(service_tray, "_manager_environment", _never)
    own = {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
    assert why_no_tray(platform="linux", env=own, has_module=_never) == NO_DESKTOP
    assert session_env(own, platform="linux", manager=_never) == own
    spawner = Spawner()
    part = _tray(spawner, why_not=lambda _session: NO_DESKTOP, platform="linux")
    health = part.tick_part()
    assert (health.state, health.detail) == ("off", NO_DESKTOP)
    assert part.every == LOOK_SECONDS and spawner.children == []
    mac = _tray(Spawner(), why_not=lambda _session: NO_DESKTOP, platform="darwin")
    mac.tick_part()
    assert mac.every == TRAY_SECONDS, "only Linux looks more often"


def test_a_desktop_that_tells_systemd_nothing_is_found_by_its_own_socket(tmp_path: Path) -> None:
    (tmp_path / "wayland-1").touch()
    (tmp_path / "wayland-0.lock").touch()
    own = {"XDG_RUNTIME_DIR": str(tmp_path)}
    session = session_env(own, platform="linux", manager=lambda: {"PATH": "/x"})
    assert session["WAYLAND_DISPLAY"] == "wayland-1", "the lock is no display"
    assert service_tray.desktop_here(own)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files have no owning user id")
def test_an_x_server_counts_only_when_this_user_runs_it() -> None:
    """A greeter's X server is another user's: no desktop of this user's, so nothing is read."""
    sockets = service_tray.X11_SOCKETS
    sockets.mkdir(parents=True)
    (sockets / "X0").touch()
    (sockets / "X11").touch()
    me = service_tray.my_uid()
    assert service_tray.display_sockets({}, uid=me) == {"DISPLAY": ":0"}
    assert service_tray.display_sockets({}, uid=me + 1) == {}
    assert not service_tray.desktop_here({}, uid=me + 1)


def test_the_session_bus_named_by_its_socket_alone_is_named_for_the_tray(tmp_path: Path) -> None:
    """jeepney reads DBUS_SESSION_BUS_ADDRESS alone: the service said yes to a runtime folder,
    and the tray it started could not find the bus, said no place for an icon, and was never
    started again."""
    own = {"DISPLAY": ":0", "XDG_RUNTIME_DIR": str(tmp_path)}
    assert why_no_tray(platform="linux", enabled=True, env=own, has_module=lambda _m: True) == (
        "no session bus here"
    )
    (tmp_path / "bus").touch()
    session = session_env(own, platform="linux", manager=_never)
    assert session["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={tmp_path / 'bus'}"
    assert why_no_tray(platform="linux", enabled=True, env=own, has_module=lambda _m: True) is None


def test_only_a_bus_of_local_sockets_is_passed_on_from_systemd(
    tmp_path: Path, no_real_login_item: LoginOs
) -> None:
    """NIT 5 of #874's review: a ``unixexec:`` address names a program for busctl to run."""
    _logind_says_a_desktop()
    (tmp_path / "bus").touch()
    own = {"XDG_RUNTIME_DIR": str(tmp_path)}
    manager = {**KDE_SESSION, "DBUS_SESSION_BUS_ADDRESS": "unixexec:path=/bin/sh,argv1=-c"}
    session = session_env(own, platform="linux", manager=lambda: manager)
    assert session["DBUS_SESSION_BUS_ADDRESS"] == f"unix:path={tmp_path / 'bus'}"
    mixed = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/b;unixexec:path=/bin/sh"}
    assert service_tray._host_here(mixed) is None
    assert no_real_login_item.calls == [], "busctl never handed it"
    assert service_tray.unix_bus("unix:path=/run/user/1000/bus;unix:abstract=/x")
    assert not service_tray.unix_bus("") and not service_tray.unix_bus("tcp:host=h,port=1")


def test_a_service_started_in_the_desktop_keeps_its_own_and_other_oses_are_untouched() -> None:
    _logind_says_a_desktop()  # a desktop is there: still, its own display is the one it reads
    own = {"WAYLAND_DISPLAY": "wayland-0", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/b"}
    assert session_env(own, platform="linux", manager=_never) == own
    bare = {"PATH": "/usr/bin"}
    assert session_env(bare, platform="darwin", manager=_never) == bare
    assert session_env({**bare, "WSL_DISTRO_NAME": "U"}, platform="linux", manager=_never) == {
        **bare,
        "WSL_DISTRO_NAME": "U",
    }


# --- (c) the tray, and what it opens, run in that session --------------------------------------


def test_the_tray_starts_in_the_session_as_it_is_now() -> None:
    session = {"PATH": "/usr/bin", **KDE_SESSION}
    spawner = Spawner()
    part = _tray(spawner, session=lambda: dict(session), platform="linux")
    assert part.tick_part().state == "ok"
    assert spawner.env == [session]


def test_the_services_worker_runs_in_the_environment_it_is_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``service_host._detached``: the tray's environment, minus any agent's tracing identity."""
    started: list[dict[str, str]] = []

    class Started:
        pid = 7

        def wait(self) -> int:
            return 0

    def popen(argv: Any, **kwargs: Any) -> Started:
        started.append(dict(kwargs["env"]))
        return Started()

    monkeypatch.setattr(subprocess, "Popen", popen)
    handed = {**KDE_SESSION, "AISQUARE_RUN_TRACE_ID": "run-1", "PATH": "/usr/bin"}
    service_host._detached(["true"], env=handed)
    assert started[0]["WAYLAND_DISPLAY"] == "wayland-0"
    assert "AISQUARE_RUN_TRACE_ID" not in started[0]
    service_host._detached(["true"])
    assert started[1].get("WAYLAND_DISPLAY") == os.environ.get("WAYLAND_DISPLAY"), "its own"


# --- (b) a login's race: the watcher after the tray ---------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _tray(spawner: Spawner, **kwargs: Any) -> TrayPart:
    return TrayPart(
        why_not=kwargs.pop("why_not", lambda _session: None),
        spawn=spawner,
        agents=kwargs.pop("agents", list),
        settings=kwargs.pop("settings", lambda: (True, "backslash", "default", "")),
        session=kwargs.pop("session", lambda: {"PATH": "/usr/bin", **KDE_SESSION}),
        host_here=kwargs.pop("host_here", lambda _env: None),
        shown=kwargs.pop("shown", lambda _pid: False),
        platform=kwargs.pop("platform", "linux"),
        clock=kwargs.pop("clock", Clock()),
    )


def _tick_until(part: TrayPart, clock: Clock, spawner: Spawner, children: int) -> float:
    """Tick as the service's host does, each after the part's ``every``: the seconds until it
    has started ``children`` trays. Never a busy loop: each wait is a second or more."""
    started = clock.now
    for _ in range(200):
        if len(spawner.children) >= children:
            return clock.now - started
        assert part.every >= 1.0, "never a busy loop"
        clock.now += part.every
        part.tick_part()
    raise AssertionError(f"{len(spawner.children)} trays, not {children}")


def test_no_place_for_an_icon_is_tried_again_on_its_waits_then_every_five_minutes() -> None:
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock)
    part.tick_part()
    waited: list[float] = []
    for _ in range(len(NO_HOST_WAITS) + 2):
        spawner.children[-1].returncode = EXIT_NO_HOST
        health = part.tick_part()
        assert (health.state, health.detail) == ("off", NO_TRAY_EXITS[EXIT_NO_HOST])
        waited.append(_tick_until(part, clock, spawner, len(spawner.children) + 1))
    assert waited == [*NO_HOST_WAITS, NO_HOST_EVERY, NO_HOST_EVERY]


def test_between_tries_the_bus_is_asked_and_no_tray_starts_until_a_watcher_is_there() -> None:
    """GNOME without the AppIndicator extension: one busctl call a try, no Python child."""
    clock, spawner = Clock(), Spawner()
    asked: list[Mapping[str, str]] = []
    there = {"watcher": False}

    def host_here(env: Mapping[str, str]) -> bool:
        asked.append(env)
        return there["watcher"]

    gnome = {"PATH": "/usr/bin", **KDE_SESSION, "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    part = _tray(spawner, clock=clock, host_here=host_here, session=lambda: dict(gnome))
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    health = part.tick_part()
    words = health.detail or ""
    assert words == (
        "this session has no place for a tray icon: GNOME shows one only with the AppIndicator "
        "extension"
    )
    assert not COMMAND_NAMED.search(words), "no command and no key in what the Doctor shows"
    for _ in range(len(NO_HOST_WAITS) + 3):
        clock.now += part.every
        part.tick_part()
    assert len(spawner.children) == 1, "the bus said no watcher: no tray started"
    assert asked and asked[0]["DBUS_SESSION_BUS_ADDRESS"] == KDE_SESSION["DBUS_SESSION_BUS_ADDRESS"]
    there["watcher"] = True  # the extension turned on
    _tick_until(part, clock, spawner, 2)
    assert part.tick_part().state == "ok"


def test_a_tray_whose_icon_showed_starts_the_waits_again_at_its_next_no_host() -> None:
    clock, spawner = Clock(), Spawner()
    up = {"shown": False}
    part = _tray(spawner, clock=clock, shown=lambda _pid: up["shown"])
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    part.tick_part()
    _tick_until(part, clock, spawner, 2)
    clock.now += HOST_WAIT_SECONDS + TRAY_SECONDS + 1  # a long run alone is not an icon
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    part.tick_part()
    assert _tick_until(part, clock, spawner, 3) == NO_HOST_WAITS[1], "never shown: waits go on"
    up["shown"] = True  # the watcher took its item
    assert part.tick_part().state == "ok"
    spawner.children[-1].returncode = EXIT_NO_HOST  # a later session, with none
    part.tick_part()
    assert _tick_until(part, clock, spawner, 4) == NO_HOST_WAITS[0]


def test_a_tray_alive_past_its_wait_then_with_no_host_takes_the_next_wait_not_the_first() -> None:
    """tester-stability's MINOR 2 on #874: a tray alive at a tick, past its own wait, then
    exits no place for an icon. Where busctl cannot answer, starting the waits afresh after
    any run would start a Python tray about every 55 s for the service's life; the waits start
    afresh only once the tray said its icon showed."""
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock, host_here=lambda _env: None)  # no busctl to ask
    part.tick_part()
    for _ in NO_HOST_WAITS:  # alive at a tick, then no host: its wait at every try
        clock.now += HOST_WAIT_SECONDS + TRAY_SECONDS + 1
        assert part.tick_part().state == "ok"
        spawner.children[-1].returncode = EXIT_NO_HOST
        part.tick_part()
        _tick_until(part, clock, spawner, len(spawner.children) + 1)
    clock.now += HOST_WAIT_SECONDS + TRAY_SECONDS + 1
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    part.tick_part()
    assert _tick_until(part, clock, spawner, len(spawner.children) + 1) == NO_HOST_EVERY


def test_a_try_due_within_a_second_waits_the_second_and_no_host_is_never_a_crash() -> None:
    """tester-stability's NIT 1: the wait before a try is a second at least, wherever the tick
    lands; a tray's no-host exits are no crashes, so one real crash after them is the first."""
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock)
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    part.tick_part()
    clock.now += NO_HOST_WAITS[0] - 0.25  # a tick that lands just before the try
    part.tick_part()
    assert part.every == 1.0 and len(spawner.children) == 1
    for _ in range(len(NO_HOST_WAITS) + 1):
        _tick_until(part, clock, spawner, len(spawner.children) + 1)
        spawner.children[-1].returncode = EXIT_NO_HOST
        part.tick_part()
    _tick_until(part, clock, spawner, len(spawner.children) + 1)
    spawner.children[-1].returncode = 1  # a crash, after six no-hosts
    health = part.tick_part()
    assert health.state == "ok", "the first crash: started again at once"
    assert len(spawner.children) == len(NO_HOST_WAITS) + 4


def test_switched_off_while_it_waits_it_says_so_and_switched_on_it_tries_at_once() -> None:
    clock, spawner = Clock(), Spawner()
    on = {"tray": True}
    part = _tray(
        spawner,
        clock=clock,
        settings=lambda: (on["tray"], "backslash", "default", ""),
        why_not=lambda _session: None if on["tray"] else "off in App settings",
    )
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    part.tick_part()
    on["tray"] = False
    clock.now += 1
    assert part.tick_part().detail == "off in App settings", "the switch, read during a wait"
    on["tray"] = True
    clock.now += 1
    assert part.tick_part().state == "ok" and len(spawner.children) == 2, "a new start, at once"


def _an_hour(part: TrayPart, clock: Clock, spawner: Spawner, login_os: LoginOs) -> dict[str, int]:
    """An hour of the service's ticks, each after the part's ``every``, and what the part
    started in it: each tray exits no place for an icon at the end of its own wait for a
    watcher, as on a desktop with no tray host."""
    calls, children, ticks = len(login_os.calls), len(spawner.children), 0
    started: dict[int, float] = {}
    end = clock.now + 3600
    while clock.now < end:
        for child in spawner.children:
            began = started.setdefault(id(child), clock.now)
            if child.returncode is None and clock.now - began >= HOST_WAIT_SECONDS:
                child.returncode = EXIT_NO_HOST
        part.tick_part()
        ticks += 1
        assert part.every >= 1.0, "never a busy loop"
        clock.now += part.every
    made = login_os.calls[calls:]
    return {
        "systemctl": sum(
            1 for call in made if call[:3] == ("systemctl", "--user", "show-environment")
        ),
        "busctl": sum(1 for call in made if call[:1] == ("busctl",)),
        "trays": len(spawner.children) - children,
        "other": sum(1 for call in made if call[:1] not in {("systemctl",), ("busctl",)}),
        "ticks": ticks,
    }


def _a_real_part(
    tmp_path: Path, login_os: LoginOs, monkeypatch: pytest.MonkeyPatch, *, extra: bool = True
) -> tuple[TrayPart, Clock, Spawner]:
    """The part as the service makes it on Linux, with the real :func:`why_no_tray`,
    :func:`session_env` and the bus's ``busctl`` look; systemd's answers are the suite's."""
    monkeypatch.setattr(service_login, "_systemd_runs", lambda: True)
    own = {"PATH": "/usr/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
    clock, spawner = Clock(), Spawner()

    def why_not(session: Any) -> str | None:
        return why_no_tray(
            platform="linux", enabled=True, env=own, has_module=lambda _m: extra, session=session
        )

    part = _tray(
        spawner,
        clock=clock,
        why_not=why_not,
        session=lambda: session_env(own, platform="linux"),
        host_here=service_tray._host_here,
    )
    return part, clock, spawner


def test_a_desktop_with_no_tray_host_costs_two_short_calls_a_try_and_nothing_between(
    tmp_path: Path, no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MAJOR 1 of #874's review: stock GNOME (no AppIndicator extension) has a desktop and no
    tray host for good. Each tick read systemd's manager twice before it looked at its wait:
    240 systemctl and 15 busctl calls an hour, forever. A try now reads the session once and
    asks the bus once, and nothing runs between tries: docs/service.md's 24 an hour."""
    _logind_says_a_desktop()
    (tmp_path / "bus").touch()
    gnome = {**KDE_SESSION, "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    gnome["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={tmp_path / 'bus'}"
    said = "".join(f"{name}={value}\n" for name, value in gnome.items())
    no_real_login_item.reply("systemctl", "--user", "show-environment", said=said)
    no_real_login_item.reply("busctl", said="b false\n")
    part, clock, spawner = _a_real_part(tmp_path, no_real_login_item, monkeypatch)
    first = _an_hour(part, clock, spawner, no_real_login_item)
    # The first tray, at once; its no-host after its 45 s wait; tries at 10, 30, 60 and 120 s
    # after, then every 5 minutes: 15 tries, each a systemctl and a busctl call.
    assert first["trays"] == 1 and first["busctl"] == 15 and first["systemctl"] == 16
    assert first["other"] == 0
    later = _an_hour(part, clock, spawner, no_real_login_item)
    assert later == {**later, "trays": 0, "systemctl": 12, "busctl": 12, "other": 0}
    health = part.tick_part()
    assert health.detail == "this session has no place for a tray icon: " + (
        service_tray.GNOME_NO_HOST
    )


def test_a_desktop_with_no_tray_extra_and_a_server_with_no_desktop_start_nothing(
    tmp_path: Path, no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The extra is looked for before the session is read: a desktop without it read systemd's
    manager every 30 s (120 calls an hour). With no desktop, nothing is read at all."""
    headless, clock, spawner = _a_real_part(tmp_path, no_real_login_item, monkeypatch)
    spent = _an_hour(headless, clock, spawner, no_real_login_item)
    assert (spent["systemctl"], spent["busctl"], spent["trays"], spent["other"]) == (0, 0, 0, 0)
    assert spent["ticks"] == 3600 / LOOK_SECONDS
    _logind_says_a_desktop()
    bare, clock, spawner = _a_real_part(tmp_path, no_real_login_item, monkeypatch, extra=False)
    spent = _an_hour(bare, clock, spawner, no_real_login_item)
    assert (spent["systemctl"], spent["busctl"], spent["trays"], spent["other"]) == (0, 0, 0, 0)
    assert bare.tick_part().detail == NO_TRAY_EXITS[EXIT_NO_EXTRA]


def test_a_desktop_whose_session_has_no_display_yet_is_tried_again_on_the_waits(
    tmp_path: Path, no_real_login_item: LoginOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """logind names a desktop, and systemd's manager and this user's sockets have no display
    yet (a desktop that never tells systemd, under an X server that is not this user's): the
    part reads the manager on the no-host waits, never every 10 s."""
    _logind_says_a_desktop()
    no_real_login_item.reply("systemctl", "--user", "show-environment", said="PATH=/usr/bin\n")
    part, clock, spawner = _a_real_part(tmp_path, no_real_login_item, monkeypatch)
    spent = _an_hour(part, clock, spawner, no_real_login_item)
    assert spent["systemctl"] == 16 and spent["trays"] == 0 and spent["busctl"] == 0
    assert part.tick_part().detail == NO_DESKTOP


def test_on_macos_no_place_for_an_icon_is_still_left_for_the_run() -> None:
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock, platform="darwin")
    part.tick_part()
    spawner.children[-1].returncode = EXIT_NO_HOST
    health = part.tick_part()
    clock.now += 3600
    assert part.tick_part() == health and len(spawner.children) == 1


def test_the_icon_is_said_to_show_once_the_tray_says_the_watcher_took_it() -> None:
    """MINOR 2 of #874's review: a tray that runs may still be waiting for a watcher, up to 45 s
    and a tick, and the Doctor said its icon showed. Until the tray says so it is waiting; it
    is looked at every 5 s meanwhile, and the agents are still listed every 30 s alone."""
    clock, spawner, listed = Clock(), Spawner(), []
    up = {"shown": False}

    def agents() -> list[str]:
        listed.append(clock.now)
        return ["alpha"]

    part = _tray(spawner, clock=clock, agents=agents, shown=lambda pid: up["shown"])
    health = part.tick_part()
    pid = spawner.children[-1].pid
    assert health.state == "ok" and health.extra["shown"] is False
    assert health.detail == f"the tray runs (pid {pid}), {WAITING_FOR_A_PLACE}"
    words = service_tray.icon_words({"tray": health.to_json()}, platform="linux")
    assert words == f"no tray icon yet: {WAITING_FOR_A_PLACE}"
    assert not COMMAND_NAMED.search(words)
    assert part.every == SHOWN_LOOK_SECONDS
    for _ in range(3):
        clock.now += part.every
        part.tick_part()
    up["shown"] = True
    clock.now += part.every
    health = part.tick_part()
    assert health.extra["shown"] is True and health.detail == f"the tray runs (pid {pid})"
    words = service_tray.icon_words({"tray": health.to_json()}, platform="linux")
    assert words == "its tray icon shows"
    assert part.every == TRAY_SECONDS
    clock.now += part.every
    part.tick_part()
    assert listed == [1000.0, 1050.0], "the looks for the icon alone list no agents"


def test_a_tray_that_never_says_its_icon_shows_is_looked_at_as_usual_after_its_wait() -> None:
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock)
    part.tick_part()
    clock.now += SHOWN_LOOK_UNTIL
    assert part.tick_part().extra["shown"] is False
    assert part.every == TRAY_SECONDS


@pytest.mark.parametrize("starting", [0.5, 2.0, 9.0])
def test_a_no_host_at_the_end_of_the_trays_own_wait_is_seen_within_a_look(starting: float) -> None:
    """The child gives up after its 45 s wait, plus the seconds it took to start: the part sees
    it within one 5 s look, so the next try is not a 30 s tick late (#874's end-to-end run)."""
    clock, spawner = Clock(), Spawner()
    part = _tray(spawner, clock=clock)
    part.tick_part()
    gave_up = clock.now + starting + HOST_WAIT_SECONDS
    while True:
        clock.now += part.every
        if clock.now >= gave_up:
            spawner.children[-1].returncode = EXIT_NO_HOST
        if part.tick_part().state == "off":
            break
    assert clock.now - gave_up <= SHOWN_LOOK_SECONDS


def test_the_tray_says_its_icon_shows_in_the_services_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_host, "service_dir", lambda: tmp_path)
    mine = os.getpid()
    tray = Tray(platform="linux", folder=tmp_path)
    tray.say_shown(True)
    assert (tmp_path / SHOWN_FILE).read_text(encoding="utf-8") == str(mine)
    assert service_tray._tray_shown(mine) and not service_tray._tray_shown(mine + 1)
    (tmp_path / SHOWN_FILE).write_text("1", encoding="utf-8")  # another tray's, newer
    tray.say_shown(False)
    assert (tmp_path / SHOWN_FILE).exists(), "another tray's word is left"
    tray.say_shown(True)
    tray.say_shown(False)
    assert not (tmp_path / SHOWN_FILE).exists() and not service_tray._tray_shown(mine)
    Tray(platform="linux").say_shown(True)  # no folder passed: nothing written, nothing raised


# --- (b) the tray's own half waits for the watcher ----------------------------------------------


def _watcher_appears(old: str = "", new: str = ":1.7") -> Message:
    msg = new_signal(
        DBusAddress("/org/freedesktop/DBus", "org.freedesktop.DBus", "org.freedesktop.DBus"),
        "NameOwnerChanged",
        "sss",
        (service_tray.WATCHER_NAME, old, new),
    )
    msg.header.fields[HeaderFields.sender] = "org.freedesktop.DBus"
    return msg


class LateHostBus(Bus):
    """The bus with no watcher on it as the tray asks: every call kept by its member."""

    def __init__(self, *inbox: Message) -> None:
        super().__init__(*inbox)
        self.calls: list[str] = []

    def send_and_get_reply(self, message: Message, *, timeout: float | None = None) -> Any:
        member = str(message.header.fields.get(HeaderFields.member))
        self.calls.append(member)
        reply = super().send_and_get_reply(message, timeout=timeout)
        if member == "NameHasOwner":
            reply.body = (False,)
        return reply


def _run(monkeypatch: pytest.MonkeyPatch, bus: LateHostBus, *, host_wait: float) -> int:
    monkeypatch.setattr(tray_linux, "_die_with_the_service", lambda _tray: os.getppid())
    monkeypatch.setattr(tray_linux, "open_dbus_connection", lambda _bus: bus)
    monkeypatch.setattr(tray_watch, "config_watch", lambda _path, platform="": None)
    shown = Recorder(_status())
    shown.config = paths.config_path()
    turns = iter(range(1))
    linux = tray_linux.LinuxTray(
        alive=lambda: next(turns, None) is not None, wait=0, host_wait=host_wait
    )
    return linux.run(shown)


def test_the_linux_half_waits_for_a_watcher_that_comes_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = LateHostBus(_watcher_appears())
    assert _run(monkeypatch, bus, host_wait=HOST_WAIT_SECONDS) == 0
    assert bus.calls == ["AddMatch", "NameHasOwner", "RequestName", "RegisterStatusNotifierItem"], (
        "heard before it asks, so a watcher between the two is not missed; then shown"
    )


def test_the_linux_half_says_its_icon_shows_while_the_watcher_has_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[bool] = []
    monkeypatch.setattr(Tray, "say_shown", lambda _tray, up: said.append(up))
    gone, back = _watcher_appears(":1.7", ""), _watcher_appears("", ":1.9")
    bus = LateHostBus(_watcher_appears(), gone, back)
    assert _run(monkeypatch, bus, host_wait=HOST_WAIT_SECONDS) == 0
    assert said == [True, False, True, False], "shown; the panel quit; it came back; the end"
    assert bus.calls.count("RegisterStatusNotifierItem") == 2


def test_the_linux_half_with_no_watcher_by_the_end_of_its_wait_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = new_signal(DBusAddress("/x", "org.example", "org.example"), "Other")
    bus = LateHostBus(other)
    assert _run(monkeypatch, bus, host_wait=0.05) == EXIT_NO_HOST
    assert "RegisterStatusNotifierItem" not in bus.calls and "RequestName" not in bus.calls
    assert bus.calls == ["AddMatch", "NameHasOwner"]
    assert other.header.message_type is MessageType.signal


# --- rule 4: activation opens rlx in the person's terminal --------------------------------------


def test_on_kde_its_own_terminal_setting_comes_before_xdg_terminal_exec() -> None:
    picked = {KDEGLOBALS: "[General]\nTerminalApplication=kitty\n"}
    programs = ["xdg-terminal-exec", "kitty", "konsole"]
    on_kde = fake(env={"XDG_CURRENT_DESKTOP": "KDE"}, files=picked, programs=programs)
    assert detect("linux", on_kde) == Found("kitty", "KDE's settings", lead=("kitty",))
    unset = fake(env={"XDG_CURRENT_DESKTOP": "KDE"}, programs=programs)
    assert detect("linux", unset) == Found(
        "xdg-terminal-exec", "xdg-terminal-exec", lead=("xdg-terminal-exec",)
    )
    bare = fake(env={"XDG_CURRENT_DESKTOP": "KDE"}, programs=["konsole"])
    assert detect("linux", bare) == Found("konsole", "KDE's default", lead=("konsole", "-e"))
    crowded = fake(
        env={"XDG_CURRENT_DESKTOP": "KDE"},
        programs=["x-terminal-emulator", "gnome-terminal", "konsole"],
    )
    assert detect("linux", crowded) == Found("konsole", "KDE's default", lead=("konsole", "-e")), (
        "Konsole right after xdg-terminal-exec on KDE: no other desktop's terminal first"
    )
    elsewhere = fake(env={"XDG_CURRENT_DESKTOP": "GNOME"}, files=picked, programs=programs)
    found = detect("linux", elsewhere)
    assert found is not None and found.source == "xdg-terminal-exec", "GNOME's order is unchanged"


def test_the_tray_finds_kdes_terminal_by_the_session_it_was_handed() -> None:
    """The session's XDG_CURRENT_DESKTOP is what says it is KDE: a tray in the service's own
    environment, from before Plasma, read the common order instead."""
    picked = {KDEGLOBALS: "[General]\nTerminalApplication=kitty\n"}
    programs = ["xdg-terminal-exec", "kitty"]
    stale = fake(env={}, files=picked, programs=programs)
    found = detect("linux", stale)
    assert found is not None and found.source == "xdg-terminal-exec"
    handed = fake(
        env={"XDG_CURRENT_DESKTOP": KDE_SESSION["XDG_CURRENT_DESKTOP"]},
        files=picked,
        programs=programs,
    )
    assert detect("linux", handed) == Found("kitty", "KDE's settings", lead=("kitty",))


# --- rule 5: the Doctor says whether the icon is up, or why not ---------------------------------

GNOME_WORDS = (
    "this session has no place for a tray icon: GNOME shows one only with the AppIndicator "
    "extension"
)


@pytest.mark.parametrize(
    ("parts", "platform", "said"),
    [
        (
            {"tray": {"state": "ok", "detail": "the tray runs (pid 7)"}},
            "linux",
            "its tray icon shows",
        ),
        ({"tray": {"state": "ok"}}, "darwin", "its menu bar icon shows"),
        (
            {"tray": {"state": "ok", "detail": "the tray runs (pid 7)", "shown": False}},
            "linux",
            f"no tray icon yet: {WAITING_FOR_A_PLACE}",
        ),
        ({"tray": {"state": "off", "detail": NO_DESKTOP}}, "linux", f"no tray icon: {NO_DESKTOP}"),
        (
            {"tray": {"state": "off", "detail": GNOME_WORDS}},
            "linux",
            f"no tray icon: {GNOME_WORDS}",
        ),
        (
            {"tray": {"state": "off", "detail": "off in App settings"}},
            "linux",
            "no tray icon: off in App settings",
        ),
        ({"tray": {"state": "waiting", "detail": "not started"}}, "linux", None),
        ({}, "linux", None),
        (None, "darwin", None),
    ],
    ids=[
        "shows",
        "mac-shows",
        "waiting-for-a-watcher",
        "no-desktop",
        "gnome",
        "switched-off",
        "first-tick",
        "none",
        "unread",
    ],
)
def test_the_icon_is_said_up_or_why_not(
    parts: dict[str, Any] | None, platform: str, said: str | None
) -> None:
    icon = "menu bar icon" if platform == "darwin" else "tray icon"
    words = service_tray.icon_words(parts, platform=platform)
    assert words == (said or f"its {icon} has not said how it is yet")
    assert not COMMAND_NAMED.search(words)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="native Windows has no rlx service of its own, so the Doctor has no service row there "
    "(diagnostics._check_service; the service runs inside WSL)",
)
def test_the_doctors_service_row_says_the_service_runs_and_why_there_is_no_icon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner could not tell whether the service ran: the row says it runs, and why its icon
    is not up. An ok row: no bell, no needs-you item, nothing to press (RELAX)."""
    from aisquare.core.version import __version__
    from aisquare.models import CheckStatus
    from aisquare.services import diagnostics
    from tests.test_a_stopped_service_is_said import AnInstance, _at_login

    paths.aisquare_home().mkdir(parents=True, exist_ok=True)
    status = {"parts": {"tray": {"state": "off", "detail": GNOME_WORDS}}}
    found = SimpleNamespace(instance=AnInstance(4242, __version__), status=status)
    monkeypatch.setattr(service_host, "service_status", lambda: found)
    monkeypatch.setattr(service_login, "at_login_state", lambda: _at_login(on=True))
    row = diagnostics._check_service()
    assert row is not None and row.status is CheckStatus.ok
    icon = "menu bar icon" if sys.platform == "darwin" else "tray icon"
    assert row.detail == (
        f"runs (pid 4242), rlx {__version__}; it starts at login; no {icon}: {GNOME_WORDS}"
    )
    assert row.fix is None and row.offer is None
