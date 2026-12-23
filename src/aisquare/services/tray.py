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

QR1's two rows ask the same way, each with the one line the app asks too
(``services.quit_words``): *Quit rlx and stop agents…* (the agents stop, rlx's tmux server
ends, and then the service, as *Quit rlx* stops it; the next time rlx opens, each agent comes
back resumed) and *Restart agents…* (the same stop, and every agent back at once on a new tmux
server). Their yes runs ``services.quit_choices``, the functions the app's own *Quit…* menu
runs, in this process, the person's, in a thread of its own (:meth:`Tray.stop_agents_and_quit`,
:meth:`Tray.restart_agents`): no command of rlx's CLI reaches them, so no agent does. Those
functions refuse in an agent's environment all the same, and this process, the service's
child, carries none of an agent's marks (``services.agent_marks.persons_env``).

One of the two runs at a time. While it does, the menu says how far it is, and the rows that
would end this process or start a second one are greyed and refused: *Restart rlx*, *Quit rlx*
and the two themselves. The service stops this process with it, which would cut the work short.
An agent it could not stop is named, and the service then runs on, so there is a menu to say so.
"""

from __future__ import annotations

import codecs
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from aisquare.core import glyph, netcheck, selfcli, terminal_app
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import quit_words
from aisquare.services.service_tray import (
    EXIT_NO_EXTRA,
    EXIT_NOT_HERE,
    NO_TRAY_EXITS,
    SHOWN_FILE,
    Counted,
    running_agents,
)

if TYPE_CHECKING:
    from aisquare.services import quit_choices

_log = logging.getLogger(__name__)

OPEN = "open"
RESTART = "restart"
QUIT = "quit"
"""Ask first: macOS's alert. On Linux *Quit rlx* is the submenu that holds :data:`QUIT_NOW`."""
QUIT_NOW = "quit-now"
QUIT_AND_STOP = "quit-and-stop"
"""Ask first, as *Quit rlx* does (QR1): the agents stop and rlx's tmux server ends, then the
service quits; the next time rlx opens, each agent comes back resumed."""
QUIT_AND_STOP_NOW = "quit-and-stop-now"
RESTART_AGENTS = "restart-agents"
"""Ask first (QR1): every agent stops and comes back at once, on a new tmux server."""
RESTART_AGENTS_NOW = "restart-agents-now"
ASKS: dict[str, str] = {
    QUIT: QUIT_NOW,
    QUIT_AND_STOP: QUIT_AND_STOP_NOW,
    RESTART_AGENTS: RESTART_AGENTS_NOW,
}
"""Each row that asks before it acts, and the action its yes takes: macOS's alert, Linux's
submenu."""
COMMANDS: dict[str, tuple[str, ...]] = {
    RESTART: ("service", "restart"),
    QUIT_NOW: ("service", "stop"),
}
"""What each action hands a detached rlx (:func:`_spawn_rlx`). QR1's two yeses are not here:
they run in this process (:meth:`Tray.stop_agents_and_quit`, :meth:`Tray.restart_agents`)."""
POWER_SAVER = "power-saver"
"""Power saver's check item (PS1): turned the other way by a detached ``rlx power-saver on``
or ``off``, the one command that saves the switch, as App settings' switch saves it."""
FLUSH_DNS = "flush-dns"
"""*Flush DNS…* (NR1): shown only while the service's network check says the Mac still
remembers the API as not found (``Summary.dns_stale``); the flush runs in this process, the
person's, with the system's own password prompt (``netcheck.flush_dns``)."""
FLUSH_DNS_LABEL = f"{netcheck.FLUSH_LABEL}…"

NAMED_AT_MOST = 3
"""Agents the question names before it counts the rest (``coder-1, coder-2, reviewer and 4
more``): a menu or an alert line, not a list."""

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
    projects: int | None = None
    """How many projects they run in (``projects_running``, QR1); ``None`` from a service
    that does not say."""
    restarts: tuple[int, int] | None = None
    """``(agents, projects)`` a *Restart agents* brings back, those an earlier quit stopped
    among them (``agents_to_restart``, ``projects_to_restart``)."""
    room: int | None = None
    accounts: int | None = None
    running_count: int | None = None
    """How many run, all of them (``agents_running``): more than :attr:`agents` names."""
    dns_stale: bool = False
    """The service's network check (NR1, its ``net`` part's ``dns``) says the outage is over and
    the Mac still remembers the API as not found: *Flush DNS…* shows."""
    dns_host: str | None = None
    """The API host that stale outage remembers as not found (its ``net`` part's ``host``): what
    the flush checks again."""
    revived: str | None = None
    """The last batch of agents killed from outside and brought back, in plain words, while
    it is news (PK1: the service's ``revive`` part, ``notice``): a status line, and the
    tooltip (:func:`tooltip_text`)."""

    @property
    def count(self) -> int:
        return max(self.running_count or 0, len(self.agents))

    @property
    def to_restart(self) -> tuple[int, int]:
        """:attr:`restarts`; from a service that does not say it, the running agents."""
        return self.restarts or (self.count, self.projects or 0)


def summary_of(record: Mapping[str, Any] | None) -> Summary:
    """What ``record`` (``service_host.read_status``'s) says for the menu; a missing or odd
    one is a service that is not running, said as such, never an error."""
    if not isinstance(record, Mapping):
        return Summary(running=False)
    parts = record.get("parts")
    parts = parts if isinstance(parts, Mapping) else {}
    tray = parts.get("tray") if isinstance(parts.get("tray"), Mapping) else {}
    usage = parts.get("usage") if isinstance(parts.get("usage"), Mapping) else {}
    revive = parts.get("revive") if isinstance(parts.get("revive"), Mapping) else {}
    notice = revive.get("notice") if isinstance(revive, Mapping) else None
    agents = tray.get("agents") if isinstance(tray, Mapping) else None
    names = tuple(str(name) for name in agents) if isinstance(agents, list) else ()
    projects = tray.get("projects_running") if isinstance(tray, Mapping) else None
    room = usage.get("room") if isinstance(usage, Mapping) else None
    accounts = usage.get("accounts") if isinstance(usage, Mapping) else None
    total = tray.get("agents_running") if isinstance(tray, Mapping) else None
    net = parts.get("net")
    return Summary(
        running=True,
        agents=names,
        projects=_whole(projects),
        restarts=_restarts(tray if isinstance(tray, Mapping) else {}),
        room=_whole(room),
        accounts=_whole(accounts),
        running_count=_whole(total),
        dns_stale=isinstance(net, Mapping) and net.get("dns") == netcheck.STALE,
        dns_host=_net_host(net),
        revived=notice if isinstance(notice, str) and notice.strip() else None,
    )


def _net_host(net: object) -> str | None:
    """The ``host`` a status's ``net`` part names, when it names one."""
    host = net.get("host") if isinstance(net, Mapping) else None
    return host if isinstance(host, str) and host.strip() else None


def _restarts(tray: Mapping[str, Any]) -> tuple[int, int] | None:
    """:attr:`Summary.restarts`, from the service's tray part; ``None`` when it does not say."""
    agents = _whole(tray.get("agents_to_restart"))
    return None if agents is None else (agents, _whole(tray.get("projects_to_restart")) or 0)


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def named(agents: Sequence[str], count: int | None = None) -> str:
    """``agents`` as one phrase: ``coder-1``, ``coder-1 and reviewer``, ``a, b, c and 2 more``;
    ``count`` the whole number when it is more than the names (the service keeps 20)."""
    if not agents:
        return ""
    shown = list(agents[:NAMED_AT_MOST])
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
    if summary.revived:
        lines.append(summary.revived)
    return lines


def tooltip_text(summary: Summary) -> str:
    """What hovering over the icon says: the product's name, and the last batch of agents
    killed from outside and brought back while it is news (PK1). The Linux tray's tooltip is
    its status lines, which say it too."""
    return f"{PRODUCT_NAME}\n{summary.revived}" if summary.revived else PRODUCT_NAME


def quit_question(agents: Sequence[str], count: int | None = None) -> tuple[str, str]:
    """*Quit rlx*'s question: its title and what quitting costs. Quitting stops the service
    only (the ruling on #34, Q1): agents run on in tmux, without what it did for them.
    ``count``: how many run, when more than ``agents`` names."""
    title = f"Quit {PRODUCT_NAME}?"
    if not agents:
        return title, "Remote and the usage reads stop until rlx starts again."
    verb = "keeps" if max(count or 0, len(agents)) == 1 else "keep"
    return title, (
        f"{named(agents, count)} {verb} running in tmux, without rlx: no handovers at their "
        "limits, and no Remote."
    )


@dataclass(frozen=True)
class Question:
    """What a row that asks first asks (:data:`ASKS`): its one line, what it costs, and the
    button that says yes."""

    title: str
    detail: str
    button: str


def question_for(action: str, summary: Summary) -> Question:
    """The question ``action`` (one of :data:`ASKS`) asks, as ``summary`` counts the agents:
    the same line the app's *Quit…* menu asks (``services.quit_words``), and under it what it
    does from here, where a restart's environment is the old server's."""
    agents, projects = summary.count, summary.projects or 0
    if action == QUIT_AND_STOP:
        return Question(
            quit_words.stop_question(agents, projects),
            f"{quit_words.stop_detail()} {quit_words.SERVICE_STAYS_OFF}",
            quit_words.STOP_AND_QUIT_BUTTON,
        )
    if action == RESTART_AGENTS:
        return Question(
            quit_words.restart_question(*summary.to_restart),
            quit_words.MENU_BAR_RESTART_DETAIL,
            quit_words.RESTART_BUTTON,
        )
    title, detail = quit_question(summary.agents, summary.count)
    return Question(title, detail, f"Quit {PRODUCT_NAME}")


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
    working: str | None = None,
    no_restart: str | None = None,
    error: str | None = None,
    ask_in_menu: bool,
    power_saver: bool | None = None,
    flush_dns: bool = False,
) -> list[MenuItem]:
    """The menu as it opens, in the brief's order: *Open rlx* (first, the default), *Restart
    rlx*, *Quit rlx…*, then *Power saver*, ticked while it is on (PS1; none when
    ``power_saver`` is ``None``, a config that would not read), then the status lines and what
    went wrong last, which do nothing when clicked. ``ask_in_menu``: *Quit rlx…* is a submenu
    that asks (Linux), not an item whose alert asks (macOS). ``flush_dns``: *Flush DNS…* (NR1),
    only while the Mac still remembers the API as not found and a flush is known here."""
    rows = [
        MenuItem(f"Open {PRODUCT_NAME}", OPEN, default=True),
        MenuItem(f"Restart {PRODUCT_NAME}", None if working else RESTART),
    ]
    # ``working``: how far a stop or a restart of every agent is. Every row that may not run
    # beside it is greyed, with that line under them. ``no_restart``: why *Restart agents…*
    # alone is greyed (an SSH login), said there too.
    for label, action in (
        (f"Quit {PRODUCT_NAME}…", QUIT),
        (f"{quit_words.QUIT_AND_STOP}…", QUIT_AND_STOP),
        (f"{quit_words.RESTART_AGENTS}…", RESTART_AGENTS),
    ):
        greyed = working or (action == RESTART_AGENTS and no_restart)
        rows.append(MenuItem(label) if greyed else _asking(label, action, summary, ask_in_menu))
    if why := working or no_restart:
        rows.append(MenuItem(why))
    rows.append(SEPARATOR)
    if power_saver is not None:
        rows += [MenuItem(POWER_SAVER_LABEL, POWER_SAVER, checked=power_saver), SEPARATOR]
    if flush_dns:
        rows += [MenuItem(FLUSH_DNS_LABEL, FLUSH_DNS), SEPARATOR]
    rows += [MenuItem(line) for line in status_lines(summary)]
    if error:
        rows.append(MenuItem(error))
    return rows


def _asking(label: str, action: str, summary: Summary, ask_in_menu: bool) -> MenuItem:
    """A row that asks first (:data:`ASKS`): *Quit rlx…*, and QR1's *Quit rlx and stop
    agents…* and *Restart agents…* after it. On Linux a submenu holding its question and its
    yes (*Quit rlx* says what quitting costs, the others their one line, and the one that stops
    the service that it stays off), on macOS the row whose alert asks."""
    if not ask_in_menu:
        return MenuItem(label, action)
    asked = question_for(action, summary)
    lines = [asked.detail if action == QUIT else asked.title]
    if action == QUIT_AND_STOP:
        lines.append(quit_words.SERVICE_STAYS_OFF)
    yes = MenuItem(f"{asked.button} now", ASKS[action])
    return MenuItem(label, children=(*(MenuItem(line) for line in lines), yes))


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


class TrayBusy(TrayError):
    """A row clicked that may not run beside the stop or restart of every agent going on:
    what that is doing, and that it is to be waited for."""

    def __init__(self, working: str) -> None:
        super().__init__(f"{quit_words.ALREADY_WORKING.removesuffix('.')} ({working}).")


def _said(trouble: Sequence[tuple[str, str]]) -> str:
    """Each agent that was not stopped or not brought back, with why."""
    return "; ".join(f"{who}: {why}" for who, why in trouble)


def _sentence(said: str) -> str:
    return f"{said.removesuffix('.')}."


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
    quit_worker: Callable[[Callable[[], None]], None] = field(
        default=lambda work: threading.Thread(
            target=work, name="tray-quit-choices", daemon=True
        ).start()
    )
    """How QR1's stop or restart of every agent runs off the menu's thread: each agent takes a
    few seconds to stop and to come back. A test runs it in place."""
    working: str | None = None
    """How far that work is, while it runs: the menu's line under the rows it greys. Set on the
    menu's one thread before the work starts, so :meth:`act` refuses a second click."""
    look: Look = field(default_factory=Look)
    """How the icon is drawn now: as the service passed it, then as :meth:`follow_config` reads
    it."""
    config: Path | None = None
    """The ``config.toml`` the service reads (``--config``), which :meth:`follow_config` reads:
    ``None``, the look and the terminal stay as passed."""
    count_now: Callable[[], Counted] | None = None
    """Counts the agents as a question is asked (``service_tray.running_agents``), where the
    service's status is up to half a minute old; ``None``, that status alone. On macOS not the
    menu's lines, which open with no look at tmux."""
    error: str | None = field(default=None)
    in_a_thread: Callable[[Callable[[], None]], None] = field(
        default=lambda run: threading.Thread(target=run, name="tray-flush", daemon=True).start()
    )
    """How *Flush DNS…* runs off the menu's thread: its password prompt waits for the person."""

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

    def tooltip(self) -> str:
        """The icon's tooltip as the service last said (:func:`tooltip_text`)."""
        return tooltip_text(self.summary())

    def summary(self) -> Summary:
        """What the menu says as it opens. On Linux it holds the questions, so it counts then."""
        said = self._said()
        return said if self.platform == "darwin" else self._counted(said)

    def _said(self) -> Summary:
        try:
            return summary_of(self._read())
        except Exception:  # an unreadable status is a menu that says so, never a dead tray
            _log.warning("the tray could not read the service's status", exc_info=True)
            return Summary(running=False)

    def _counted(self, summary: Summary) -> Summary:
        """``summary`` with the agents counted now, for a question to ask."""
        if self.count_now is None:
            return summary
        try:
            now = self.count_now()
        except Exception:  # the service's last count, then
            _log.warning("the tray could not count the running agents", exc_info=True)
            return summary
        return replace(
            summary,
            agents=tuple(now.agents),
            running_count=len(now.agents),
            projects=now.projects,
            restarts=now.to_restart,
        )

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
        summary = self.summary()
        return menu_items(
            summary,
            error=self.error,
            working=self.working,
            no_restart=self.no_restart(),
            ask_in_menu=self.platform != "darwin",
            power_saver=self.power_saver(),
            flush_dns=summary.dns_stale and netcheck.can_flush(self.platform),
        )

    def no_restart(self) -> str | None:
        """Why *Restart agents* does not work from this process: one in an SSH login's session
        on a Mac (``quit_choices.no_restart_line``, which loads the fleet)."""
        from aisquare.core import login_session

        return quit_words.RESTART_OVER_SSH if login_session.remote_session() is True else None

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
        return quit_question(summary.agents, summary.count)

    def question_for(self, action: str) -> Question:
        """What macOS's alert asks before ``action``'s yes (:data:`ASKS`), counted now."""
        return question_for(action, self._counted(self._said()))

    def _work_on(self, saying: str, work: Callable[[], None]) -> None:
        """Run ``work``, a stop or a restart of every agent, off the menu's thread. ``saying``
        is the menu's line until its first step."""
        self.working = saying

        def until_done() -> None:
            try:
                work()
            finally:
                self.working = None

        try:
            self.quit_worker(until_done)
        except Exception:  # no thread to be had: nothing ran to clear it
            self.working = None
            raise

    def _heard(self, step: quit_choices.Progress) -> None:
        self.working = step.line()

    def stop_agents_and_quit(self) -> None:
        """*Quit rlx and stop agents*, said yes to: ``quit_choices.stop_agents``, the app's own
        stop, in this process, then the service stopped as *Quit rlx* stops it, this tray with
        it. The service runs on, and the menu's next line says why, when it was refused
        (``quit_choices.Refused``, nothing stopped) or an agent could not be stopped: quitting
        then would leave that agent running with nobody told. A tmux server that runs on with a
        session of the person's is no reason to stay; it is said on the desktop, as this menu
        goes with the service."""
        from aisquare.services import app_entry, quit_choices  # the fleet: once a person asks

        try:
            stopped = quit_choices.stop_agents(on_step=self._heard)
        except quit_choices.Refused as exc:
            self.error = str(exc)
            return
        except Exception as exc:  # in a thread: no one else would hear it
            _log.exception("the tray's stop of every agent failed")
            self.error = f"Could not stop the agents: {exc}"
            return
        trouble = [*stopped.failed, *stopped.left]
        if trouble:
            self.error = f"Not stopped, so {PRODUCT_NAME} did not quit: {_said(trouble)}"
            return
        try:
            _spawn_rlx(list(COMMANDS[QUIT_NOW]))
        except (OSError, ValueError) as exc:
            self.error = f"The agents stopped, but {PRODUCT_NAME} could not quit: {exc}"
            return
        if stopped.server.stays:
            title = f"The agents stopped, and {PRODUCT_NAME} quit"
            app_entry.say_on_the_desktop(_sentence(stopped.server.said()), title=title)

    def restart_agents(self) -> None:
        """*Restart agents*, said yes to: ``quit_choices.restart_agents``, the app's own, in
        this process. The menu's next line says why it was refused (``quit_choices.Refused``,
        nothing stopped), or which agents were not stopped or not brought back, and that those
        are kept; and that the old tmux server runs on, when it does: the agents are on it
        again, and nothing of it is new."""
        from aisquare.services import quit_choices  # the fleet: loaded once a person asks

        try:
            # This process's own environment is the service's, and bare: the agents keep theirs.
            restarted = quit_choices.restart_agents(on_step=self._heard, carry_environment=True)
        except quit_choices.Refused as exc:
            self.error = str(exc)
            return
        except Exception as exc:  # in a thread: no one else would hear it
            _log.exception("the tray's restart of every agent failed")
            self.error = f"Could not restart the agents: {exc}"
            return
        stopped, brought = restarted.stopped, restarted.brought
        trouble = [*stopped.failed, *stopped.left, *brought.failed]
        said = []
        if trouble:
            said.append(_sentence(_said(trouble)))
        if brought.failed:
            said.append(quit_words.try_again(len(brought.failed)))
        if stopped.server.stays:
            said.append(_sentence(stopped.server.said()))
        self.error = f"{quit_words.RESTART_AGENTS}: {' '.join(said)}" if said else None

    def act(self, action: str) -> None:
        """Do what a row's ``action`` names; what went wrong is the menu's next line."""
        self.error = None
        try:
            if self.working and action in (*COMMANDS, *ASKS.values()):
                raise TrayBusy(self.working)  # a click the menu had not greyed yet
            if action == OPEN:
                self.open_rlx()
            elif action in COMMANDS:
                _spawn_rlx(list(COMMANDS[action]))
            elif action == QUIT_AND_STOP_NOW:
                self._work_on("Stopping the agents…", self.stop_agents_and_quit)
            elif action == RESTART_AGENTS_NOW:
                self._work_on("Restarting the agents…", self.restart_agents)
            elif action in ASKS:
                return  # the backend asks first, then acts on its yes (COMMANDS)
            elif action == POWER_SAVER:
                on = self.power_saver()
                if on is None:
                    raise TrayError("the config would not read")
                _spawn_rlx(["power-saver", "off" if on else "on"])
            elif action == FLUSH_DNS:
                self.in_a_thread(self.flush_dns)
            elif action != QUIT:  # QUIT is the backend's to ask
                raise TrayError(f"nothing to do for {action!r}")
        except TrayBusy as exc:
            self.error = str(exc)
        except (OSError, TrayError, ValueError) as exc:  # ValueError: a quote left open
            _log.warning("the tray's %s failed: %s", action, exc)
            self.error = f"Could not {action.replace('-', ' ')}: {exc}"

    def flush_dns(self) -> None:
        """*Flush DNS…*: the flush (``netcheck.flush_dns``), then the check again; what did not
        work is the menu's next line. One that did leaves no line: the service's next check
        takes the item away and picks the agents up."""
        flushed = netcheck.flush_dns(platform=self.platform)
        if not flushed.ok:
            self.error = flushed.said
            return
        host = self.summary().dns_host or netcheck.API_HOST
        state = netcheck.api_dns_state(host=host)
        self.error = (
            None
            if state in netcheck.SETTLED
            else netcheck.after_flush_said(state, self.platform, host)
        )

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
        count_now=running_agents,
    )
    if shown.service_gone():  # the service ended while the OS's half loaded: nothing to show
        _log.info("no tray: the service that started it has ended")
        return 0
    return chosen.run(shown)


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
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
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
