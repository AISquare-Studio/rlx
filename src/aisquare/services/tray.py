"""The rlx service's menu bar / tray icon (#34): what it shows and what its menu does.

It runs in a process of its own, ``rlx service tray``, which the service starts and stops
(``services.service_tray.TrayPart``): never in the service, whose idle budget an AppKit or a
session bus would break, and never in the CLI or a hook (``tests/test_tray_imports.py``).
This module is the platform's half that needs no platform: the menu built from what the
service last wrote (``status.json``), the question *Quit rlx* asks, the terminal *Open rlx*
starts, and the commands *Restart*, *Quit* and *Power saver* (PS1) hand to a detached rlx.
Each OS's half draws it: ``services.tray_macos`` (an ``NSStatusItem``, pyobjc) and
``services.tray_linux`` (a StatusNotifierItem and its dbusmenu, jeepney), both in the ``tray``
extra and imported by :func:`run_tray` alone.

The menu is built when it opens, from the file: the tray polls nothing while it is idle.

App settings' ``[tray]`` applies at once (#93): the tray's process follows ``config.toml``
itself (:meth:`Tray.follow_config`), told by the kernel when it changes
(``services.tray_watch``), and redraws its icon in place, its icon and colour as the file now
says. It reads that one table with ``tomllib``, not the config's models, which it does not load.

- macOS: a status item with a menu opens it on any click, and the menu bar has no
  double-click: *Open rlx* is the menu's first item there (the brief's double-click, as macOS
  allows it; the ruling on #34, Q2; docs/service.md says so). *Quit rlx* asks in an alert.
- Linux: the host's activation (a double-click, or a click, as the desktop has it) opens rlx;
  the menu is the context menu. A StatusNotifierItem has no dialog, so *Quit rlx* opens a
  submenu that says what quitting costs and holds *Quit rlx now*.
"""

from __future__ import annotations

import codecs
import contextlib
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import IO, Any, Protocol

from aisquare.core import glyph, selfcli, terminal_app
from aisquare.core.version import PRODUCT_NAME
from aisquare.services.service_tray import (
    EXIT_NO_EXTRA,
    EXIT_NOT_HERE,
    NO_TRAY_EXITS,
    SHOWN_FILE,
)

_log = logging.getLogger(__name__)

OPEN = "open"
RESTART = "restart"
QUIT = "quit"
"""Ask first: macOS's alert. On Linux *Quit rlx* is the submenu that holds :data:`QUIT_NOW`."""
QUIT_NOW = "quit-now"
POWER_SAVER = "power-saver"
"""Power saver's check item (PS1): turned the other way by a detached ``rlx power-saver on``
or ``off``, the one command that saves the switch, as App settings' switch saves it."""

NAMED_AT_MOST = 3
"""Agents the question names before it counts the rest (``coder-1, coder-2, reviewer and 4
more``): a menu or an alert line, not a list."""

QUIT_SAID_NAME = "quit-said.json"
"""``service_host.QUIT_SAID_NAME``, built here too, as this process loads no service."""
QUIT_SAID_FOR = 600.0
"""How long the menu says why the last quit stopped nothing."""

COMMAND_FILE = "open-rlx.command"
"""On macOS, the script *Open rlx* opens (in the service's folder, ``0700``): the person's
terminal app runs it (``core.terminal_app.mac_open_argv``), or the app the Mac opens a
``.command`` file with when none is found; no AppleScript, so no Automation prompt."""


class TrayError(Exception):
    """What an action could not do; the message is the line the menu shows next."""


# --- what the service last said -----------------------------------------------------------------


@dataclass(frozen=True)
class Summary:
    """The menu's status lines, from the service's ``status.json``."""

    running: bool
    agents: tuple[str, ...] = ()
    """The running agents' names, as many as the service keeps (``service_tray.AGENTS_KEPT``)."""
    room: int | None = None
    accounts: int | None = None
    running_count: int | None = None
    """How many run, all of them (``agents_running``): more than :attr:`agents` names."""
    in_rlxd: tuple[tuple[str, str], ...] = ()
    """Each terminal in rlxd, ``(id, name)``: a quit ends these, where one in tmux runs on (#101).
    All of them, as a quit ends none it did not name."""

    @property
    def count(self) -> int:
        return max(self.running_count or 0, len(self.agents))


def summary_of(record: Mapping[str, Any] | None) -> Summary:
    """What ``record`` (``service_host.read_status``'s) says for the menu; a missing or odd
    one is a service that is not running, said as such, never an error."""
    if not isinstance(record, Mapping):
        return Summary(running=False)
    parts = record.get("parts")
    parts = parts if isinstance(parts, Mapping) else {}
    tray = parts.get("tray") if isinstance(parts.get("tray"), Mapping) else {}
    usage = parts.get("usage") if isinstance(parts.get("usage"), Mapping) else {}
    agents = tray.get("agents") if isinstance(tray, Mapping) else None
    names = tuple(str(name) for name in agents) if isinstance(agents, list) else ()
    room = usage.get("room") if isinstance(usage, Mapping) else None
    accounts = usage.get("accounts") if isinstance(usage, Mapping) else None
    total = tray.get("agents_running") if isinstance(tray, Mapping) else None
    ends = tray.get("in_rlxd") if isinstance(tray, Mapping) else None
    return Summary(
        running=True,
        agents=names,
        room=_whole(room),
        accounts=_whole(accounts),
        running_count=_whole(total),
        in_rlxd=_terminals(ends),
    )


def _terminals(said: object) -> tuple[tuple[str, str], ...]:
    """``[{"id", "name"}]`` as the service writes it; anything else is none."""
    found = [one for one in said if isinstance(one, Mapping)] if isinstance(said, list) else []
    return tuple((str(one["id"]), str(one.get("name") or "")) for one in found if one.get("id"))


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def named(agents: Sequence[str], count: int | None = None, *, at_most: int = NAMED_AT_MOST) -> str:
    """``agents`` as one phrase: ``coder-1``, ``coder-1 and reviewer``, ``a, b, c and 2 more``;
    ``count`` the whole number when it is more than the names (the service keeps 20)."""
    if not agents:
        return ""
    shown = list(agents[:at_most])
    rest = max(count or 0, len(agents)) - len(shown)
    if rest:
        return f"{', '.join(shown)} and {rest} more"
    if len(shown) == 1:
        return shown[0]
    return f"{', '.join(shown[:-1])} and {shown[-1]}"


def status_lines(summary: Summary) -> list[str]:
    """The menu's top lines, which do nothing when clicked."""
    if not summary.running:
        return [f"The {PRODUCT_NAME} service is not running"]
    count = summary.count
    lines = [
        "No agents running" if count == 0 else f"{count} agent{'s' if count != 1 else ''} running"
    ]
    if summary.accounts:
        lines.append(f"Accounts with room: {summary.room or 0} of {summary.accounts}")
    return lines


def quit_question(
    agents: Sequence[str], count: int | None = None, in_rlxd: Sequence[str] = ()
) -> tuple[str, str]:
    """*Quit rlx*'s question: its title and what quitting costs. Agents in tmux run on, without
    what the service did for them (the ruling on #34, Q1). Those ``in_rlxd`` end, as rlxd stops
    with the service (#101): every one is named, however many, as a quit ends none it did not
    name. ``count``: how many run, when more than ``agents`` names."""
    title = f"Quit {PRODUCT_NAME}?"
    stays = [name for name in agents if name not in in_rlxd]
    staying = max(count or 0, len(agents)) - sum(name in agents for name in in_rlxd)
    said: list[str] = []
    if in_rlxd:
        verb, they = ("stops", "it runs") if len(in_rlxd) == 1 else ("stop", "they run")
        said.append(
            f"{named(in_rlxd, at_most=len(in_rlxd))} {verb} too: {they} inside {PRODUCT_NAME}."
        )
    if stays:
        verb = "keeps" if staying == 1 else "keep"
        said.append(
            f"{named(stays, staying)} {verb} running in tmux, without rlx: no handovers at their "
            "limits, and no Remote."
        )
    else:
        said.append("Remote and the usage reads stop until rlx starts again.")
    return title, " ".join(said)


# --- what App settings says: [tray] -----------------------------------------------------------


@dataclass(frozen=True)
class Look:
    """How the icon is drawn: ``[tray] icon`` and ``colour``, in ``core.glyph``'s names."""

    icon: glyph.Icon = "backslash"
    colour: glyph.Colour = "default"


def look_of(icon: object, colour: object) -> Look:
    """``[tray]``'s ``icon`` and ``colour`` as a look, as ``core.config.TraySettings`` reads
    them: a value it does not know is the default, and a release candidate's ``icon =
    "template"`` is the backslash in ``auto``."""
    if icon == "template":
        return Look("backslash", "auto")
    return Look(
        glyph.icon_named(icon if isinstance(icon, str) else ""),
        glyph.colour_named(colour if isinstance(colour, str) else ""),
    )


def tray_table(config: Path, name: str = "tray") -> Mapping[str, Any] | None:
    """``config``'s ``[tray]`` table (or the ``name`` one): empty when the file or the table is
    not there, ``None`` when the file will not read or parse (a hand edit half done), so the
    tray keeps what it shows. Decoded as ``core.config.decode_by_bom`` does."""
    try:
        raw = config.read_bytes()
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    utf16 = raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        data = tomllib.loads(raw.decode("utf-16" if utf16 else "utf-8-sig"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    table = data.get(name)
    return table if isinstance(table, dict) else {}


def power_saver_on(config: Path) -> bool | None:
    """Whether ``config`` has power saver on (``[power_saver] enabled``, PS1), read as the menu
    opens, through ``core.config.PowerSaverSettings`` as the engine reads it (``1`` or
    ``"yes"`` is on there, so here too); off when the file or the table is not there, as the
    config's default is. ``None`` when the file will not read or parse, or the table is not
    one the config takes: the menu then shows no power saver item, rather than a tick that
    may be wrong."""
    from aisquare.core.config import PowerSaverSettings  # lazy: read as the menu opens

    table = tray_table(config, "power_saver")
    if table is None:
        return None
    try:
        return PowerSaverSettings.model_validate(table).enabled
    except ValueError:  # pydantic's ValidationError: a table the config refuses
        return None


# --- the menu -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MenuItem:
    """One row: a ``label``, the ``action`` a click takes (``None``: a line, which does
    nothing), whether it is the menu's default, and a submenu's rows."""

    label: str
    action: str | None = None
    default: bool = False
    children: tuple[MenuItem, ...] = ()
    separator: bool = False
    checked: bool | None = None
    """A check item's tick (power saver's, PS1); ``None``: not a check item."""


SEPARATOR = MenuItem("", separator=True)

POWER_SAVER_LABEL = "Power saver"


def menu_items(
    summary: Summary,
    *,
    error: str | None = None,
    ask_in_menu: bool,
    power_saver: bool | None = None,
) -> list[MenuItem]:
    """The menu as it opens, in the brief's order: *Open rlx* (first, the default), *Restart
    rlx*, *Quit rlx…*, then *Power saver*, ticked while it is on (PS1; none when
    ``power_saver`` is ``None``, a config that would not read), then the status lines and what
    went wrong last, which do nothing when clicked. ``ask_in_menu``: *Quit rlx…* is a submenu
    that asks (Linux), not an item whose alert asks (macOS)."""
    rows = [
        MenuItem(f"Open {PRODUCT_NAME}", OPEN, default=True),
        MenuItem(f"Restart {PRODUCT_NAME}", RESTART),
    ]
    if ask_in_menu:
        _, detail = quit_question(
            summary.agents, summary.count, [name for _, name in summary.in_rlxd]
        )
        rows.append(
            MenuItem(
                f"Quit {PRODUCT_NAME}…",
                children=(MenuItem(detail), MenuItem(f"Quit {PRODUCT_NAME} now", QUIT_NOW)),
            )
        )
    else:
        rows.append(MenuItem(f"Quit {PRODUCT_NAME}…", QUIT))
    rows.append(SEPARATOR)
    if power_saver is not None:
        rows += [MenuItem(POWER_SAVER_LABEL, POWER_SAVER, checked=power_saver), SEPARATOR]
    rows += [MenuItem(line) for line in status_lines(summary)]
    if error:
        rows.append(MenuItem(error))
    return rows


# --- Open rlx -----------------------------------------------------------------------------------


def terminal_argv(
    platform: str,
    *,
    rlx: Sequence[str],
    choice: str = "",
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    command_file: Path | None = None,
    system: terminal_app.System | None = None,
) -> list[str]:
    """The command that opens a terminal running ``rlx`` (an argv) on ``platform``: the one
    ``choice`` names, else the person's own (``core.terminal_app.detect``, #94), found as the
    menu item is clicked, on ``system`` (this machine's, with ``env`` and ``which``).

    macOS: ``open`` on ``command_file`` in that app (``terminal_app.mac_open_argv``), or on it
    alone, the app the Mac opens a ``.command`` with, when none is found. Linux: that
    terminal's command, then rlx's. :class:`TrayError` when there is none."""
    if platform == "darwin":
        if command_file is None:
            raise TrayError("no script to open rlx with")
        name = choice.strip()
        if not name:
            found = terminal_app.detect(platform, system or terminal_app.System.here(env, which))
            if found is None or found.app is None:
                return ["open", str(command_file)]
            name = found.app.app
        return terminal_app.mac_open_argv(name, command_file)
    words = shlex.split(choice) if choice else []
    if words:  # a choice of only spaces, in a hand-edited config.toml, is none
        return [*terminal_app.linux_lead(words, after=()), *rlx]
    found = terminal_app.detect(platform, system or terminal_app.System.here(env, which))
    if found is None or not found.lead:
        raise TrayError(
            "no terminal app found to open rlx in: "
            "name one in App settings ▸ User preferences ▸ Tray"
        )
    return [*found.lead, *rlx]


HOME_VARS = ("RLX_HOME", "AISQUARE_HOME")
"""The variables that name the home this service runs on (``core.paths``)."""
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def command_script(
    rlx: Sequence[str],
    env: Mapping[str, str],
    carry: Sequence[str] = (),
    *,
    path: bool = False,
) -> str:
    """The ``.command`` file's text: the environment this service runs with, then rlx.

    ``open`` hands the file to the terminal app, whose window starts from the login session's
    environment and the person's shell profile, never this process's. So the file sets the
    home this service runs on, and each variable of ``carry`` that is set in ``env``: which tmux
    server, which accounts and which Codex home the service uses (``core.spawn.
    place_env_vars``, which the service hands the tray). Without them a named home's TUI opened
    on the default home's tmux server and took ``~/.claude`` for its account (RB1 of 0.10.2).

    When any of ``carry`` is set, the rest are unset, so the profile cannot add one the service
    runs without. When none is set, nothing is said of them, and the terminal's profile decides
    them, as before them: so for the default home's service at login, whose item carries PATH
    alone, and for any service started from a shell that sets none of them, named home or not.

    ``path``: the app runs the file as its own command (``open -na <app> --args``, #94), with no
    login shell first, so with launchd's ``PATH``, where rlx finds no tmux. The file then sets
    the service's ``PATH``, where rlx does. Run by a login shell (Terminal, iTerm2, Warp), the
    window's ``PATH`` is the person's own, and the file says none."""
    names = [name for name in carry if _VARIABLE.fullmatch(name) and name not in HOME_VARS]
    lines = ["#!/bin/sh"]
    for name in (*HOME_VARS, *names, *(("PATH",) if path else ())):
        value = env.get(name)
        if value:
            lines.append(f"export {name}={shlex.quote(value)}")
    absent = [name for name in names if not env.get(name)]
    if absent and len(absent) < len(names):
        lines.append("unset " + " ".join(absent))
    lines.append(f"exec {shlex.join(rlx)}")
    return "\n".join(lines) + "\n"


def _spawn_terminal(argv: Sequence[str]) -> None:
    """The one place the tray starts a terminal (``core.spawn.SEAMS``): on its own, so it
    outlives the tray, and without any agent's tracing identity. The suite replaces this
    (``tests/conftest.py::no_real_tray``)."""
    from aisquare.core import spawn

    subprocess.Popen(
        list(argv),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=spawn.untraced_env(),
    )


def _spawn_rlx(args: Sequence[str]) -> None:
    """The one place the tray hands a command to rlx (``core.spawn.SEAMS``): ``rlx service
    restart`` or ``stop``, detached, since either stops the service and the service stops
    this tray; ``rlx power-saver on`` or ``off`` (PS1), which saves the switch. The suite
    replaces this (``tests/conftest.py::no_real_tray``)."""
    from aisquare.core import spawn

    subprocess.Popen(
        selfcli.argv_for(list(args)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
        env=spawn.untraced_env(),
    )


# --- the tray -----------------------------------------------------------------------------------


@dataclass
class Tray:
    """What a backend draws and calls: the menu as it opens, and each row's action. The
    backend is the OS's half; this is the same on every OS. ``status`` and ``folder`` are the
    service's ``status.json`` and its folder, as the service passes them (``TrayPart``)."""

    platform: str = sys.platform
    read_status: Callable[[], Mapping[str, Any] | None] | None = None
    terminal: str = ""
    status: Path | None = None
    folder: Path | None = None
    service_pid: int | None = None
    """The service's pid, as it passed it (``--service-pid``): the parent the tray ends with.
    Passed, not read with ``getppid`` once the OS's half has loaded: a service that died during
    those imports would leave a tray whose parent is already another process."""
    carry: tuple[str, ...] = ()
    """What *Open rlx*'s ``.command`` carries of this environment, the service's own, beside
    the home (``--carry``: ``core.spawn.place_env_vars``, read off the agents' adapters, which
    this process does not load)."""
    look: Look = field(default_factory=Look)
    """How the icon is drawn now: as the service passed it, then as :meth:`follow_config` reads
    it."""
    config: Path | None = None
    """The ``config.toml`` the service reads (``--config``), which :meth:`follow_config` reads:
    ``None``, the look and the terminal stay as passed."""
    error: str | None = field(default=None)
    asked_about: tuple[str, ...] = ()
    """The ids of the terminals in rlxd that the question last named: what *Quit rlx now* may
    end (#101)."""

    def say_shown(self, up: bool) -> None:
        """Whether the icon is on the desktop's panel now, for the service to say (SV3): this
        process's pid in :data:`SHOWN_FILE`, in the service's folder, while it is; the file
        removed when it is not, if it is still this process's. No folder passed: unsaid."""
        if self.folder is None:
            return
        marker = self.folder / SHOWN_FILE
        mine = str(os.getpid())
        try:
            if up:
                marker.write_text(mine, encoding="utf-8")
            elif marker.read_text(encoding="utf-8").strip() == mine:
                marker.unlink()
        except OSError:  # unsaid: the service says the tray runs and its icon is not up yet
            _log.info("the tray could not say whether its icon shows", exc_info=True)

    def service_gone(self) -> bool:
        """Whether the service that started this tray has ended (its child's parent changed)."""
        return self.service_pid is not None and os.getppid() != self.service_pid

    def follow_config(self) -> bool:
        """``[tray]`` read again, as App settings may have changed it: the terminal *Open rlx*
        starts and the look, which the OS's half redraws when this says it changed. A file
        that will not read changes neither (#93)."""
        if self.config is None:
            return False
        table = tray_table(self.config)
        if table is None:
            return False
        terminal = table.get("terminal")
        self.terminal = terminal if isinstance(terminal, str) else ""
        look = look_of(table.get("icon"), table.get("colour"))
        if look == self.look:
            return False
        self.look = look
        return True

    def summary(self) -> Summary:
        try:
            found = summary_of(self._read())
        except Exception:  # an unreadable status is a menu that says so, never a dead tray
            _log.warning("the tray could not read the service's status", exc_info=True)
            return Summary(running=False)
        refused = self._quit_said()
        # What the quit that was refused saw in rlxd is newer than the service's own reading,
        # which is up to half a minute old: the next question names it.
        return found if refused is None else replace(found, in_rlxd=refused[1])

    def _quit_said(self) -> tuple[str, tuple[tuple[str, str], ...]] | None:
        """Why the last *Quit rlx now* stopped nothing, and what was in rlxd then
        (``service_host.say_the_quit``): for :data:`QUIT_SAID_FOR` seconds."""
        if self.folder is None:
            return None
        try:
            data = json.loads((self.folder / QUIT_SAID_NAME).read_text(encoding="utf-8"))
            fresh = 0 <= time.time() - float(data["at"]) < QUIT_SAID_FOR
            return (str(data["said"]), _terminals(data.get("in_rlxd"))) if fresh else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _read(self) -> Mapping[str, Any] | None:
        if self.read_status is not None:
            return self.read_status()
        if self.status is not None:
            try:
                data = json.loads(self.status.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            return data if isinstance(data, dict) else None
        from aisquare.services import service_host

        return service_host.read_status()

    def items(self) -> list[MenuItem]:
        summary, refused = self.summary(), self._quit_said()
        self.asked_about = tuple(one for one, _ in summary.in_rlxd)
        return menu_items(
            summary,
            error=self.error or (refused[0] if refused else None),
            ask_in_menu=self.platform != "darwin",
            power_saver=self.power_saver(),
        )

    def power_saver(self) -> bool | None:
        """Power saver's switch as the config now says (:func:`power_saver_on`); ``None`` with
        no config passed, or one that will not read: no item for it then."""
        if self.config is None:
            return None
        try:
            return power_saver_on(self.config)
        except Exception:  # a menu that opens without the item, never a dead tray
            _log.warning("the tray could not read power saver's switch", exc_info=True)
            return None

    def question(self) -> tuple[str, str]:
        """What macOS's alert asks before :data:`QUIT_NOW`."""
        summary = self.summary()
        self.asked_about = tuple(one for one, _ in summary.in_rlxd)
        return quit_question(summary.agents, summary.count, [name for _, name in summary.in_rlxd])

    def act(self, action: str) -> None:
        """Do what a row's ``action`` names; what went wrong is the menu's next line."""
        self.error = None
        try:
            if action == OPEN:
                self.open_rlx()
            elif action == RESTART:
                _spawn_rlx(["service", "restart"])
            elif action == QUIT_NOW:
                self._forget_the_refusal()
                _spawn_rlx(["service", "stop", f"--quit-naming={','.join(self.asked_about)}"])
            elif action == POWER_SAVER:
                on = self.power_saver()
                if on is None:
                    raise TrayError("the config would not read")
                _spawn_rlx(["power-saver", "off" if on else "on"])
            elif action != QUIT:  # QUIT is the backend's to ask
                raise TrayError(f"nothing to do for {action!r}")
        except (OSError, TrayError, ValueError) as exc:  # ValueError: a quote left open
            _log.warning("the tray's %s failed: %s", action, exc)
            self.error = f"Could not {action.replace('-', ' ')}: {exc}"

    def _forget_the_refusal(self) -> None:
        if self.folder is not None:
            with contextlib.suppress(OSError):
                (self.folder / QUIT_SAID_NAME).unlink(missing_ok=True)

    def open_rlx(self) -> None:
        open_rlx_in_terminal(
            self.platform, terminal=self.terminal, folder=self.folder, carry=self.carry
        )


def open_rlx_in_terminal(
    platform: str, *, terminal: str = "", folder: Path | None = None, carry: Sequence[str] = ()
) -> None:
    """Open rlx in the person's terminal: THE path the tray's *Open rlx* and the app entry
    (``services.app_entry``, AE1) both take, so both open the same terminal the same way:
    ``terminal`` (App settings' *Open rlx in*), else the person's own (:func:`terminal_argv`).
    On macOS through the ``.command`` file in ``folder`` (the service's, by default), which
    carries this process's home and ``carry``. :class:`TrayError` when no terminal is found."""
    rlx = selfcli.argv_for([])
    script: Path | None = None
    if platform == "darwin":
        if folder is None:
            from aisquare.services import service_host

            folder = service_host.service_dir()
        script = folder / COMMAND_FILE
    argv = terminal_argv(platform, rlx=rlx, choice=terminal, command_file=script)
    if script is not None:
        # Started with the script as its command (`open -na <app> --args …`), the app runs no
        # login shell first: the script carries this process's PATH (#94, round 2).
        script.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        text = command_script(rlx, os.environ, carry, path="--args" in argv)
        script.write_text(text, encoding="utf-8")
        script.chmod(0o700)
    _spawn_terminal(argv)


class Backend(Protocol):
    """An OS's half: draws :class:`Tray` (its :attr:`Tray.look`, as
    :meth:`Tray.follow_config` changes it) until the service stops it; its exit status."""

    def run(self, tray: Tray) -> int: ...


def _in_wsl() -> bool:
    from aisquare.core.clipboard import in_wsl

    return in_wsl(os.environ)


def backend_for(platform: str = sys.platform) -> Backend | int:
    """The OS's half, or the exit that says why there is none (:data:`NO_TRAY_EXITS`). The
    extra's modules are imported here, the only place: never by the CLI, a hook or the
    service (``tests/test_tray_imports.py``)."""
    if platform == "darwin":
        try:
            from aisquare.services import tray_macos
        except ImportError:
            return EXIT_NO_EXTRA
        return tray_macos.MacTray()
    if platform.startswith("linux") and not _in_wsl():
        try:
            from aisquare.services import tray_linux
        except ImportError:
            return EXIT_NO_EXTRA
        return tray_linux.LinuxTray()
    return EXIT_NOT_HERE


def run_tray(
    *,
    icon: str = "backslash",
    colour: str = "default",
    terminal: str = "",
    status: Path | None = None,
    folder: Path | None = None,
    config: Path | None = None,
    service_pid: int | None = None,
    carry: Sequence[str] = (),
    backend: Backend | int | None = None,
) -> int:
    """Draw the tray until the service stops it; the exit status, one of
    :data:`NO_TRAY_EXITS` when there is no tray here."""
    chosen = backend_for() if backend is None else backend
    if isinstance(chosen, int):
        _log.info("no tray: %s", NO_TRAY_EXITS.get(chosen, chosen))
        return chosen
    shown = Tray(
        terminal=terminal,
        status=status,
        folder=folder,
        service_pid=service_pid,
        carry=tuple(carry),
        look=look_of(icon, colour),
        config=config,
    )
    if shown.service_gone():  # the service ended while the OS's half loaded: nothing to show
        _log.info("no tray: the service that started it has ended")
        return 0
    return chosen.run(shown)


def follow_lifeline(
    stream: IO[bytes] | None = None, end: Callable[[], None] | None = None
) -> threading.Thread:
    """Under rlxd (#19, ``--lifeline``): this tray ends as its stdin, rlxd's pipe, ends, as
    rlxd stops or dies, at once, not at its parent check's next tick. ``end``: a SIGTERM to
    itself, which ends it as rlxd's own stop does."""
    source = sys.stdin.buffer if stream is None else stream

    def watch() -> None:
        with contextlib.suppress(OSError, ValueError):
            while source.read(4096):
                pass
        _log.info("rlxd's pipe ended: the tray ends")
        (end or _end_now)()

    thread = threading.Thread(target=watch, name="rlx-tray-lifeline", daemon=True)
    thread.start()
    return thread


def _end_now() -> None:
    os.kill(os.getpid(), signal.SIGTERM)


def main(argv: Sequence[str] | None = None) -> int:
    """``python -m aisquare.services.tray_process``: the process the service starts
    (``TrayPart``).

    Not ``rlx service tray``: the CLI imports every command (about 68 MB measured), where this
    module and what it needs is about 27 MB, before the OS's half. So the service hands it
    ``[tray]``, its own paths and the names *Open rlx* carries (``--carry``) on the command
    line, and it loads no config's models and no agent's adapter: it reads ``[tray]`` alone
    again, with ``tomllib``, as the file changes (``--config``, #93)."""
    import argparse

    parser = argparse.ArgumentParser(prog="rlx-tray")
    parser.add_argument("--icon", default="backslash")
    parser.add_argument("--colour", default="default")
    parser.add_argument("--terminal", default="")
    parser.add_argument("--status", type=Path)
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--service-pid", type=int)
    parser.add_argument("--carry", default="")
    parser.add_argument("--lifeline", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    if args.lifeline:
        follow_lifeline()
    return run_tray(
        icon=args.icon,
        colour=args.colour,
        terminal=args.terminal,
        status=args.status,
        folder=args.folder,
        config=args.config,
        service_pid=args.service_pid,
        carry=[name for name in args.carry.split(",") if name],
    )
