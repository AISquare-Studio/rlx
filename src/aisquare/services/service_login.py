"""The rlx service at login (S2, #33): started by the OS when this user logs in, on by default,
switchable off, per OS, per user and per home. The design is #1875, with the manager's
decisions #1877 and #1879.

- **macOS:** a LaunchAgent, ``~/Library/LaunchAgents/studio.aisquare.rlx.service.plist``, loaded
  in the login (Aqua) session only and started again when it crashes. Not a LaunchDaemon:
  Claude Code keeps each login in the login Keychain, which answers only inside the login
  session, so the service's usage reads need it there. It starts at login, not at boot.
- **Linux, and Windows through WSL** (where the 0.10.2 fleet runs): a systemd user unit,
  ``~/.config/systemd/user/rlx.service``, enabled for ``default.target`` and started again when
  it fails. Running it with nobody logged in (lingering) is a system-level choice, made only
  when the person asks (:func:`turn_lingering_on`). A WSL distro does not start at Windows
  logon, so there it starts with WSL.
- **Native Windows**, where rlxd is installed (#19, SP3): this user's own Task Scheduler task
  ``rlx``, which starts rlxd as they sign in (``services.logon_task`` is its text). The Python
  service does not run there (``service_host.NOT_HERE``); rlxd does. Whether the task is there,
  and on, is always asked of ``schtasks``. ``%LOCALAPPDATA%\\rlx-login\\rlx.xml`` keeps the text
  it was made from, as ``schtasks`` prints in the console's code page, which loses a letter it
  has not. Without rlxd, nothing: :class:`NotHere`, and nothing is recorded.

One item per home: the default home's is the label, unit and task above; a home a variable names
(``RLX_HOME``, ``AISQUARE_HOME``) gets ``.<8 hex of its path>``, ``rlx-<hex>.service`` and
``rlx-<hex>``, so two homes never fight over one item, as S1's lock keeps one service per home.

Taking an item away never ends an agent (#19, SP3): an rlxd the OS started from it may run the
fleet's agents, so rlxd itself is asked to stop if it holds nothing but the service
(:func:`_rlxd_goes_on`), and one that holds anything runs on, nothing starting at the next login.

The choice is ``config.toml``'s ``[service] start_at_login``, absent until one is made:

- ``rlx init`` and the installers add the item only while it is absent, for the default home
  alone (never a scratch home's), and ``rlx init`` not under CI (:func:`register_by_default`);
  they write ``true``.
- ``rlx service install`` and App settings' *Start rlx at login* add it and write ``true``;
  ``rlx service uninstall`` and the switch turned off take it away and write ``false``.
- Every other path only refreshes an item that is there and ours (:func:`refresh_the_item`): a
  new path to rlx, a new PATH. It never makes one. So a removal in the OS's own settings stays.

The OS's tools (``launchctl``, ``systemctl``, ``loginctl``, ``busctl``, ``schtasks``) are run in
one place, :func:`_service_manager`, which the suite replaces
(``tests/conftest.py::no_real_login_item``), as it points :func:`launch_agents_dir`,
:func:`systemd_user_dir` and :func:`login_tasks_dir` at each test's own folder.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import plistlib
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, TypeVar

from aisquare.core import atomic, paths, spawn
from aisquare.core import program as prog
from aisquare.core.config import config_problem, load_config, save_config
from aisquare.core.version import PRODUCT_NAME
from aisquare.services import logon_task

LABEL = "studio.aisquare.rlx.service"
"""The default home's LaunchAgent label, and its file's name (``<label>.plist``)."""
UNIT = f"{PRODUCT_NAME}.service"
"""The default home's systemd user unit."""
SERVICE = f"{PRODUCT_NAME} service"
"""What it is called in what it says (``service_host.SERVICE``)."""
RUN_ARGS: tuple[str, ...] = ("service", "run", "--at-login")
"""What the OS runs: ``rlx service run`` in the foreground, as launchd and systemd expect, told
it was started at login, where a refusal (one runs already) is no crash to restart
(``cli.service``)."""
RLXD_ARGS: tuple[str, ...] = ("serve", "--at-login")
"""What the OS runs where rlxd is installed (#19, SP2): ``<rlxd> serve --at-login``, which runs
the service as its child (``services.service_rlxd``), and where an rlxd that runs already is no
crash to restart. Without rlxd, :data:`RUN_ARGS` still."""
RESTART_SECONDS = 5
"""systemd's RestartSec: the wait before a failed service is started again."""
STDERR_FOLDER = ("Library", "Logs", "rlx")
"""``~/Library/Logs/rlx/<label>.log``: what the service says before its own log opens. Not in
the home, which the home's move to ``~/.rlx`` (H2, #31) takes from under a loaded agent."""
OS_SECONDS = 15.0
"""How long one call of the OS's tools may take."""
STOP_SECONDS = 30
"""How long the OS lets the rlxd item's process stop before it kills it: the plist's
``ExitTimeOut``, the unit's ``TimeoutStopSec``. As long as ``rlxd stop`` waits (rlxd's
``STOP_WAIT``): rlxd ends its service child, the tray and its brain in turn, which takes up to
about 23 s, and the exit timeout launchd gave it (5 s, as ``launchctl print`` showed on CI's
runner, install.yml run 49123858409) would kill it in the middle."""
UNLOAD_SECONDS = 30.0
"""How long taking the LaunchAgent away waits for launchd to finish the bootout it asked for:
``launchctl print`` finds the label until the job has stopped (:data:`STOP_SECONDS`)."""
UNLOAD_POLL = 0.25
"""Seconds between two ``launchctl print`` while a bootout finishes, or two ``rlxd status``
while an rlxd a deleted task started stops."""
TASK_ENV = "--env"
"""What ``rlxd serve --at-login`` takes each variable of a named home by, where its item gives
it no environment: a Windows task's."""

How = Literal["launchd", "systemd", "task"]
T = TypeVar("T")

NOT_HERE = (
    f"{PRODUCT_NAME} starts at login on macOS and Linux, inside WSL, and on Windows itself where "
    "rlxd is installed; it is not installed here, so there is nothing to set up"
)
NO_SYSTEMD = (
    f"{PRODUCT_NAME} starts at login as a systemd user service, and systemd does not run here"
)
NO_SYSTEMD_IN_WSL = (
    f"{PRODUCT_NAME} starts at login as a systemd user service, and this WSL runs without systemd "
    "(it is turned on in /etc/wsl.conf)"
)
OFF_IN_RLX = f"turned off in {PRODUCT_NAME}"
NEVER_ON = "not set up yet"
REMOVED = f"turned off outside {PRODUCT_NAME}: its login item was removed"
OFF_IN_LOGIN_ITEMS = "turned off in System Settings ▸ General ▸ Login Items"
UNIT_DISABLED = f"turned off outside {PRODUCT_NAME}: its systemd user unit was disabled"
TASK_DISABLED = "turned off in Windows' Task Scheduler"
TURN_IT_ON_THERE = "macOS keeps it off: turn it on in System Settings ▸ General ▸ Login Items"
"""Why it will not start at login, as the switch and ``rlx service status`` say it: words, never a
command (asq names none, 0.10.1's R13)."""


class LoginError(Exception):
    """What could not be done; the message is the line to show."""


class NotHere(LoginError):
    """Native Windows with no rlxd to start: nothing to do, and nothing recorded (#1879)."""


@dataclass(frozen=True)
class OsReply:
    """What one of the OS's tools answered: its exit code, and its output and errors in one."""

    code: int
    said: str

    @property
    def ok(self) -> bool:
        return self.code == 0


def _service_manager(argv: Sequence[str]) -> OsReply:
    """The one place rlx runs ``launchctl``, ``systemctl``, ``loginctl``, ``busctl`` or
    ``schtasks`` (``core.spawn.SEAMS``). Never raises: a tool that is missing or hangs is an
    answer too, and so is a letter it printed that cannot be read."""
    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            # schtasks prints in the console's code page, which is not Python's on Windows.
            encoding="oem" if sys.platform == "win32" else None,
            errors="replace",
            timeout=OS_SECONDS,
            check=False,
            env=spawn.untraced_env(),
        )
    except FileNotFoundError:
        return OsReply(127, f"{argv[0]} is not installed")
    except subprocess.TimeoutExpired:
        return OsReply(124, f"{argv[0]} did not answer within {OS_SECONDS:.0f} s")
    except OSError as exc:
        return OsReply(126, f"{argv[0]}: {exc}")
    said = "\n".join(part.strip() for part in (done.stdout, done.stderr) if part and part.strip())
    return OsReply(done.returncode, said)


# --- where: which OS, which home, and where its login items live ---------------------------------


def _platform() -> str:
    return sys.platform


def _systemd_runs() -> bool:
    """Whether systemd is this system's init (its own test, ``sd_booted``)."""
    return Path("/run/systemd/system").is_dir()


def _in_wsl() -> bool:
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


def _under_ci() -> bool:
    value = os.environ.get("CI")
    return value is not None and value.strip().lower() not in ("", "0", "false", "no", "off")


def login_how() -> How:
    """How the service starts at login here; :class:`NotHere` on native Windows with no rlxd
    beside rlx, and :class:`LoginError` where systemd does not run."""
    platform = _platform()
    if platform == "darwin":
        return "launchd"
    if platform.startswith("linux"):
        if _systemd_runs():
            return "systemd"
        raise LoginError(NO_SYSTEMD_IN_WSL if _in_wsl() else NO_SYSTEMD)
    if platform == "win32" and installed_rlxd() is not None:
        return "task"
    raise NotHere(NOT_HERE)


def named_home() -> Path | None:
    """The home a variable names; ``None`` for the default home, as :func:`_named_home` reads
    it. ``rlx uninstall`` without ``--all`` keeps to a named home's own items (RB3 of 0.10.2)."""
    return _named_home()


def _named_home() -> Path | None:
    """The home this process reads when it is not the default home; ``None`` for the default
    home: ``~/.rlx`` (or ``~/.aisquare``) in this account's own home folder
    (:func:`_account_home`), however it is reached. A variable that names the default home's own
    path, as the captain's windows are given (``services.fleet``), IS the default home, with its
    one item (review of #33, m2).

    A home under a HOME that is not the account's (a sandbox's, a probe's or a harness's scratch
    HOME) is named, as a home a variable names is: its own label and unit (:func:`home_tag`),
    and no login item unless asked. Under the default label, its item was bootstrapped into the
    person's own launchd domain, where the person's own service is loaded by that label, which
    was then kicked (the manager's ruling on #876, from the tester's NIT 3, seq 8825)."""
    named = paths.named_home()
    account = _account_home()
    if named is None and _same_path(Path.home(), account):
        return None  # a person's own login: no variable, and HOME is the account's
    unnamed = {
        name: value
        for name, value in os.environ.items()
        if name not in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
    }
    here = named if named is not None else paths.home_of(unnamed)[0]
    try:
        default, _ = paths.home_of(unnamed, user_home=account)
    except OSError:  # the account's own folder cannot be read here (a sandbox): not this home
        return here
    return None if _same_path(here, default) else here


def _account_home() -> Path:
    """This account's own home folder, as the OS's user database has it, never ``$HOME``, which
    a sandbox, a probe or a harness points at a scratch folder (:func:`_named_home`).
    ``Path.home()`` where the database has no entry for this user (a container's uid), and where
    Windows will not say."""
    if sys.platform == "win32":
        return _windows_profile() or Path.home()
    import pwd

    try:
        return Path(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:
        return Path.home()


def _windows_profile() -> Path | None:
    """This account's profile folder as Windows has it (``FOLDERID_Profile``), whatever
    ``USERPROFILE`` says; ``None`` where it cannot be told, and off Windows."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    folder = (ctypes.c_byte * 16).from_buffer_copy(
        uuid.UUID("5E6C858F-0E22-4760-9AFE-EA3317B67173").bytes_le
    )
    found = ctypes.c_wchar_p()
    ask = ctypes.windll.shell32.SHGetKnownFolderPath
    ask.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)
    ]  # fmt: skip
    try:
        failed = ask(ctypes.byref(folder), 0, None, ctypes.byref(found))
        return Path(found.value) if not failed and found.value else None
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def _windows_user() -> str:
    """This account as a task names it, ``DOMAIN\\name`` (``GetUserNameExW``), else as this
    shell's variables have it."""
    if sys.platform == "win32":
        import ctypes

        name = ctypes.create_unicode_buffer(512)
        size = ctypes.c_ulong(len(name))
        sam_compatible = 2
        if ctypes.windll.secur32.GetUserNameExW(sam_compatible, name, ctypes.byref(size)):
            return name.value
    import getpass

    domain = os.environ.get("USERDOMAIN")
    return f"{domain}\\{getpass.getuser()}" if domain else getpass.getuser()


def _same_path(one: Path, other: Path) -> bool:
    """Whether ``one`` and ``other`` are one folder, ``~`` expanded by ``paths.expand_user``: a
    ``~nosuchuser/x`` home is kept as written, where ``Path.expanduser`` raised (PH1)."""
    one, other = paths.expand_user(one), paths.expand_user(other)
    try:
        return one.resolve() == other.resolve()
    except OSError:
        return one.absolute() == other.absolute()


def _named_by() -> str:
    """What names the home: ``RLX_HOME`` first, as ``paths.named_home`` reads, else
    ``AISQUARE_HOME``, else a HOME that is not this account's own folder (:func:`_named_home`)."""
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        if os.environ.get(name):
            return name
    return "HOME, a folder other than this account's own"


def home_tag() -> str | None:
    """``None`` for the default home; for a named one, 8 hex of its path."""
    named = _named_home()
    if named is None:
        return None
    return hashlib.sha256(str(named.absolute()).encode()).hexdigest()[:8]


def label() -> str:
    """This home's LaunchAgent label."""
    tag = home_tag()
    return LABEL if tag is None else f"{LABEL}.{tag}"


def unit_name() -> str:
    """This home's systemd user unit."""
    tag = home_tag()
    return UNIT if tag is None else f"{PRODUCT_NAME}-{tag}.service"


def task_name() -> str:
    """This home's Task Scheduler task."""
    tag = home_tag()
    return PRODUCT_NAME if tag is None else f"{PRODUCT_NAME}-{tag}"


def _item_name(how: How) -> str:
    """What the OS knows this home's item by: its label, its unit or its task."""
    return {"launchd": label, "systemd": unit_name, "task": task_name}[how]()


def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def systemd_user_dir() -> Path:
    config = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config) / "systemd" / "user"


def login_tasks_dir() -> Path:
    """Where the text each home's task was made from is kept: beside no home, as an uninstall
    takes every home's item away."""
    local = os.environ.get("LOCALAPPDATA") or str(_account_home() / "AppData" / "Local")
    return Path(local) / f"{PRODUCT_NAME}-login"


def item_path(how: How) -> Path:
    """This home's LaunchAgent plist, its user unit's file, or the text its task was made
    from."""
    if how == "launchd":
        return launch_agents_dir() / f"{label()}.plist"
    if how == "task":
        return login_tasks_dir() / f"{task_name()}.xml"
    return systemd_user_dir() / unit_name()


def _uid() -> int:
    getuid = getattr(os, "getuid", None)  # POSIX's; none on native Windows
    if getuid is None:
        raise NotHere(NOT_HERE)
    return int(getuid())


def _domain() -> str:
    """launchd's domain for this user's login session: ``gui/<uid>``."""
    return f"gui/{_uid()}"


def _target() -> str:
    return f"{_domain()}/{label()}"


# --- what the OS is given ------------------------------------------------------------------------


def entry_point() -> Path:
    """The installed ``rlx`` the OS runs: the uv tool's shim (``~/.local/bin/rlx``) where uv
    recorded one, else the ``rlx`` beside this install's interpreter. :class:`LoginError` for a
    checkout, a development venv or uvx's cache, whose code a login item must not run."""
    from aisquare.services import install_route

    route = install_route.detect()
    how = _not_an_install(route)
    if how is not None:
        raise LoginError(
            f"this {PRODUCT_NAME} is {how}, which a login item should not run: "
            f"install {PRODUCT_NAME}, then set it up from that install"
        )
    if route.receipt is not None:
        for shim in route.receipt.entrypoints:
            if shim.name == PRODUCT_NAME:
                return shim
    beside = Path(sys.executable).parent / PRODUCT_NAME
    if beside.is_file():
        return beside
    raise LoginError(f"no {PRODUCT_NAME} program was found beside {paths.shown(beside.parent)}")


def _not_an_install(route: Any) -> str | None:
    """``route`` described when it is no install the home's service may run (a checkout, a
    development venv, uvx's cache); ``None`` for an install."""
    from aisquare.services import install_route

    dev = route.kind in (install_route.EDITABLE, install_route.VENV, install_route.UVX)
    # From a local wheel, a folder or git: a uv tool's (a receipt) is an install; a plain venv's
    # (``uv pip install .``, often a checkout's own .venv) is a development venv (tester's
    # MINOR 1, seq 8825).
    if dev or (route.kind == install_route.LOCAL_SOURCE and route.receipt is None):
        described: str = route.describe()
        return described
    return None


def not_an_install() -> str | None:
    """What this rlx is when its code must never become the home's service (SV2): a checkout, a
    development venv or uvx's cache, as :func:`entry_point` refuses to name in a login item; asq's
    start then starts the service only through the OS. ``None`` for an install. One that cannot
    be told is said as such, and taken as no install: the safe side."""
    from aisquare.services import install_route

    try:
        return _not_an_install(install_route.detect())
    except Exception as exc:
        return f"an rlx whose install could not be told ({exc})"


def service_argv() -> list[str]:
    """What this home's item runs: ``<installed rlxd> serve --at-login`` where rlxd is installed
    beside rlx (#19, SP2), else ``<rlx> service run --at-login``. Either way only from an install
    (:func:`entry_point`): a checkout's code never becomes the home's service, and rlxd runs the
    ``rlx`` installed beside it."""
    entry = entry_point()
    rlxd = installed_rlxd()
    if rlxd is not None:
        return [str(rlxd), *RLXD_ARGS]
    return [str(entry), *RUN_ARGS]


def installed_rlxd() -> Path | None:
    """The rlxd installed beside rlx (``upgrade_daemons.installed_rlxd``), which the item runs;
    ``None`` where there is none."""
    from aisquare.services import upgrade_daemons

    return upgrade_daemons.installed_rlxd()


def service_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """What the item carries of this shell: PATH (tmux, git and the agents must resolve, and
    neither launchd nor systemd reads a shell profile), the variable that names the home, when
    one does, and what decides which tmux server, which accounts and which Codex home the
    service uses (:func:`place_env`). Nothing else: no secret. The default home's item keeps
    PATH alone (:func:`item_body`)."""
    found = os.environ if environ is None else environ
    names = ("PATH", paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
    return {**{name: found[name] for name in names if found.get(name)}, **place_env(found)}


def place_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The variables that decide where the service lands (``core.spawn.place_env_vars``), as
    this home's own shell has them, read the same from an agent's pane as from the person's
    shell: the tmux folder as set; each agent's plain account as rlx reads it
    (``core.claude_accounts.plain_environment``: from an agent's pane on one of the home's
    slots, the shell's own, never the slot's); and Claude Code's Keychain folder when it is the
    person's, not a pinned slot's (``core.claude_accounts._users_secure_storage``). Without them
    a named home's service at login ran on the default home's tmux server, with ``~/.claude``
    for its account (RB1 of 0.10.2). A refresh keeps those the item holds where this shell
    sets none (:func:`item_body`)."""
    from aisquare.core import claude_accounts as core

    found: dict[str, str] = {}
    tmux = environ.get(spawn.TMUX_DIR_ENV)
    if tmux:
        found[spawn.TMUX_DIR_ENV] = tmux
    for agent in core.account_agents():
        found.update(core.plain_environment(environ, agent=agent))
    secure = environ.get(core.SECURE_STORAGE_VAR)
    if secure and environ.get(core.KEYCHAIN_PIN_VAR) != secure:
        found[core.SECURE_STORAGE_VAR] = secure
    return {name: found[name] for name in spawn.place_env_vars() if name in found}


def plist_bytes(
    argv: Sequence[str], env: Mapping[str, str], *, stderr: Path, stop: int | None = None
) -> bytes:
    """The LaunchAgent: loaded in the login (Aqua) session only, started when it is loaded,
    started again when it exits other than cleanly (a crash, a signal), never after a stop or
    a refusal, which exit 0. ``AbandonProcessGroup``: its end never takes a tmux server the
    service started, and every agent pane in it, with it. ``stop``, the rlxd item's
    (:data:`STOP_SECONDS`), is its ``ExitTimeOut``: how long launchd lets it stop."""
    agent: dict[str, Any] = {
        "Label": label(),
        "ProgramArguments": list(argv),
        "EnvironmentVariables": dict(env),
        "LimitLoadToSessionType": "Aqua",
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Background",
        "AbandonProcessGroup": True,
        "StandardErrorPath": str(stderr),
    }
    if stop is not None:
        agent["ExitTimeOut"] = stop
    return plistlib.dumps(agent, fmt=plistlib.FMT_XML)


def _systemd_word(word: str, *, in_exec: bool) -> str:
    """``word`` as systemd reads it back: ``%`` doubled (its specifiers), and ``$`` in a command
    line (its variables); quoted when it holds a space, a quote, a backslash or a ``;``."""
    text = word.replace("%", "%%")
    if in_exec:
        text = text.replace("$", "$$")
    if not text or any(char in text for char in " \t\"'\\;"):
        text = '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return text


def unit_text(argv: Sequence[str], env: Mapping[str, str], *, stop: int | None = None) -> str:
    """The systemd user unit: started with this user's manager (``default.target``), started
    again when it fails, never after a stop or a refusal, which exit 0. ``KillMode=process``:
    a stop ends the service alone, never the tmux server it started and every agent pane in it
    (the default, ``control-group``, would kill them on each stop and each upgrade). ``stop``,
    the rlxd item's (:data:`STOP_SECONDS`), is its ``TimeoutStopSec``."""
    lines = [
        "[Unit]",
        f"Description={PRODUCT_NAME} service: Remote, the usage reads and the fleet's nudges "
        f"with no {PRODUCT_NAME} window open",
        "Documentation=https://github.com/AISquare-Studio/rlx/blob/main/docs/service.md",
        "",
        "[Service]",
        "Type=simple",
        "ExecStart=" + " ".join(_systemd_word(word, in_exec=True) for word in argv),
        *(
            "Environment=" + _systemd_word(f"{name}={value}", in_exec=False)
            for name, value in env.items()
        ),
        "Restart=on-failure",
        f"RestartSec={RESTART_SECONDS}",
        "KillMode=process",
        *([f"TimeoutStopSec={stop}"] if stop is not None else []),
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def _stderr_folder() -> Path:
    """``~/Library/Logs/rlx`` (:data:`STDERR_FOLDER`): where every home's LaunchAgent sends what
    its service says before its own log opens."""
    return launch_agents_dir().parent.parent.joinpath(*STDERR_FOLDER)


def _stderr_path() -> Path:
    return _stderr_folder() / f"{label()}.log"


def item_body(how: How, *, kept: Mapping[str, str] | None = None) -> bytes:
    """What this home's item holds when written now. :class:`LoginError` when there is no
    installed rlx to run (:func:`entry_point`). The default home's carries PATH alone: no home
    variable, even one that names it, and nothing of :func:`place_env`, so the item reads the
    same whichever shell wrote it.

    A named home's places (:func:`place_env`) are the home's, not the writing shell's: ``kept``,
    those the item already holds (:func:`refresh_the_item`), stay where this shell sets none,
    and one it sets is taken (RB1b of 0.10.2, the tester's m1 on #89)."""
    argv, env = service_argv(), service_env()
    named = _named_home()
    if named is None:
        env = {name: value for name, value in env.items() if name == "PATH"}
    else:
        if kept:
            env = _with_kept_places(env, kept)
        if not any(env.get(name) for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)):
            # Named by a HOME not the account's, which the OS does not give the item: it runs
            # with the account's own, whose default home it would otherwise be.
            env[paths.RLX_HOME_ENV] = str(named.absolute())
    # The rlxd item's stop is rlxd's whole stop (STOP_SECONDS); 0.10.2's item is as it was.
    stop = STOP_SECONDS if tuple(argv[1:]) == RLXD_ARGS else None
    if how == "launchd":
        return plist_bytes(argv, env, stderr=_stderr_path(), stop=stop)
    if how == "task":
        # A task gives its program no environment: rlxd takes a named home's from its command
        # line, and the PATH a sign-in gives is this account's own.
        given = [(name, value) for name, value in env.items() if name != "PATH"]
        named_by = [word for name, value in given for word in (TASK_ENV, f"{name}={value}")]
        return logon_task.task_xml([*argv, *named_by], user=_windows_user())
    return unit_text(argv, env, stop=stop).encode()


def _with_kept_places(env: Mapping[str, str], kept: Mapping[str, str]) -> dict[str, str]:
    """``env`` with the places of ``kept`` kept or taken a group at a time
    (:func:`_place_groups`): a group the shell sets any of is the shell's, whole; one it sets
    none of is the item's, whole. In the catalog's order."""
    names = spawn.place_env_vars()
    rest = {name: value for name, value in env.items() if name not in names}
    chosen: dict[str, str] = {}
    for group in _place_groups():
        source = env if any(env.get(name) for name in group) else kept
        chosen.update({name: source[name] for name in group if source.get(name)})
    return {**rest, **{name: chosen[name] for name in names if name in chosen}}


def _place_groups() -> list[tuple[str, ...]]:
    """The places a refresh keeps or takes whole: the tmux folder on its own, and each agent's
    account (its accounts' ``home_env`` and ``extra_env``), Claude Code's with the folder its
    Keychain item is keyed on (``core.claude_accounts.SECURE_STORAGE_VAR``, which goes with its
    config folder). A shell that names a new account folder alone kept the old one's Keychain
    folder beside it, and the service read the old login (the reviewer's MINOR on #96)."""
    from aisquare.core import claude_accounts as core

    groups: list[tuple[str, ...]] = [(spawn.TMUX_DIR_ENV,)]
    for agent in core.account_agents():
        accounts = core.kind(agent)
        group = (accounts.home_env, *accounts.extra_env)
        if core.CONFIG_DIR_VAR in group:
            group = (*group, core.SECURE_STORAGE_VAR)
        groups.append(group)
    return groups


def _places_in(how: How, body: bytes) -> dict[str, str]:
    """The places (``core.spawn.place_env_vars``) an item's ``body`` gives the service."""
    found = _body_env(how, body)
    return {name: found[name] for name in spawn.place_env_vars() if found.get(name)}


def _body_env(how: How, body: bytes) -> dict[str, str]:
    """The variables an item's ``body`` gives the service: a plist's ``EnvironmentVariables``, a
    unit's ``Environment=`` lines read back as :func:`_systemd_word` wrote them. ``{}`` for a
    body that is not one."""
    if how == "launchd":
        try:
            env = plistlib.loads(body).get("EnvironmentVariables")
        except Exception:  # not a plist: it gives nothing
            return {}
        return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}
    if how == "task":
        task = logon_task.read_task(body)
        told = logon_task.words(task.arguments) if task is not None else []
        pairs = [word for flag, word in pairwise(told) if flag == TASK_ENV]
        return {name: value for name, _, value in (pair.partition("=") for pair in pairs)}
    found: dict[str, str] = {}
    for line in body.decode(errors="replace").splitlines():
        if not line.startswith("Environment="):
            continue
        word = line.removeprefix("Environment=")
        if len(word) > 1 and word[0] == word[-1] == '"':
            word = re.sub(r"\\(.)", r"\1", word[1:-1])  # one pass: as written, back
        name, _, value = word.replace("%%", "%").partition("=")
        found[name] = value
    return found


def _runs_rlxd(task: logon_task.LogonTask) -> bool:
    """Whether a task is rlx's: it runs rlxd's ``serve --at-login``."""
    return tuple(logon_task.words(task.arguments)[: len(RLXD_ARGS)]) == RLXD_ARGS


def _ours(how: How, body: bytes) -> bool:
    """Whether a file at this home's item path is rlx's: its label, or its ``service run``, or
    rlxd's ``serve --at-login`` (#19, SP2), which runs the service."""
    if how == "task":
        task = logon_task.read_task(body)
        return task is not None and _runs_rlxd(task)
    if how == "launchd":
        try:
            return bool(plistlib.loads(body).get("Label") == label())
        except Exception:  # not a plist at all: not ours to rewrite
            return False
    return any(
        line.startswith("ExecStart=") and (" service run" in line or " serve --at-login" in line)
        for line in body.decode(errors="replace").splitlines()
    )


# --- the person's choice -------------------------------------------------------------------------


class ConfigUnreadable(LoginError):
    """``config.toml`` cannot be read, so the choice cannot be: nothing is added, refreshed or
    taken away until it can (tester of #33, B1). The message is the line to show."""


def config_unreadable() -> str | None:
    """Why ``config.toml`` cannot be read, or ``None`` when it can (or is not there)."""
    return config_problem()


def _readable_or_refused() -> None:
    why = config_unreadable()
    if why is not None:
        raise ConfigUnreadable(f"{why}: the login item is left as it is until it can be read")


def read_choice() -> bool | None:
    """``[service] start_at_login``; ``None`` while nothing was chosen, or the file cannot be
    read (shown as undecided; every writer here refuses first, :class:`ConfigUnreadable`)."""
    try:
        return load_config().service.start_at_login
    except Exception:  # an unreadable config.toml: the form and doctor say so
        return None


def _keep_the_choice(on: bool | None) -> None:
    """``[service] start_at_login`` written (``None``: taken away). Raises what ``save_config``
    raises (``PermissionError``: the CLI's ``expected_config_write_errors``)."""
    config = load_config()
    if config.service.start_at_login is on:
        return
    config.service.start_at_login = on
    save_config(config)


# --- how it stands -------------------------------------------------------------------------------


@dataclass(frozen=True)
class AtLogin:
    """Whether the OS starts the service at this user's next login, and if not, why."""

    how: How | None
    on: bool
    item: Path | None
    choice: bool | None
    why_off: str | None

    @property
    def can(self) -> bool:
        """Whether it can start at login here at all."""
        return self.how is not None

    @property
    def where(self) -> str | None:
        """Where a person finds the item: its file, or its task in Task Scheduler."""
        if self.item is None:
            return None
        if self.how == "task":
            return f"{self.item.stem} in Task Scheduler"
        return paths.shown(self.item)

    def to_json(self) -> dict[str, Any]:
        return {
            "on": self.on,
            "how": self.how,
            "item": None if self.item is None else str(self.item),
            "chosen": None if self.choice is None else ("on" if self.choice else "off"),
            "why_off": self.why_off,
        }


def at_login_state() -> AtLogin:
    """How it stands: the item in place and not turned off by the OS is on."""
    choice = read_choice()
    try:
        how = login_how()
    except LoginError as exc:
        return AtLogin(None, False, None, choice, str(exc))
    item = item_path(how)
    if not _in_place(how, item, _item_name(how)):
        unreadable = config_unreadable() if choice is None else None
        why = unreadable or (NEVER_ON if choice is None else REMOVED if choice else OFF_IN_RLX)
        return AtLogin(how, False, item, choice, why)
    off = _turned_off_by_the_os(how)
    if off is not None and choice is False:
        off = OFF_IN_RLX
    return AtLogin(how, off is None, item, choice, off)


@dataclass(frozen=True)
class Autostart:
    """``status.autostart`` (handoff addendum 7.2): the choice (``None`` while none was made,
    which means on) and whether this home's item is registered, the OS starting it."""

    choice: bool | None
    registered: bool

    def to_json(self) -> dict[str, Any]:
        return {"choice": self.choice, "registered": self.registered}


TAKEN_AWAY_BY_THE_OS = (REMOVED, OFF_IN_LOGIN_ITEMS, UNIT_DISABLED, TASK_DISABLED)
"""How the OS takes the item away (7.2): its file or its task removed, its label off in Login
Items, its unit disabled or masked, its task turned off."""


def reconcile_the_choice() -> tuple[Autostart, bool]:
    """``rlx service reconcile`` (#19, SP2; handoff addendum 7.2): the choice says on, and the
    OS took the item away (:data:`TAKEN_AWAY_BY_THE_OS`), so the choice is written off
    (``start_at_login = false``), as the person's removal was a choice too. Never re-adds the
    item, never touches the OS. How it stands then, and whether it wrote. What the service runs
    under rlxd at its start and every ten minutes (``service_rlxd.AutostartPart``)."""
    state = at_login_state()
    wrote = False
    if state.choice is True and not state.on and state.why_off in TAKEN_AWAY_BY_THE_OS:
        _keep_the_choice(False)
        wrote = True
        state = replace(state, choice=False)
    return Autostart(state.choice, state.on), wrote


def _turned_off_by_the_os(how: How) -> str | None:
    """Why the OS will not start the item that is in place; ``None`` when it will (or cannot
    say: an item in place is taken at its word)."""
    if how == "launchd":
        reply = _service_manager(["launchctl", "print-disabled", _domain()])
        return OFF_IN_LOGIN_ITEMS if reply.ok and _disabled_in(reply.said, label()) else None
    if how == "task":
        task = _task_now(task_name()).task
        return TASK_DISABLED if task is not None and not task.enabled else None
    reply = _service_manager(["systemctl", "--user", "is-enabled", unit_name()])
    state = reply.said.strip().splitlines()[-1].strip() if reply.said.strip() else ""
    if state in ("disabled", "masked", "masked-runtime"):
        return UNIT_DISABLED
    return None


@dataclass(frozen=True)
class TaskNow:
    """What Task Scheduler says of a task: whether it holds it (``None``: it could not be
    asked, or said neither), and the task, where it would show it."""

    there: bool | None
    task: logon_task.LogonTask | None = None


def _task_now(name: str) -> TaskNow:
    """The task ``name`` as Task Scheduler has it. ``schtasks`` answers 1 for a task that is not
    there and for anything else that went wrong alike, in the person's language, so a task is
    read as gone only when the list of them all can be read and does not name it."""
    reply = _service_manager(["schtasks", "/Query", "/TN", name, "/XML"])
    if reply.ok:
        return TaskNow(True, logon_task.read_task(reply.said))
    listed = _tasks_listed()
    return TaskNow(None if listed is None else name in listed)


def _tasks_listed() -> list[str] | None:
    """Every task in Task Scheduler's top folder; ``None`` when it could not be asked."""
    listed = _service_manager(["schtasks", "/Query", "/FO", "CSV", "/NH"])
    return logon_task.task_names(listed.said) if listed.ok else None


def _in_place(how: How, item: Path, name: str) -> bool:
    """Whether the item is there: its file, or its task. A Task Scheduler that could not be
    asked is no word that the person removed it, so the text rlx kept stands for it then."""
    if how != "task":
        return item.is_file()
    there = _task_now(name).there
    return item.is_file() if there is None else there


def _off_in_login_items() -> bool:
    """Whether launchd lists this home's label as disabled, as System Settings ▸ General ▸ Login
    Items turns it off: with its item in place or not (one removed after, say). ``False`` where
    there is no launchd, and where the list cannot be read."""
    try:
        if login_how() != "launchd":
            return False
    except LoginError:
        return False
    reply = _service_manager(["launchctl", "print-disabled", _domain()])
    return reply.ok and _disabled_in(reply.said, label())


def _disabled_in(listing: str, name: str) -> bool:
    """Whether ``launchctl print-disabled`` lists ``name`` as disabled: ``"<label>" =>
    disabled`` (macOS 13 and later) or ``=> true`` (before)."""
    for line in listing.splitlines():
        listed, arrow, value = line.strip().partition("=>")
        if arrow and listed.strip().strip('"') == name:
            return value.strip().lower() in ("disabled", "true")
    return False


# --- adding it and taking it away ----------------------------------------------------------------


@dataclass(frozen=True)
class Registered:
    """What :func:`register_at_login` did: how it stands now, and what is worth saying."""

    state: AtLogin
    notes: tuple[str, ...] = ()
    loaded: bool = True
    """Whether the OS took the item now: ``False`` for a LaunchAgent launchd could not load in
    this session (over SSH, say), which starts only at the next login at the Mac; the caller
    starts the service itself then (``rlx service install``, SV2)."""


def register_at_login(*, linger: bool = False) -> Registered:
    """Add this home's login item (again), and start the service through the OS now: an explicit
    install, so it also takes the item off launchd's disabled list. Records the choice as on.
    :class:`NotHere` on native Windows (nothing recorded), :class:`LoginError` when it cannot be
    added, or its file cannot be written; what ``save_config`` raises for the choice."""
    how = login_how()
    _readable_or_refused()
    body = item_body(how)
    dropped = _places_dropped(how, body)
    if how == "launchd":
        notes, loaded = _add_launch_agent(body)
    elif how == "task":
        notes, loaded = _add_logon_task(body)
    else:
        notes, loaded = _add_user_unit(body), True
    if dropped:
        # An install records the places this rlx runs with (a refresh keeps them): said, as
        # one it runs without is gone from the item (RB1b). At a shell by their variables; in
        # App settings by what they are, naming no variable (R13, N2 of #6402).
        them = "it" if len(dropped) == 1 else "them"
        kept = _listed(list(dict.fromkeys(place_words(name) for name in dropped)))
        notes.append(
            prog.shell_advice(
                f"the login item no longer sets {', '.join(dropped)}: this rlx was started "
                f"without {them}",
                app=f"the login item no longer keeps {kept}: this rlx was started without {them}",
            )
        )
    if how == "systemd" and linger:
        notes.append(turn_lingering_on())
    _keep_the_choice(True)
    state = at_login_state()
    if how == "launchd" and state.why_off == OFF_IN_LOGIN_ITEMS:
        # Background Task Management keeps an item turned off there whatever launchctl says.
        notes.append(TURN_IT_ON_THERE)
    return Registered(state, tuple(notes), loaded)


def _places_dropped(how: How, body: bytes) -> list[str]:
    """The places this home's item in place holds and ``body``, its next text, does not."""
    try:
        old = item_path(how).read_bytes()
    except OSError:
        return []
    if not _ours(how, old):
        return []
    new = _places_in(how, body)
    return [name for name in _places_in(how, old) if name not in new]


def place_words(name: str) -> str:
    """What the place variable ``name`` (``core.spawn.place_env_vars``) is, in words the app can
    show (R13, N2 of #6402): the tmux folder, an agent's account folder or its scratch folder
    (its accounts' ``home_env`` and ``extra_env``, or the copy ``plain_vars`` keeps of one), or
    the folder Claude Code keys its Keychain item on. Read off the adapters, as the variables
    are, so a new agent's are named with no edit here."""
    from aisquare.core import claude_accounts as core

    if name == spawn.TMUX_DIR_ENV:
        return "its tmux folder"
    if name in (core.SECURE_STORAGE_VAR, core.KEYCHAIN_PIN_VAR):
        return f"the folder {core.agent_label(core.AGENT)} keys its Keychain login on"
    for agent in core.account_agents():
        accounts = core.kind(agent)
        copies = {copy: original for original, copy in accounts.plain_vars.items()}
        original = copies.get(name, name)
        if original == accounts.home_env:
            return f"its {core.agent_label(agent)} folder"
        if original in accounts.extra_env:
            return f"{core.agent_label(agent)}'s scratch folder"
    return "a folder it ran with"


def _listed(names: Sequence[str]) -> str:
    """``a``, ``a and b``, ``a, b and c``."""
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _write_item(item: Path, body: bytes) -> None:
    """``item`` written as ``body``, and a LaunchAgent's log folder with it, so the folder its
    ``StandardErrorPath`` names is there for every item rlx writes: added, refreshed or put
    back (SV1; only an added one made it before). launchd makes a missing one as it starts the
    job (SV1's probe on macOS 27.2: a scratch label whose folder was missing ran, and the
    folder was there after), so one that cannot be made is no failure here."""
    try:
        item.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(item, body, keep_mode=False)
    except OSError as exc:
        raise LoginError(f"could not write {paths.shown(item)}: {exc.strerror or exc}") from exc
    if item.parent == launch_agents_dir():
        with contextlib.suppress(OSError):
            _stderr_folder().mkdir(parents=True, exist_ok=True)


def _add_launch_agent(body: bytes) -> tuple[list[str], bool]:
    """The agent written, taken off launchd's disabled list and started through launchd: what
    to say of it, and whether launchd took it now (:attr:`Registered.loaded`)."""
    domain, target, item = _domain(), _target(), item_path("launchd")
    loaded = _service_manager(["launchctl", "print", target]).ok
    _write_item(item, body)
    notes: list[str] = []
    enabled = _service_manager(["launchctl", "enable", target])
    if not enabled.ok:
        notes.append(f"launchd kept it on its disabled list: {enabled.said or enabled.code}")
    if loaded:
        # Loaded already: started if it is not running, and a running one is left as it is.
        _service_manager(["launchctl", "kickstart", target])
        return notes, True
    started = _service_manager(["launchctl", "bootstrap", domain, str(item)])
    if not started.ok:
        # Over SSH, say, with no login session at the Mac to load it into: the file is in
        # place, and the next login there loads it.
        notes.append(
            "it starts at your next login at the Mac: launchd could not load it in this "
            f"session ({started.said or started.code})"
        )
    return notes, started.ok


def _add_user_unit(body: bytes) -> list[str]:
    """The unit written, loaded and enabled; one systemd will not take is taken away again, so
    nothing reads as on (review of #33, m1)."""
    item = item_path("systemd")
    existed = item.is_file()
    _write_item(item, body)
    reloaded = _service_manager(["systemctl", "--user", "daemon-reload"])
    if not reloaded.ok:
        _back_out(item, existed)
        raise LoginError(f"systemd's user manager did not answer: {reloaded.said or reloaded.code}")
    enabled = _service_manager(["systemctl", "--user", "enable", "--now", unit_name()])
    if not enabled.ok:
        _back_out(item, existed)
        _service_manager(["systemctl", "--user", "daemon-reload"])
        raise LoginError(f"systemd did not enable {unit_name()}: {enabled.said or enabled.code}")
    return []


def _add_logon_task(body: bytes) -> tuple[list[str], bool]:
    """The task made, or made again, and started, which starts rlxd now: what to say of it, and
    whether Windows started it. A task of that name that is not rlx's is left, and refused; one
    Task Scheduler will not take leaves the text as it was."""
    item, name = item_path("task"), task_name()
    now = _task_now(name)
    if now.task is not None and not _runs_rlxd(now.task):
        raise LoginError(
            f"Task Scheduler has a task named {name} that is not {PRODUCT_NAME}'s: rename or "
            "remove it there first"
        )
    before = _bytes_or_none(item)
    _write_item(item, body)
    made = _make_task(name, item)
    if not made.ok:
        with contextlib.suppress(OSError):
            if before is None:
                item.unlink(missing_ok=True)
            else:
                atomic.write_replacing(item, before, keep_mode=False)
        raise LoginError(f"Task Scheduler did not take the task {name}: {made.said or made.code}")
    started = _service_manager(["schtasks", "/Run", "/TN", name])
    if started.ok:
        return [], True
    return [
        "it starts at your next sign-in: Task Scheduler could not start it now "
        f"({started.said or started.code})"
    ], False


def _make_task(name: str, item: Path) -> OsReply:
    """The task ``name`` made from the text in ``item``, over one there already."""
    return _service_manager(["schtasks", "/Create", "/XML", str(item), "/TN", name, "/F"])


def _back_out(item: Path, existed: bool) -> None:
    """A unit this install wrote, removed after systemd refused it: one that was there before
    (refreshed, then refused) is left for the person, as it was theirs to remove."""
    if not existed:
        with contextlib.suppress(OSError):
            item.unlink(missing_ok=True)


def unregister_at_login() -> tuple[AtLogin, str | None]:
    """Take this home's login item away, stopping the service the OS runs from it, and record
    the choice as off: the state then, and a note when rlxd runs on, as it holds an agent or
    anything else, or had not finished stopping (:func:`_take_the_item_away`). :class:`NotHere`
    on native Windows with no rlxd (nothing recorded), :class:`LoginError` when the item stays;
    what ``save_config`` raises for the choice."""
    how = login_how()
    _readable_or_refused()
    still = _take_the_item_away(how, keep_off=True)
    _keep_the_choice(False)
    return at_login_state(), still


@dataclass(frozen=True)
class TakenItem:
    """One login item :func:`forget_at_login` took away, as it was: its file's bytes (``None``
    for a file its person cannot read, taken away all the same; tester of #33, round 4, NEW-1),
    the label (unit) it is loaded by, and whether the OS had it loaded (launchd) or enabled
    (systemd)."""

    path: Path
    body: bytes | None
    name: str
    live: bool


@dataclass(frozen=True)
class Taken:
    """What :func:`forget_at_login` took away, so :func:`put_back` can put exactly that back:
    the items, and this home's choice as it was (and whether it was forgotten)."""

    how: How | None
    items: tuple[TakenItem, ...] = ()
    choice: bool | None = None
    forgot: bool = False

    @property
    def gone(self) -> bool:
        """Whether an item was taken away."""
        return bool(self.items)


class NotAllTaken(LoginError):
    """An item's file stayed (its folder cannot be written): what was taken away before and
    after it, for :func:`put_back` (tester of #33, round 4, NIT)."""

    def __init__(self, message: str, taken: Taken) -> None:
        super().__init__(message)
        self.taken = taken


def forget_at_login(*, every: bool = True) -> Taken:
    """``rlx uninstall``'s step, and a move to a release with no service (``rlx upgrade``):
    EVERY home's login item taken away, as the install they all run goes or loses its service
    (or the OS would start a program that is gone, or a command that release does not have,
    at every login, and that release has no way to take one away; tester of #33, round 2, m1).
    Not ``every``: this home's alone, for a named home's ``rlx uninstall`` without ``--all``,
    which leaves the program and every other home as they are (RB3 of 0.10.2, the owner's
    ruling).

    This home's ON choice is forgotten only when its item was there and on, so a later install
    is on by default again: one whose item was removed or turned off in the OS stays, or the
    next init would add back what the person took away (review of #33, round 3); an OFF one
    stays too, as that release keeps a section it does not know. One in a file that cannot be
    read is left as it is. What was taken away, for :func:`put_back`. :class:`NotAllTaken` when
    an item's file stays, carrying what was taken away all the same."""
    try:
        how = login_how()
    except LoginError:
        return Taken(None)  # nothing can be in place here
    choice = read_choice()
    was_on = at_login_state().on
    items, stayed = _take_every_item_away(how, every=every)
    forgot = False
    if choice is True and was_on:
        # A config.toml it cannot write: the uninstall goes on without it.
        with contextlib.suppress(OSError):
            _keep_the_choice(None)
            forgot = True
    taken = Taken(how, tuple(items), choice, forgot)
    if stayed:
        raise NotAllTaken("; ".join(stayed), taken)
    return taken


def put_back(taken: Taken) -> str | None:
    """Exactly what :func:`forget_at_login` took away, put back, after a move that did not
    happen: whether each item starts at login, as it did, and the choice as it was. Each file
    as it was, and a unit enabled again only where it was; never an explicit install, which
    would turn back on an item the person had turned off, or add this home's for another's
    (review of #33, round 3).

    And nothing started: a LaunchAgent loaded again (``bootstrap``) starts at once, as its
    ``RunAtLoad`` says, and so does a unit enabled ``--now``, so a service the upgrade had
    stopped, and would not start again, ran again (manager's decision #2927). The agent loads
    at the next login; whether the service runs now is the upgrade's to say, and a start goes
    through the OS (:func:`start_through_the_os`). What to say of it; ``None`` when nothing was
    taken away."""
    if not taken.items and not taken.forgot:
        return None
    back = [item for item in taken.items if _written_back(taken.how, item)]
    missed = [item for item in taken.items if item not in back]
    if taken.how == "systemd" and back:
        _service_manager(["systemctl", "--user", "daemon-reload"])
        for item in back:
            if item.live:
                _service_manager(["systemctl", "--user", "enable", item.name])
    mine = None if taken.how is None else item_path(taken.how)
    if taken.forgot and all(item.path != mine for item in missed):
        # This home's ON, its item back. One that could not come back stays forgotten, so the
        # default home's next init adds it again rather than read it as removed in the OS.
        with contextlib.suppress(OSError):
            _keep_the_choice(taken.choice)
    said = f"the {SERVICE}'s login items, taken away for the move, were put back as they were"
    if not missed:
        return said
    return (
        f"{said}, but for {', '.join(paths.shown(item.path) for item in missed)}, which could "
        "not be"
        + prog.shell_advice(
            f" (`{prog.words('service', 'install')}`, run for its home, adds it again)"
        )
    )


def _written_back(how: How | None, item: TakenItem) -> bool:
    """``item``'s file as it was: rewritten, or still there as it was (its folder would not let
    it go); ``False`` when neither, or its bytes were never read. A task is made again from it,
    off where it was off."""
    if item.body is None:
        return False
    with contextlib.suppress(OSError):
        if how != "task" and item.path.read_bytes() == item.body:
            return True
    body = item.body
    if how == "task" and not item.live:
        body = _turned_off(body)
    try:
        _write_item(item.path, body)
    except LoginError:
        return False
    return how != "task" or _make_task(item.name, item.path).ok


def _turned_off(body: bytes) -> bytes:
    """A task's text with the task off, as the person had it in Task Scheduler; text that is
    no task's as it is."""
    text = body.decode("utf-16", errors="replace")
    settings = text.find("<Settings>")
    if settings < 0:
        return body
    off = text[settings:].replace("<Enabled>true</Enabled>", "<Enabled>false</Enabled>", 1)
    return (text[:settings] + off).encode("utf-16")


def items_in_place(*, every: bool) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """The login items :func:`forget_at_login` would take away, and those it would leave,
    each a file in place: this home's and, with ``every``, every other home's; without it the
    others are left. For the uninstall's plan and its question, which name each one (RB3 of
    0.10.2). Reads only; none where no item can be (native Windows, no systemd)."""
    try:
        how = login_how()
    except LoginError:
        return (), ()
    mine = item_path(how)
    own = (mine,) if _in_place(how, mine, _item_name(how)) else ()
    others = tuple(path for path, _name in _every_item(how) if path != mine)
    return (own + others, ()) if every else (own, others)


def homes_named_by_items() -> tuple[Path, ...]:
    """The home each login item in place names (``RLX_HOME``, then ``AISQUARE_HOME``, as
    :func:`service_env` wrote it): the named homes rlx can find without running in them. The
    default home's item names none. The uninstall's plan reads them, to keep a config dir
    another home connected too (RB3 of 0.10.2). Reads only."""
    try:
        how = login_how()
    except LoginError:
        return ()
    found: list[Path] = []
    for item, _name in _every_item(how):
        env = _item_env(how, item)
        named = env.get(paths.RLX_HOME_ENV) or env.get(paths.HOME_ENV_VAR)
        if named:
            found.append(paths.expand_user(Path(named)))
    return tuple(found)


def _item_env(how: How, item: Path) -> dict[str, str]:
    """The variables ``item`` gives the service (:func:`_body_env`); ``{}`` for one that cannot
    be read."""
    body = _bytes_or_none(item)
    return {} if body is None else _body_env(how, body)


def _every_item(how: How) -> list[tuple[Path, str]]:
    """Every home's rlx login item in place, with the label (unit, task) it is loaded by: the
    default home's and each named one's (``.<8 hex>``, ``rlx-<8 hex>.service``,
    ``rlx-<8 hex>``)."""
    found: list[tuple[Path, str]] = []
    if how == "launchd":
        for item in sorted(launch_agents_dir().glob(f"{LABEL}*.plist")):
            name = item.name.removesuffix(".plist")
            if name == LABEL or _NAMED_SUFFIX.fullmatch(name.removeprefix(f"{LABEL}.")):
                found.append((item, name))
        return found
    if how == "task":
        for name in sorted(_tasks_listed() or []):
            named = _NAMED_SUFFIX.fullmatch(name.removeprefix(f"{PRODUCT_NAME}-"))
            if name != PRODUCT_NAME and not named:
                continue
            task = _task_now(name).task
            if task is None or _runs_rlxd(task):  # a name this exact, unread, is rlx's
                found.append((login_tasks_dir() / f"{name}.xml", name))
        return found
    for item in sorted(systemd_user_dir().glob(f"{PRODUCT_NAME}*.service")):
        stem = item.name.removesuffix(".service")
        named = _NAMED_SUFFIX.fullmatch(stem.removeprefix(f"{PRODUCT_NAME}-"))
        if (item.name == UNIT or named) and _ours_or_unreadable(how, item):
            found.append((item, item.name))
    return found


def _ours_or_unreadable(how: How, item: Path) -> bool:
    """:func:`_ours`, or a file named as ours that cannot be read to tell, taken for ours: a
    name this exact is rlx's (tester of #33, round 4, NEW-1)."""
    try:
        return _ours(how, item.read_bytes())
    except OSError:
        return True


def _live(how: How, name: str) -> bool:
    """Whether the OS has the item loaded (launchd) or enabled (systemd, a task) now."""
    if how == "launchd":
        return _service_manager(["launchctl", "print", f"{_domain()}/{name}"]).ok
    if how == "task":
        task = _task_now(name).task
        return task is None or task.enabled
    reply = _service_manager(["systemctl", "--user", "is-enabled", name])
    return reply.ok and reply.said.strip().splitlines()[-1:] == ["enabled"]


def _take_every_item_away(how: How, *, every: bool) -> tuple[list[TakenItem], list[str]]:
    """This home's item (booted out whether its file is there or not), then with ``every``
    every other home's (:func:`_every_item`), each as it was before; and why each file that
    stayed did. One that stays stops none of the rest from going (tester of #33, round 4,
    NIT)."""
    mine = item_path(how)
    candidates = [(mine, _item_name(how))]
    if every:
        candidates += [(path, name) for path, name in _every_item(how) if path != mine]
    taken = [
        TakenItem(path, _bytes_or_none(path), name, _live(how, name))
        for path, name in candidates
        if _in_place(how, path, name)
    ]
    stayed: list[str] = []
    try:
        _take_the_item_away(how)
    except LoginError as exc:
        stayed.append(str(exc))
    others = [gone for gone in taken if gone.path != mine]
    for gone in others:
        if how == "task":
            if (refused := _delete_task(gone.name)) is not None:
                stayed.append(refused)
                continue
            _rlxd_goes_on(_home_of(how, gone.path))
        elif _rlxd_goes_on(_home_of(how, gone.path)) is not None:
            if how == "systemd":  # that home's agents run on in its rlxd
                _service_manager(["systemctl", "--user", "disable", gone.name])
        elif how == "launchd":
            _service_manager(["launchctl", "bootout", f"{_domain()}/{gone.name}"])
        else:
            _service_manager(["systemctl", "--user", "disable", "--now", gone.name])
        try:
            gone.path.unlink(missing_ok=True)
        except OSError as exc:
            stayed.append(f"could not remove {paths.shown(gone.path)}: {exc.strerror or exc}")
    if others and how == "systemd":
        _service_manager(["systemctl", "--user", "daemon-reload"])
    return taken, stayed


def _bytes_or_none(item: Path) -> bytes | None:
    """``item``'s bytes, kept to put back; ``None`` for a file that cannot be read (``chmod
    000``), which is taken away all the same: nothing the move needs is in it."""
    try:
        return item.read_bytes()
    except OSError:
        return None


_NAMED_SUFFIX = re.compile(r"[0-9a-f]{8}")
"""A named home's tag (:func:`home_tag`)."""


def _take_the_item_away(how: How, *, keep_off: bool = False) -> str | None:
    """This home's item taken away, so nothing starts at the next login, and the rlxd the OS
    started from it stopped, unless it holds anything (:func:`_rlxd_goes_on`): it then runs on,
    as an agent of the fleet may be what it holds. Returned: what to say of one that runs on, or
    that had not finished stopping; else ``None``.

    Where it runs on, launchd's job is left loaded, as a bootout ends what it runs, and the
    unit is disabled without ``--now``. ``keep_off`` (the person's own choice, not an
    uninstall's, after which an install is on by default again) then puts the label on launchd's
    disabled list too, so nothing loads it again before :func:`register_at_login` does.

    Otherwise booted out (disabled and stopped) whether its file is there or not: a job loaded
    from a file deleted since stays loaded until logout (tester of #33). "Not loaded" is no
    failure. On macOS, waited for: ``launchctl bootout`` returns while launchd is still stopping
    the job, and rlxd's stop takes up to :data:`STOP_SECONDS` (:func:`_unloaded`)."""
    item = item_path(how)
    if how == "task" and (refused := _delete_task(task_name())) is not None:
        raise LoginError(refused)  # before rlxd is asked anything: it would start again
    goes_on = _rlxd_goes_on(None)
    still: str | None = None
    if goes_on is not None:
        still = f"{goes_on}, so it runs on; it does not start at your next login"
        if how == "launchd" and keep_off:
            _service_manager(["launchctl", "disable", _target()])
        elif how == "systemd":
            _service_manager(["systemctl", "--user", "disable", unit_name()])
    elif how == "launchd":
        _service_manager(["launchctl", "bootout", _target()])
        still = _unloaded()
    elif how == "systemd":
        _service_manager(["systemctl", "--user", "disable", "--now", unit_name()])
    else:
        still = _stopped(None)
    try:
        item.unlink(missing_ok=True)
    except OSError as exc:
        raise LoginError(f"could not remove {paths.shown(item)}: {exc.strerror or exc}") from exc
    if how == "systemd":
        _service_manager(["systemctl", "--user", "daemon-reload"])
    return still


def _delete_task(name: str) -> str | None:
    """The task ``name`` deleted, which never stops what it started: ``None``, or why it is
    still there."""
    gone = _service_manager(["schtasks", "/Delete", "/TN", name, "/F"])
    if gone.ok or _task_now(name).there is False:
        return None
    return f"Task Scheduler did not remove the task {name}: {gone.said or gone.code}"


def _rlxd_of(home: Path | None) -> Any | None:
    """The command line of the rlxd that serves ``home`` (``None``: this process's); ``None``
    where none is installed."""
    from aisquare.services import upgrade_daemons

    installed = installed_rlxd()
    if installed is None:
        return None
    return upgrade_daemons.Rlxd((str(installed),), OS_SECONDS, home=home)


def _rlxd_goes_on(home: Path | None) -> str | None:
    """Why the rlxd the OS started from a home's item runs on as that item goes, in one line:
    what it holds, an agent of the fleet or anything else but the service, or that it could not
    say. ``None`` when nothing keeps it: none runs, the OS did not start the one that does, or
    it has agreed to stop. rlxd decides (``stop_if_idle``), its look and its stop one step, so
    an agent that starts meanwhile is not ended."""
    from aisquare.services import service_rlxd
    from aisquare.services.upgrade_daemons import RlxdError

    rlxd = _rlxd_of(home)
    if rlxd is None:
        return None
    try:
        found = rlxd.command_data("status", "--json")
        if service_rlxd.service_of(found).get("at_login") is not True:
            return None
        rlxd.call("stop_if_idle", {"with_service": True})
    except RlxdError as exc:
        if exc.code == "not_running":
            return None
        if exc.code == "not_idle":
            return str(exc)
        if exc.code in ("unknown_method", "invalid_params"):
            return "an older rlxd runs, which can't say what it holds"
        return f"rlxd did not say what it holds ({exc})"
    return None


def _stopped(home: Path | None) -> str | None:
    """``None`` once no rlxd of ``home`` runs, asked every :data:`UNLOAD_POLL` seconds for
    :data:`UNLOAD_SECONDS`; else why, in one sentence. For Windows, whose Task Scheduler stops
    nothing that a deleted task started."""
    from aisquare.services import service_rlxd

    rlxd = _rlxd_of(home)
    deadline = time.monotonic() + UNLOAD_SECONDS
    while rlxd is not None and (found := rlxd.daemon_status()) is not None:
        if service_rlxd.service_of(found).get("at_login") is not True:
            return None  # one the person started, which no item here ever ran
        if time.monotonic() >= deadline:
            return f"rlxd was still stopping {UNLOAD_SECONDS:.0f} s after it was told to"
        time.sleep(UNLOAD_POLL)
    return None


def _home_of(how: How, item: Path) -> Path:
    """The home an item in place runs for: the one it names, else this account's default."""
    env = _item_env(how, item)
    named = env.get(paths.RLX_HOME_ENV) or env.get(paths.HOME_ENV_VAR)
    if named:
        return paths.expand_user(Path(named))
    unnamed = {
        name: value
        for name, value in os.environ.items()
        if name not in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR)
    }
    return paths.home_of(unnamed, user_home=_account_home())[0]


def _unloaded() -> str | None:
    """``None`` once ``launchctl print`` no longer finds this home's label, asked every
    :data:`UNLOAD_POLL` seconds for :data:`UNLOAD_SECONDS`; else why, in one sentence."""
    deadline = time.monotonic() + UNLOAD_SECONDS
    while _service_manager(["launchctl", "print", _target()]).ok:
        if time.monotonic() >= deadline:
            return (
                f"launchd still had {label()} loaded {UNLOAD_SECONDS:.0f} s after it was told to "
                "stop it: the service may still be stopping"
            )
        time.sleep(UNLOAD_POLL)
    return None


def refresh_the_item() -> bool:
    """An item that is there and ours rewritten as it would be written now (a new path to rlx,
    a new PATH), and never one made; whether it changed. Never raises: a refresh that cannot
    be done leaves the item as it was. A loaded LaunchAgent takes the new file at its next load:
    reloading it would stop the service.

    A named home's places stay as the item holds them where this shell sets none, and take the
    value it sets (:func:`item_body`'s ``kept``): ``rlx service start``, the upgrade's ``service
    refresh`` and ``rlx init`` run from a shell that names the home by ``RLX_HOME`` alone left
    an item that started the service on the default home's tmux server and ``~/.claude`` at
    the next login (RB1b of 0.10.2)."""
    try:
        how = login_how()
        item = item_path(how)
        if how == "task":
            return _refresh_the_task(item)
        if not item.is_file() or config_unreadable() is not None:
            return False
        old = item.read_bytes()
        new = item_body(how, kept=_places_in(how, old) if _ours(how, old) else None)
    except (LoginError, OSError):
        return False
    if old == new or not _ours(how, old):
        return False
    try:
        _write_item(item, new)
    except LoginError:
        return False
    if how == "systemd":
        _service_manager(["systemctl", "--user", "daemon-reload"])
    return True


def _refresh_the_task(item: Path) -> bool:
    """:func:`refresh_the_item` for a logon task: made again from today's text where that is not
    the text it was made from, and kept off where the person turned it off in Task Scheduler,
    as making a task again turns it on."""
    if config_unreadable() is not None:
        return False
    now = _task_now(task_name())
    if now.task is None or not _runs_rlxd(now.task):
        return False  # not there, not rlx's, or not to be read: left as it is
    old = _bytes_or_none(item)
    new = item_body("task", kept=None if old is None else _places_in("task", old))
    if old is not None and _turned_off(old) == _turned_off(new):
        return False  # the same but for its switch, which is the person's
    if not now.task.enabled:
        new = _turned_off(new)
    _write_item(item, new)
    return _make_task(task_name(), item).ok


def register_by_default(*, by_installer: bool = False) -> str:
    """``rlx init``'s step, and the installers' (``rlx service install --if-undecided``): add the
    item while nothing was chosen, for the default home only, and not under CI unless an
    installer asks (installing is the person's act); refresh it otherwise. What to say of it.
    Raises only what ``save_config`` raises for the choice."""
    try:
        login_how()
    except NotHere as exc:
        return f"the {PRODUCT_NAME} service does not start at login: {exc}"
    except LoginError:
        pass  # said below, from how it stands
    unreadable = config_unreadable()
    if unreadable is not None:
        # The choice cannot be read, so it cannot be told from no choice: nothing is added,
        # refreshed or taken away (tester of #33, B1).
        return f"the {PRODUCT_NAME} service's login item was left as it is: {unreadable}"
    if read_choice() is not None:
        refresh_the_item()
        return state_line(at_login_state())
    named = _named_home()
    if named is not None:
        return (
            f"the {PRODUCT_NAME} service was not set to start at login: this home is named by "
            f"{_named_by()}, and a named home gets a login item only when asked"
            + prog.shell_advice(f" (`{prog.words('service', 'install')}`)")
        )
    if _under_ci() and not by_installer:
        return (
            f"the {PRODUCT_NAME} service was not set to start at login: CI is set, and a CI run "
            "adds no login item unless asked"
            + prog.shell_advice(f" (`{prog.words('service', 'install')}`)")
        )
    if _off_in_login_items():
        # Turned off in Login Items: an install never takes it off launchd's disabled list, nor
        # starts it; a person's off stays off (the manager's ruling (a) on #876).
        return (
            f"the {PRODUCT_NAME} service was not set to start at login: it is "
            f"{OFF_IN_LOGIN_ITEMS}, and an install leaves it off"
        )
    try:
        done = register_at_login()
    except LoginError as exc:
        return f"the {PRODUCT_NAME} service does not start at login: {exc}"
    return "; ".join((state_line(done.state), *done.notes))


def decline_by_default() -> str:
    """``rlx init --no-service``'s step, and so the installers' ``--no-service``: record that the
    person said no while nothing was chosen, so a later init, installer or ``--if-undecided``
    never adds the item (the manager's ruling on #33). A choice already made is left as it is:
    the switch and ``rlx service uninstall`` turn it off. Native Windows and an unreadable
    ``config.toml`` record nothing. What to say of it. Raises only what ``save_config`` raises."""
    try:
        login_how()
    except NotHere as exc:
        return f"the {PRODUCT_NAME} service does not start at login: {exc}"
    except LoginError:
        pass  # said below, from how it stands
    unreadable = config_unreadable()
    if unreadable is not None:
        return f"the {PRODUCT_NAME} service's login item was left as it is: {unreadable}"
    if read_choice() is None:
        _keep_the_choice(False)
        return (
            f"the {PRODUCT_NAME} service does not start at login: --no-service, kept for later "
            "runs" + prog.shell_advice(f" (`{prog.words('service', 'install')}` turns it on)")
        )
    return state_line(at_login_state())


def record_from_the_item() -> str:
    """``rlx init --reinit --yes`` replaced a ``config.toml`` it could not read, and no choice
    could be read from its text: for the default home, the choice recorded as the OS has it,
    the item in place being on and none being off, so no later init adds one the person had
    turned off (tester of #33, round 2). Nothing is added or taken away. What to say of it."""
    try:
        how = login_how()
    except LoginError:
        return state_line(at_login_state())
    # The default home's alone: a named one never gets an item by itself, so nothing about it
    # needs protecting, and its reset stays the defaults it asked for.
    if _named_home() is None and read_choice() is None and config_unreadable() is None:
        _keep_the_choice(_in_place(how, item_path(how), _item_name(how)))
    return state_line(at_login_state())


def starts_at_login() -> bool:
    """Whether the OS starts the service at this user's next login (:func:`at_login_state`'s
    ``on``): an install, an upgrade and the home's move start it now as well, as that login
    would, so the tray shows now and not only after it (SV1). ``False`` where it cannot be
    told, and so where the person turned it off: in rlx, in Login Items, or by removing the
    item."""
    try:
        return at_login_state().on
    except Exception:  # one unreadable state is no start, never a failed install
        return False


def meant_to_run() -> bool:
    """Whether the service is meant to run now (SV2): it starts at login (:func:`starts_at_login`),
    or it is on by default (:func:`on_by_default`). asq's start starts it then
    (``service_host.start_when_meant``), as an install, an update and the home's move do. Never
    one the person turned off: off in rlx, in Login Items, its unit disabled, or its item removed
    outside rlx while the choice says on; never a named home's that nobody asked for. ``False``
    where it cannot be told, and where it cannot start at login at all (native Windows)."""
    return starts_at_login() or on_by_default()


def on_by_default() -> bool:
    """Whether nothing was chosen on the default home, where the service is on by default and no
    login item is set up yet (SV2): the installers' step adds its item; until then an update, the
    home's move and asq's start start it directly. Said only where the OS has login items and the
    choice can be read (:data:`NEVER_ON`, :func:`at_login_state`), never on a named home, where
    nobody asked for it (whose OS is not read for it), nor where its label is turned off in Login
    Items (:func:`_off_in_login_items`); ``False`` where it cannot be told."""
    try:
        return (
            _named_home() is None
            and at_login_state().why_off == NEVER_ON
            and not _off_in_login_items()  # its label turned off, its item since removed
        )
    except Exception:  # one unreadable state is no start
        return False


def state_line(state: AtLogin) -> str:
    """How it stands, in one line for a person."""
    if state.on and state.where is not None:
        return f"the {PRODUCT_NAME} service starts at login ({state.where})"
    return f"the {PRODUCT_NAME} service does not start at login: {state.why_off}"


# --- starting it through the OS ------------------------------------------------------------------


def start_through_the_os() -> bool:
    """Ask the OS to start the service from this home's item, when the item is there, ours and
    not turned off, so the service that holds S1's lock is the one the OS supervises, not a copy
    it does not know. Whether the OS took the request; the caller waits for the service.

    A LaunchAgent launchd has not loaded (one put back after an upgrade that did not move,
    :func:`put_back`, or written away from the Mac) is loaded, which starts it (``RunAtLoad``);
    one loaded is kickstarted. Away from a login session at the Mac the load fails, and the
    caller starts the service itself."""
    try:
        how = login_how()
        if how == "task":
            task = _task_now(task_name()).task
            if task is None or not task.enabled or not _runs_rlxd(task):
                return False
            return _service_manager(["schtasks", "/Run", "/TN", task_name()]).ok
        item = item_path(how)
        if not item.is_file() or not _ours(how, item.read_bytes()):
            return False
    except (LoginError, OSError):
        return False
    if _turned_off_by_the_os(how) is not None:
        return False
    if how == "launchd":
        if not _service_manager(["launchctl", "print", _target()]).ok:
            return _service_manager(["launchctl", "bootstrap", _domain(), str(item)]).ok
        return _service_manager(["launchctl", "kickstart", _target()]).ok
    return _service_manager(["systemctl", "--user", "start", unit_name()]).ok


def start_by_the_task() -> bool:
    """:func:`start_through_the_os` on native Windows, where what its logon task starts is rlxd
    itself; ``False`` elsewhere, where the OS is asked by whoever starts the service."""
    return not the_service_runs_here() and start_through_the_os()


def the_service_runs_here() -> bool:
    """Whether the rlx service, rlx's Python one, runs on this OS: not on native Windows, whose
    logon task starts rlxd alone (``service_host.NOT_HERE``). There "it starts at login" is said
    of rlxd, and no service is started for it."""
    return _platform() != "win32"


def wait_for(found: Callable[[], T | None], timeout: float) -> T | None:
    """``found()`` asked every tenth of a second until it answers, for ``timeout`` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        value = found()
        if value is not None or time.monotonic() >= deadline:
            return value
        time.sleep(0.1)


# --- Linux: lingering ----------------------------------------------------------------------------


def _user() -> str:
    import getpass

    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return ""


def lingering() -> bool | None:
    """Whether systemd keeps this user's services running with nobody logged in; ``None`` when
    it cannot say."""
    reply = _service_manager(["loginctl", "show-user", _user(), "--property=Linger", "--value"])
    if not reply.ok:
        return None
    return reply.said.strip().lower() == "yes"


def turn_lingering_on() -> str:
    """Asked for, and only then: ``loginctl enable-linger`` for this user, a system-level choice
    (its services run from boot, with nobody logged in). What to say of it."""
    reply = _service_manager(["loginctl", "enable-linger", _user()])
    if reply.ok:
        return "it runs with nobody logged in too (systemd's lingering, for your user)"
    return f"lingering stays off: loginctl said {reply.said or reply.code}"


# --- the desktop session, as systemd's user manager has it now (SV3) ----------------------------

_ENV_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")


def manager_environment() -> dict[str, str] | None:
    """What systemd's user manager gives the services it starts, as it stands now (``systemctl
    --user show-environment``). A desktop adds its display and session bus there as it starts
    (KDE Plasma and GNOME do), so a service systemd started before the desktop, at login or at
    boot with lingering, has none of them in its own environment, and finds them here (SV3).
    ``None`` where it cannot be read."""
    reply = _service_manager(["systemctl", "--user", "show-environment"])
    if not reply.ok:
        return None
    found: dict[str, str] = {}
    for line in reply.said.splitlines():
        matched = _ENV_LINE.match(line)
        if matched is not None:
            found[matched.group(1)] = _unquoted(matched.group(2))
    return found


def _unquoted(value: str) -> str:
    """A value as ``show-environment`` prints it: as it is, or quoted as a shell reads it back,
    ``$'…'`` with C escapes or ``'…'``, when it holds a character a shell would act on. The
    escapes are bytes (systemd writes a character outside ASCII as its UTF-8 bytes, ``\\303\\251``,
    or as it is), read back as UTF-8; bytes that are not UTF-8 are kept as Python keeps a
    filename's (``surrogateescape``), so the child gets them back as they were."""
    if len(value) >= 3 and value.startswith("$'") and value.endswith("'"):
        raw = _C_ESCAPE.sub(_c_unescaped, value[2:-1].encode("utf-8", "surrogateescape"))
        return raw.decode("utf-8", "surrogateescape")
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1]
    return value


_C_ESCAPE = re.compile(rb"\\(?:x([0-9A-Fa-f]{1,2})|([0-7]{1,3})|(.))", re.DOTALL)
_C_NAMED = {
    b"a": b"\a",
    b"b": b"\b",
    b"e": b"\x1b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
}


def _c_unescaped(found: re.Match[bytes]) -> bytes:
    """One C escape of ``$'…'``, as the byte it stands for: ``\\xHH``, ``\\OOO``, a named one
    (``\\n``), or the character after the backslash (``\\\\``, ``\\'``)."""
    hexa, octal, other = found.groups()
    if hexa is not None:
        return bytes([int(hexa, 16)])
    if octal is not None:
        return bytes([int(octal, 8) & 0xFF])
    return _C_NAMED.get(other, other)


def bus_name_owned(address: str, name: str) -> bool | None:
    """Whether ``name`` has an owner on the D-Bus bus at ``address``: one ``busctl`` call, the
    tray's cheap look for a StatusNotifierWatcher between its tries (SV3), so no Python
    process is started to ask. ``None`` where busctl cannot say: none installed, or the bus
    not answering."""
    reply = _service_manager(
        [
            "busctl",
            f"--address={address}",
            "call",
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            "s",
            name,
        ]
    )
    words = reply.said.split() if reply.ok else []
    if len(words) >= 2 and words[0] == "b" and words[1] in ("true", "false"):
        return words[1] == "true"
    return None


__all__ = [
    "LABEL",
    "RLXD_ARGS",
    "RUN_ARGS",
    "TAKEN_AWAY_BY_THE_OS",
    "UNIT",
    "AtLogin",
    "Autostart",
    "ConfigUnreadable",
    "LoginError",
    "NotHere",
    "OsReply",
    "Registered",
    "Taken",
    "at_login_state",
    "bus_name_owned",
    "config_unreadable",
    "decline_by_default",
    "entry_point",
    "forget_at_login",
    "home_tag",
    "homes_named_by_items",
    "installed_rlxd",
    "item_path",
    "items_in_place",
    "label",
    "lingering",
    "login_how",
    "manager_environment",
    "meant_to_run",
    "named_home",
    "not_an_install",
    "on_by_default",
    "place_env",
    "plist_bytes",
    "put_back",
    "read_choice",
    "reconcile_the_choice",
    "record_from_the_item",
    "refresh_the_item",
    "register_at_login",
    "register_by_default",
    "service_argv",
    "service_env",
    "start_through_the_os",
    "starts_at_login",
    "state_line",
    "turn_lingering_on",
    "unit_name",
    "unit_text",
    "unregister_at_login",
    "wait_for",
]
