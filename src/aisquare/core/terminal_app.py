"""The person's own terminal app, found on each OS while ``[tray] terminal`` is unset (#94, the
owner's sandbox feedback D).

The tray's *Open rlx* starts rlx in it (``services.tray.terminal_argv``), and App settings ▸
Tray shows it as *Open rlx in*'s first choice, ``Detected: <app>``. An app named there wins.
Found from what each OS keeps, with no network, no prompt and no window opened:

- macOS: the terminal rlx was last opened in, which asq remembers as it opens
  (:func:`remember`): the app's own variable, ``TERM_PROGRAM`` or ``__CFBundleIdentifier``.
  Else the first installed of :data:`MAC_APPS`: Ghostty, iTerm2, WezTerm, kitty, Alacritty,
  Warp, then Terminal, which every Mac has.
- Linux: ``$TERMINAL`` (as asq last saw it, when the service's own environment has none);
  on a KDE desktop, KDE's ``TerminalApplication`` (kdeglobals); ``xdg-terminal-exec``;
  Konsole on a KDE desktop, its default; Debian's ``x-terminal-emulator``; GNOME's default
  terminal (gsettings); KDE's ``TerminalApplication`` elsewhere; then the first installed of
  :data:`LINUX_TERMINALS`.
- Windows: the terminal Windows' settings name as the default (``HKCU\\Console\\%%Startup``),
  else Windows Terminal when installed, else the console host.
- WSL: the Windows side's, read through WSL's interop (``reg.exe``).

Only the tray's *Open rlx* opens a terminal app (``core.spawn.SEAMS`` has one such seam,
``services.tray._spawn_terminal``), and it does so on macOS and Linux: Windows and WSL have no
tray, so there it is what Settings shows.

Every read of the machine goes through a :class:`System`: the tests give each OS a fake one
(its environment, app folders, commands and registry), and the suite runs no real command
here (``tests/conftest.py::no_real_tray``).
"""

from __future__ import annotations

import configparser
import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

ASK_SECONDS = 3.0
"""How long one of the OS's own tools (``gsettings``, ``reg.exe``) may take to answer: they
read a local file or the registry, so a slower one is a stuck one, and the terminal is found
without it."""

MEMORY_NAME = "terminal.json"
"""What asq remembers of the terminal it was opened in, under the home's cache folder."""


# --- macOS ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MacApp:
    """One terminal app a Mac may have, and how it shows in the shells it runs."""

    name: str
    """What Settings shows."""
    app: str
    """Its bundle's name under ``/Applications`` (``iTerm`` for iTerm2), which ``open -a``
    takes."""
    bundle: str
    """Its ``CFBundleIdentifier``, which LaunchServices sets as ``__CFBundleIdentifier`` in
    the environment of what it starts."""
    term_program: str | None = None
    """The ``TERM_PROGRAM`` it sets in its shells, if any."""
    variable: str | None = None
    """A variable it sets in each of its shells, its own: read before ``TERM_PROGRAM``, which a
    terminal started from another's shell can leave as that one's."""
    script_args: tuple[str, ...] | None = None
    """``None``: ``open -a`` on a ``.command`` file runs it there, as it is (the app's
    Info.plist takes shell scripts, and it runs one with no question). Else what goes before the
    script in ``open -na <app> --args …``, a new instance started with it as its command: the
    app takes no script, asks before it runs one, or can drop one it is opened with."""


MAC_APPS: tuple[MacApp, ...] = (
    # Opened with a script, Ghostty asks "Allow Ghostty to execute…?" every time, by design
    # (1.2.0, GH-8442); `open -na Ghostty.app --args -e <command>` is its documented way.
    MacApp(
        "Ghostty", "Ghostty", "com.mitchellh.ghostty", "ghostty", "GHOSTTY_RESOURCES_DIR", ("-e",)
    ),
    MacApp("iTerm2", "iTerm", "com.googlecode.iterm2", "iTerm.app", "ITERM_SESSION_ID"),
    # WezTerm acts on an opened file only once it has finished launching, which AppKit's
    # open-file message comes before: a script opened in a WezTerm not yet running is lost.
    MacApp(
        "WezTerm", "WezTerm", "com.github.wez.wezterm", "WezTerm", "WEZTERM_PANE", ("start", "--")
    ),
    # kitty sets no TERM_PROGRAM; its launch action for a script asks first (confirm-always).
    MacApp("kitty", "kitty", "net.kovidgoyal.kitty", None, "KITTY_WINDOW_ID", ()),
    # Alacritty sets no TERM_PROGRAM, and its Info.plist claims no document type at all.
    MacApp("Alacritty", "Alacritty", "org.alacritty", None, "ALACRITTY_WINDOW_ID", ("-e",)),
    # Warp runs an opened .command whose owner may execute it: the script is 0700.
    MacApp("Warp", "Warp", "dev.warp.Warp-Stable", "WarpTerminal"),
    MacApp("Terminal", "Terminal", "com.apple.Terminal", "Apple_Terminal"),
)
"""The terminals looked for on a Mac with none remembered, in the order the owner gave
(Ghostty, iTerm2, WezTerm, kitty, Alacritty, Warp, then Terminal). Each bundle id,
``TERM_PROGRAM`` and way to run a script was read from the app's own source or Info.plist
(#94)."""

MAC_APP_FOLDERS = (
    "/Applications",
    "/Applications/Utilities",
    "/System/Applications/Utilities",
    "~/Applications",
)
"""Where an app is looked for: the Mac's own folders, Terminal's among them, and the person's."""


def mac_app(name: str) -> MacApp | None:
    """The app ``name`` names, as Settings or ``open -a`` say it (``iTerm2`` or ``iTerm``), or
    by its bundle's path (``/Applications/Ghostty.app``); ``None`` for any other."""
    wanted = PurePosixPath(name.strip()).name.removesuffix(".app").casefold()
    for app in MAC_APPS:
        if wanted in (app.name.casefold(), app.app.casefold()):
            return app
    return None


def mac_app_in(env: Mapping[str, str]) -> MacApp | None:
    """The terminal app this environment's shell runs in, if it is one of :data:`MAC_APPS`:
    its own variable, then ``TERM_PROGRAM``, then ``__CFBundleIdentifier``. ``None`` for any
    other, an editor's terminal (VS Code's) among them, which opens no ``.command``."""
    for app in MAC_APPS:
        if app.variable and env.get(app.variable):
            return app
    program = env.get("TERM_PROGRAM", "")
    for app in MAC_APPS:
        if app.term_program and program == app.term_program:
            return app
    bundle = env.get("__CFBundleIdentifier", "")
    for app in MAC_APPS:
        if bundle == app.bundle:
            return app
    return None


def mac_open_argv(choice: str, script: Path) -> list[str]:
    """``open`` running ``script`` in the app ``choice`` names: ``open -a`` for one that runs a
    ``.command`` file, a new instance started with it for one that does not, and ``open -a``
    for any app rlx does not know."""
    app = mac_app(choice)
    named = choice.strip()
    target = named if app is None or "/" in named else app.app  # a bundle's path, as given
    if app is None or app.script_args is None:
        return ["open", "-a", target, str(script)]
    return ["open", "-na", target, "--args", *app.script_args, str(script)]


# --- Linux ---------------------------------------------------------------------------------------

LINUX_TERMINALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("x-terminal-emulator", ("-e",)),
    ("gnome-terminal", ("--",)),
    ("konsole", ("-e",)),
    ("xfce4-terminal", ("-x",)),
    ("kitty", ()),
    ("alacritty", ("-e",)),
    ("foot", ()),
    ("wezterm", ("start", "--")),
    ("xterm", ("-e",)),
)
"""The terminals Linux falls back on, in order, once nothing names the person's own, each with
what goes before the command it runs. One named on its own (a choice, ``$TERMINAL``, GNOME's
or KDE's) is run that way; any other is given ``-e``."""

XDG_TERMINAL_EXEC = "xdg-terminal-exec"
"""The proposed XDG default-terminal launcher: it starts the person's preferred terminal."""
XDG_PRINT_ID = "--print-id"
"""Its option that names that terminal and starts none (Vladimir-csp's, v0.13.0 on)."""

GNOME_TERMINAL_SCHEMA = "org.gnome.desktop.default-applications.terminal"
"""GNOME's default terminal: its ``exec`` key names the program, ``exec-arg`` what goes
before the command. Deprecated in gsettings-desktop-schemas, and GIO itself no longer reads it
(it tries ``xdg-terminal-exec`` first, found above), but a person may still have set it: it
counts only when it names a terminal that is installed."""

KDE_DEFAULT = "konsole"
"""What KDE opens when its settings name no terminal (KIO's ``KTerminalLauncherJob``)."""


def linux_lead(words: Sequence[str], *, after: tuple[str, ...] = ("-e",)) -> list[str]:
    """``words`` (a terminal and its own arguments) and what goes before the command it runs.
    A terminal named alone takes its own (:data:`LINUX_TERMINALS`), or ``-e``; one named with
    arguments of its own takes ``after``: ``-e`` for ``$TERMINAL`` and KDE's, which name the
    command that ``-e <command>`` follows, none for a choice made in Settings, which says it
    all."""
    if len(words) == 1:
        return [*words, *dict(LINUX_TERMINALS).get(PurePosixPath(words[0]).name, ("-e",))]
    return [*words, *after]


# --- Windows -------------------------------------------------------------------------------------

CONSOLE_STARTUP = r"HKCU\Console\%%Startup"
"""Where Windows keeps the default terminal app (Settings ▸ For developers ▸ Terminal)."""

WINDOWS_TERMINALS = {
    "{E12CFF52-A866-4C77-9A90-F570A7AA2C6B}": "Windows Terminal",
    "{86633F1F-6454-40EC-89CE-DA4EBA977EE2}": "Windows Terminal Preview",
}
"""``DelegationTerminal``'s values, by the terminal each names (microsoft/terminal's package
manifests)."""

CONHOST_CLSID = "{B23D10C0-E52E-411E-9D5B-C09FDF709C7D}"
DEFAULT_CLSID = "{00000000-0000-0000-0000-000000000000}"
"""*Let Windows decide*: Windows Terminal on Windows 11 22H2 and later, where it is installed.
Either value set to it, or to the console host's, decides for both
(``DelegationConfig.hpp``)."""

CONSOLE_HOST = "Windows Console Host"
WINDOWS_TERMINAL = "Windows Terminal"


# --- what was found ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Found:
    """The person's terminal: its name, as Settings shows it, and how to open rlx in it."""

    name: str
    source: str
    """Where it was found, in words: for the tests and the log."""
    app: MacApp | None = None
    """macOS: the app."""
    lead: tuple[str, ...] = ()
    """Linux: the command, up to the command it runs (``("foot", "-e")``)."""


@dataclass(frozen=True)
class System:
    """What finding the terminal reads of the machine, each a seam the tests fake."""

    env: Mapping[str, str]
    which: Callable[[str], str | None]
    ask: Callable[[Sequence[str]], str | None]
    """A command's standard output, ``None`` when it could not run or failed."""
    read: Callable[[str], str | None]
    """A file's text, ``None`` when there is none to read."""
    exists: Callable[[str], bool]
    realpath: Callable[[str], str]
    registry: Callable[[], Mapping[str, str]]
    """Windows: the values under :data:`CONSOLE_STARTUP`."""
    memory: str | None = None
    """Where :func:`remember` keeps what asq last saw."""
    wsl: bool = False
    home: str | None = None
    """The person's home folder, for ``~/Applications`` and KDE's ``~/.config``; ``None``
    reads none of them. A macOS or Linux path, as each is built here: a string, so a test of
    either reads the same on Windows."""

    @classmethod
    def here(
        cls,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] | None = None,
    ) -> System:
        """This machine's (``env`` and ``which`` as given, when given)."""
        source = os.environ if env is None else env
        home = source.get("HOME") or source.get("USERPROFILE")
        return cls(
            env=source,
            which=which or shutil.which,
            ask=_ask,
            read=_read,
            exists=os.path.exists,
            realpath=os.path.realpath,
            registry=_console_startup,
            memory=str(memory_path()),
            wsl=sys.platform.startswith("linux") and _in_wsl(source),
            home=home or None,
        )


def memory_path() -> Path:
    from aisquare.core import paths

    return paths.cache_dir() / MEMORY_NAME


def detect(platform: str = sys.platform, system: System | None = None) -> Found | None:
    """The person's terminal on ``platform``, ``None`` when nothing names one."""
    here = System.here() if system is None else system
    if platform == "darwin":
        return _on_macos(here)
    if platform == "win32":
        return _on_windows(here.registry(), bool(here.which("wt.exe")))
    if here.wsl:
        return _on_wsl(here)
    return _on_linux(here)


def described(found: Found | None, system: System | None = None) -> str | None:
    """What Settings shows for ``found``: ``Detected: <app>``, ``None`` for nothing found. For
    ``xdg-terminal-exec``, the app it would start, where it can say (:func:`_xdg_terminal`)."""
    if found is None:
        return None
    name = found.name
    if found.source == XDG_TERMINAL_EXEC:
        name = _xdg_terminal(System.here() if system is None else system) or name
    return f"Detected: {name}"


def _xdg_terminal(system: System) -> str | None:
    """The terminal ``xdg-terminal-exec`` would start, named by its own ``--print-id`` (its
    desktop entry: ``org.gnome.Ptyxis.desktop`` is Ptyxis). Asked only of a program whose text
    names that option (v0.13.0 on): an older one takes the option for a command to run, in a
    terminal it opens. Only Settings asks: Open rlx runs ``xdg-terminal-exec`` itself."""
    program = system.which(XDG_TERMINAL_EXEC)
    text = system.read(program) if program else None
    if not program or not text or XDG_PRINT_ID not in text:
        return None
    said = (system.ask([program, XDG_PRINT_ID]) or "").strip().splitlines()
    entry = said[0].strip().split(":", 1)[0].removesuffix(".desktop") if said else ""
    return entry.rsplit(".", 1)[-1] or None


def _remembered(system: System) -> dict[str, str]:
    return _memory_in(system.read(system.memory) if system.memory else None)


def _memory_in(text: str | None) -> dict[str, str]:
    """What :func:`remember` kept, from its file's text: nothing for an odd one."""
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): value for key, value in data.items() if isinstance(value, str)}


def _on_macos(system: System) -> Found | None:
    remembered = _remembered(system).get("bundle", "")
    for app in MAC_APPS:
        if app.bundle == remembered and _installed(system, app):
            return Found(app.name, "the terminal rlx was last opened in", app=app)
    for app in MAC_APPS:
        if _installed(system, app):
            return Found(app.name, "installed", app=app)
    return None


def _installed(system: System, app: MacApp) -> bool:
    for folder in MAC_APP_FOLDERS:
        if folder.startswith("~/"):
            if system.home is None:
                continue
            base = PurePosixPath(system.home, folder.removeprefix("~/"))
        else:
            base = PurePosixPath(folder)
        if system.exists(str(base / f"{app.app}.app")):
            return True
    return False


def _on_linux(system: System) -> Found | None:
    env = system.env
    terminal = env.get("TERMINAL", "").strip() or _remembered(system).get("TERMINAL", "").strip()
    with contextlib.suppress(ValueError):  # a quote left open names nothing
        words = shlex.split(terminal)
        if words:
            name = PurePosixPath(words[0]).name
            return Found(name, "$TERMINAL", lead=tuple(linux_lead(words)))
    on_kde = "KDE" in env.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    if on_kde:
        # KDE's own setting before xdg-terminal-exec (SV3): System Settings ▸ Default
        # Applications writes it, and an xdg-terminal-exec that does not read it would open
        # another terminal than the one the person picked there.
        found = _kde(system)
        if found is not None:
            return found
    if system.which(XDG_TERMINAL_EXEC):
        return Found(XDG_TERMINAL_EXEC, XDG_TERMINAL_EXEC, lead=(XDG_TERMINAL_EXEC,))
    if on_kde and system.which(KDE_DEFAULT):  # what KDE opens with no terminal picked (SV3)
        return Found(KDE_DEFAULT, "KDE's default", lead=tuple(linux_lead([KDE_DEFAULT])))
    emulator = system.which("x-terminal-emulator")
    if emulator:
        real = PurePosixPath(system.realpath(emulator)).name.removesuffix(".wrapper")
        return Found(real, "x-terminal-emulator", lead=("x-terminal-emulator", "-e"))
    settings = (_gnome,) if on_kde else (_gnome, _kde)
    for read in settings:  # the desktop's own first: GNOME's key holds a default on KDE too
        found = read(system)
        if found is not None:
            return found
    for name, lead in LINUX_TERMINALS:
        if system.which(name):
            return Found(name, "installed", lead=(name, *lead))
    return None


def _gnome(system: System) -> Found | None:
    """GNOME's default terminal, when ``gsettings`` names one that is installed."""
    if not system.which("gsettings"):
        return None
    named = _gsetting(system, "exec")
    if not named:
        return None
    with contextlib.suppress(ValueError):
        words = shlex.split(named)
        if words and system.which(words[0]):
            name = PurePosixPath(words[0]).name
            if len(words) == 1 and name in dict(LINUX_TERMINALS):
                lead = linux_lead(words)
            else:  # one rlx does not know: what GNOME says goes before the command
                arg = _gsetting(system, "exec-arg")
                lead = [*words, *([arg] if arg else ["-e"])]
            return Found(name, "GNOME's settings", lead=tuple(lead))
    return None


def _gsetting(system: System, key: str) -> str:
    said = system.ask(["gsettings", "get", GNOME_TERMINAL_SCHEMA, key]) or ""
    with contextlib.suppress(ValueError):
        words = shlex.split(said.strip())  # gsettings quotes a string: 'gnome-terminal'
        return words[0] if len(words) == 1 else ""
    return ""


def _kde(system: System) -> Found | None:
    """KDE's ``TerminalApplication`` (System Settings ▸ Default Applications), when it names
    one that is installed."""
    config = system.env.get("XDG_CONFIG_HOME") or (
        str(PurePosixPath(system.home, ".config")) if system.home else ""
    )
    if not config:
        return None
    text = system.read(str(PurePosixPath(config, "kdeglobals")))
    if not text:
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",))
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    named = (  # [$e]: KDE's mark for a value it expands as a shell would
        parser.get("General", "TerminalApplication", fallback="")
        or parser.get("General", "TerminalApplication[$e]", fallback="")
    ).strip()
    with contextlib.suppress(ValueError):
        words = shlex.split(named)
        if words and system.which(words[0]):
            name = PurePosixPath(words[0]).name
            return Found(name, "KDE's settings", lead=tuple(linux_lead(words)))
    return None


def _on_windows(startup: Mapping[str, str], windows_terminal: bool, source: str = "") -> Found:
    """Windows' default terminal app as its settings hold it; for *Let Windows decide* (or no
    setting), Windows Terminal where it is installed, else the console host."""
    values = [
        startup.get(name, "").strip().upper() or DEFAULT_CLSID
        for name in ("DelegationConsole", "DelegationTerminal")
    ]
    if CONHOST_CLSID in values:
        return Found(CONSOLE_HOST, f"Windows' default terminal{source}")
    named = WINDOWS_TERMINALS.get(values[1])
    if named is not None and DEFAULT_CLSID not in values:
        return Found(named, f"Windows' default terminal{source}")
    if windows_terminal:
        return Found(WINDOWS_TERMINAL, f"installed{source}")
    return Found(CONSOLE_HOST, f"Windows' own console{source}")


def _on_wsl(system: System) -> Found | None:
    """The Windows side's choice, through WSL's interop (``reg.exe``); ``None`` when no
    Windows program is reachable from here. Windows Terminal's ``wt.exe`` is an execution
    alias, which WSL cannot run, so its being installed is read from ``PATH`` and from the
    ``WT_SESSION`` it passes into the shells it runs."""
    reg = system.which("reg.exe")
    if not reg:
        return None
    startup: dict[str, str] = {}
    for name in ("DelegationConsole", "DelegationTerminal"):
        said = system.ask([reg, "query", CONSOLE_STARTUP, "/v", name]) or ""
        for line in said.splitlines():
            words = line.split()
            if len(words) >= 3 and words[0] == name:
                startup[name] = words[-1]
    windows_terminal = bool(system.which("wt.exe") or system.env.get("WT_SESSION"))
    return _on_windows(startup, windows_terminal, ", on the Windows side")


# --- remembering ---------------------------------------------------------------------------------


def remember(
    env: Mapping[str, str] | None = None,
    platform: str = sys.platform,
    memory: Path | None = None,
) -> None:
    """asq opened in a terminal: keep what names it for the tray, which the service starts
    with no terminal's variables (macOS: the app; Linux: ``$TERMINAL``). A shell that names no
    terminal rlx knows (an editor's) leaves the last one kept. So does one behind tmux or
    screen, once one is kept: its variables are those of whichever terminal started the
    multiplexer, maybe not the one attached now (``core.terminal.multiplexed``). Best effort:
    a home that cannot be written loses only this."""
    from aisquare.core.terminal import multiplexed

    source = os.environ if env is None else env
    target = memory_path() if memory is None else memory
    if platform == "darwin":
        app = mac_app_in(source)
        if app is None:
            return
        if multiplexed(source) and _memory_in(_read(str(target))).get("bundle"):
            return
        kept = {"bundle": app.bundle}
    elif platform.startswith("linux"):
        kept = {"TERMINAL": source.get("TERMINAL", "")}
    else:
        return
    with contextlib.suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{os.getpid()}")
        temporary.write_text(json.dumps(kept) + "\n", encoding="utf-8")
        os.replace(temporary, target)


# --- the machine, for real -----------------------------------------------------------------------


def _ask(argv: Sequence[str]) -> str | None:
    """The one place finding the terminal runs a command (``core.spawn.SEAMS``): one of the
    OS's own tools that reads a setting, never a terminal. The suite replaces this
    (``tests/conftest.py::no_real_tray``)."""
    from aisquare.core import spawn

    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ASK_SECONDS,
            check=False,
            env=spawn.untraced_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _console_startup() -> dict[str, str]:
    """Windows' default terminal app, as the registry holds it (:data:`CONSOLE_STARTUP`)."""
    values: dict[str, str] = {}
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Console\%%Startup") as key:
                for name in ("DelegationConsole", "DelegationTerminal"):
                    with contextlib.suppress(OSError):
                        value, _kind = winreg.QueryValueEx(key, name)
                        values[name] = str(value)
        except OSError:
            return {}
    return values


def _in_wsl(env: Mapping[str, str]) -> bool:
    from aisquare.core.clipboard import in_wsl

    return in_wsl(env)
