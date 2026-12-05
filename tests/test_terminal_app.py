"""The person's own terminal app, found on each OS while ``[tray] terminal`` is unset (#94, the
owner's sandbox feedback D): ``core.terminal_app``.

Each OS is a fake :class:`System`: its environment, its app folders and files, the commands it
answers and its registry. No test runs a command of the OS's, reads the machine's own apps or
opens a terminal: the suite refuses ``terminal_app._ask`` (``tests/conftest.py::no_real_tray``),
and the tray's spawn seams are recorded.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Select, Static, TabbedContent
from textual.widgets._select import SelectCurrent

from aisquare.cli.ui.app import FleetApp
from aisquare.cli.ui.sidebar import AppSettingsSelected
from aisquare.cli.ui.views.app_settings import DISPLAY_TAB, PREFERENCES_TAB
from aisquare.cli.ui.views.settings_tray import (
    DEFAULT_TERMINAL,
    DETECTED_LINE,
    TrayToggle,
    detected_terminal,
)
from aisquare.core import selfcli, terminal_app
from aisquare.core.config import AppConfig, TraySettings, load_config
from aisquare.core.terminal_app import (
    CONSOLE_STARTUP,
    GNOME_TERMINAL_SCHEMA,
    MAC_APPS,
    Found,
    System,
    detect,
    mac_app_in,
    mac_open_argv,
    remember,
)
from aisquare.services import tray
from aisquare.services.tray import OPEN, Tray, TrayError, terminal_argv
from tests.test_ui_shell import drive, fleet_app, settle
from tests.test_ui_shell import no_real_tmux as _no_real_tmux

no_real_tmux = _no_real_tmux

MEMORY = "/h/.rlx/cache/terminal.json"
HOME = "/Users/me"
RLX = ["/home/me/.local/bin/rlx"]
SCRIPT = Path("/h/.rlx/service/open-rlx.command")


def fake(
    *,
    env: Mapping[str, str] | None = None,
    programs: Mapping[str, str] | Sequence[str] = (),
    answers: Mapping[tuple[str, ...], str] | None = None,
    files: Mapping[str, str] | None = None,
    links: Mapping[str, str] | None = None,
    registry: Mapping[str, str] | None = None,
    wsl: bool = False,
    asked: list[list[str]] | None = None,
) -> System:
    """A machine of the test's: ``programs`` on its PATH (a name, or a name and its path),
    ``answers`` the output of each command it answers, ``files`` its files and folders,
    ``links`` its symlinks and ``registry`` Windows' :data:`CONSOLE_STARTUP`."""
    found = (
        dict(programs) if isinstance(programs, Mapping) else {p: f"/usr/bin/{p}" for p in programs}
    )
    said = dict(answers or {})
    held = dict(files or {})

    def ask(argv: Sequence[str]) -> str | None:
        if asked is not None:
            asked.append(list(argv))
        return said.get(tuple(argv))

    return System(
        env=dict(env or {}),
        which=found.get,
        ask=ask,
        read=held.get,
        exists=lambda path: path in held,
        realpath=lambda path: (links or {}).get(path, path),
        registry=lambda: dict(registry or {}),
        memory=MEMORY,
        wsl=wsl,
        home=HOME,
    )


def apps(*names: str, folder: str = "/Applications") -> dict[str, str]:
    """App bundles, as the folder holds them."""
    return {f"{folder}/{name}.app": "" for name in names}


def remembered(bundle: str) -> dict[str, str]:
    return {MEMORY: json.dumps({"bundle": bundle})}


# --- macOS ---------------------------------------------------------------------------------------


def test_the_mac_order_is_the_owners() -> None:
    assert [app.name for app in MAC_APPS] == [
        "Ghostty",
        "iTerm2",
        "WezTerm",
        "kitty",
        "Alacritty",
        "Warp",
        "Terminal",
    ]


@pytest.mark.parametrize("first", range(len(MAC_APPS)))
def test_on_macos_the_first_installed_in_the_owners_order_is_found(first: int) -> None:
    """Every app from ``first`` on is installed: the first of them is found, so a swap of any
    two in the order fails one case."""
    installed = apps(*(app.app for app in MAC_APPS[first:]))
    found = detect("darwin", fake(files=installed))
    assert found is not None
    assert (found.name, found.source) == (MAC_APPS[first].name, "installed")


def test_on_macos_the_terminal_rlx_last_opened_in_wins_over_the_order() -> None:
    files = {**apps("Ghostty", "kitty", "Terminal"), **remembered("net.kovidgoyal.kitty")}
    found = detect("darwin", fake(files=files))
    assert found == Found("kitty", "the terminal rlx was last opened in", app=MAC_APPS[3])


def test_on_macos_a_remembered_app_since_removed_is_passed_over() -> None:
    files = {**apps("iTerm", "Terminal"), **remembered("org.alacritty")}
    found = detect("darwin", fake(files=files))
    assert found is not None
    assert (found.name, found.source) == ("iTerm2", "installed")


@pytest.mark.parametrize(
    "memory",
    ["not json", json.dumps(["com.apple.Terminal"]), json.dumps({"bundle": 7}), ""],
    ids=["not-json", "a-list", "not-a-string", "empty"],
)
def test_on_macos_an_odd_memory_is_none(memory: str) -> None:
    files = {**apps("WezTerm", "Terminal"), MEMORY: memory}
    found = detect("darwin", fake(files=files))
    assert found is not None
    assert (found.name, found.source) == ("WezTerm", "installed")


@pytest.mark.parametrize(
    ("folder", "name"),
    [
        ("/System/Applications/Utilities", "Terminal"),
        ("/Applications/Utilities", "Terminal"),
        (f"{HOME}/Applications", "Warp"),
    ],
    ids=["system-utilities", "utilities", "home-applications"],
)
def test_on_macos_an_app_is_found_in_each_of_the_macs_folders(folder: str, name: str) -> None:
    found = detect("darwin", fake(files=apps(name, folder=folder)))
    assert found is not None and found.name == name


def test_on_macos_with_no_home_no_home_folder_is_read() -> None:
    system = replace(fake(files=apps("Warp", folder=f"{HOME}/Applications")), home=None)
    assert detect("darwin", system) is None


@pytest.mark.parametrize(
    ("env", "name"),
    [
        ({"TERM_PROGRAM": "ghostty"}, "Ghostty"),
        ({"TERM_PROGRAM": "iTerm.app"}, "iTerm2"),
        ({"TERM_PROGRAM": "WezTerm"}, "WezTerm"),
        ({"TERM_PROGRAM": "WarpTerminal"}, "Warp"),
        ({"TERM_PROGRAM": "Apple_Terminal"}, "Terminal"),
        ({"GHOSTTY_RESOURCES_DIR": "/r"}, "Ghostty"),
        ({"ITERM_SESSION_ID": "w0t0p0"}, "iTerm2"),
        ({"WEZTERM_PANE": "0"}, "WezTerm"),
        ({"KITTY_WINDOW_ID": "1"}, "kitty"),
        ({"ALACRITTY_WINDOW_ID": "1"}, "Alacritty"),
        ({"__CFBundleIdentifier": "com.mitchellh.ghostty"}, "Ghostty"),
        ({"__CFBundleIdentifier": "com.googlecode.iterm2"}, "iTerm2"),
        ({"__CFBundleIdentifier": "com.github.wez.wezterm"}, "WezTerm"),
        ({"__CFBundleIdentifier": "net.kovidgoyal.kitty"}, "kitty"),
        ({"__CFBundleIdentifier": "org.alacritty"}, "Alacritty"),
        ({"__CFBundleIdentifier": "dev.warp.Warp-Stable"}, "Warp"),
        ({"__CFBundleIdentifier": "com.apple.Terminal"}, "Terminal"),
        # kitty started from Terminal's shell keeps Terminal's TERM_PROGRAM: its own wins.
        ({"TERM_PROGRAM": "Apple_Terminal", "KITTY_WINDOW_ID": "1"}, "kitty"),
        # Ghostty started from iTerm2's shell keeps iTerm2's bundle: its TERM_PROGRAM wins.
        ({"TERM_PROGRAM": "ghostty", "__CFBundleIdentifier": "com.googlecode.iterm2"}, "Ghostty"),
        # Inside tmux, the app that started it.
        ({"TERM_PROGRAM": "tmux", "__CFBundleIdentifier": "com.googlecode.iterm2"}, "iTerm2"),
    ],
)
def test_on_macos_the_app_a_shell_runs_in_is_named_by_its_environment(
    env: dict[str, str], name: str
) -> None:
    app = mac_app_in(env)
    assert app is not None and app.name == name


@pytest.mark.parametrize(
    "env",
    [
        {"TERM_PROGRAM": "vscode", "__CFBundleIdentifier": "com.microsoft.VSCode"},
        {"TERM_PROGRAM": "tmux"},
        {},
    ],
    ids=["vs-code", "tmux-alone", "nothing"],
)
def test_on_macos_an_editors_terminal_names_no_app(env: dict[str, str]) -> None:
    assert mac_app_in(env) is None


def test_asq_remembers_the_app_it_opened_in_and_an_editor_leaves_it(tmp_path: Path) -> None:
    memory = tmp_path / "cache" / "terminal.json"
    remember({"TERM_PROGRAM": "iTerm.app"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "com.googlecode.iterm2"}
    remember({"TERM_PROGRAM": "vscode"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "com.googlecode.iterm2"}
    remember({"KITTY_WINDOW_ID": "3"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "net.kovidgoyal.kitty"}
    assert [path.name for path in memory.parent.iterdir()] == ["terminal.json"], "no temp left"


def test_behind_tmux_asq_keeps_the_app_it_remembered_outside(tmp_path: Path) -> None:
    """Behind tmux the app's variables are those of whichever terminal started the server,
    which may not be the one attached now: they fill an empty memory, and change no other."""
    memory = tmp_path / "terminal.json"
    in_tmux = {"TERM_PROGRAM": "tmux", "TMUX": "/t/default,1,0"}
    remember({**in_tmux, "__CFBundleIdentifier": "net.kovidgoyal.kitty"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "net.kovidgoyal.kitty"}
    remember({**in_tmux, "__CFBundleIdentifier": "com.googlecode.iterm2"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "net.kovidgoyal.kitty"}
    remember({"TERM_PROGRAM": "iTerm.app"}, "darwin", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"bundle": "com.googlecode.iterm2"}


def test_what_asq_remembered_is_what_the_tray_finds(tmp_path: Path) -> None:
    memory = tmp_path / "terminal.json"
    remember({"__CFBundleIdentifier": "org.alacritty"}, "darwin", memory)
    system = replace(
        fake(files=apps("Ghostty", "Alacritty", "Terminal")),
        read=terminal_app._read,
        memory=str(memory),
        exists=lambda path: path.endswith(("/Ghostty.app", "/Alacritty.app", "/Terminal.app")),
    )
    found = detect("darwin", system)
    assert found is not None and found.name == "Alacritty"


def test_asq_on_linux_remembers_terminal_and_on_windows_nothing(tmp_path: Path) -> None:
    memory = tmp_path / "terminal.json"
    remember({"TERMINAL": "foot"}, "linux", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"TERMINAL": "foot"}
    remember({}, "linux", memory)
    assert json.loads(memory.read_text(encoding="utf-8")) == {"TERMINAL": ""}, "unset: kept so"
    other = tmp_path / "windows.json"
    remember({"WT_SESSION": "x"}, "win32", other)
    assert not other.exists()


def test_a_home_that_cannot_be_written_loses_only_the_memory(tmp_path: Path) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("kept", encoding="utf-8")
    remember({"TERM_PROGRAM": "iTerm.app"}, "darwin", blocker / "cache" / "terminal.json")
    assert blocker.read_text(encoding="utf-8") == "kept"
    assert [path.name for path in tmp_path.iterdir()] == ["a-file"], "nothing left behind"


def test_asq_remembers_its_terminal_as_it_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    from aisquare.cli.ui import app as ui_app

    order: list[str] = []

    class App:
        def __init__(self) -> None:
            self.unsaved: list[str] = []

        def run(self) -> None:
            order.append("run")

    monkeypatch.setattr(terminal_app, "remember", lambda: order.append("remember"))
    monkeypatch.setattr(ui_app, "FleetApp", lambda **_: App())
    ui_app.run_ui()
    assert order == ["remember", "run"]


# --- macOS: opening rlx in the app ---------------------------------------------------------------


def test_on_macos_open_a_runs_the_script_in_an_app_that_takes_scripts() -> None:
    assert mac_open_argv("iTerm2", SCRIPT) == ["open", "-a", "iTerm", str(SCRIPT)]
    assert mac_open_argv("iTerm", SCRIPT) == ["open", "-a", "iTerm", str(SCRIPT)]
    assert mac_open_argv("Terminal", SCRIPT) == ["open", "-a", "Terminal", str(SCRIPT)]
    assert mac_open_argv("Hyper", SCRIPT) == ["open", "-a", "Hyper", str(SCRIPT)], (
        "unknown: as named"
    )


@pytest.mark.parametrize(
    ("name", "argv"),
    [
        ("Ghostty", ["open", "-na", "Ghostty", "--args", "-e", str(SCRIPT)]),
        ("iTerm2", ["open", "-a", "iTerm", str(SCRIPT)]),
        ("WezTerm", ["open", "-na", "WezTerm", "--args", "start", "--", str(SCRIPT)]),
        ("kitty", ["open", "-na", "kitty", "--args", str(SCRIPT)]),
        ("Alacritty", ["open", "-na", "Alacritty", "--args", "-e", str(SCRIPT)]),
        ("Warp", ["open", "-a", "Warp", str(SCRIPT)]),
        ("Terminal", ["open", "-a", "Terminal", str(SCRIPT)]),
    ],
)
def test_on_macos_each_app_runs_rlx_with_no_question(name: str, argv: list[str]) -> None:
    """``open -a`` where the app runs an opened script as it is; started with the script where
    it asks first (Ghostty, kitty), can drop it (WezTerm, not yet running) or takes none
    (Alacritty)."""
    assert mac_open_argv(name, SCRIPT) == argv
    assert mac_open_argv(name.lower(), SCRIPT) == argv, "as a hand-edited config.toml says it"


def test_on_macos_an_app_chosen_by_its_bundles_path_is_run_as_that_app_is() -> None:
    """A hand-edited config.toml may name the bundle itself: it is the app all the same."""
    ghostty = "/Applications/Ghostty.app"
    assert mac_open_argv(ghostty, SCRIPT) == [
        "open",
        "-na",
        ghostty,
        "--args",
        "-e",
        str(SCRIPT),
    ]
    iterm = f"{HOME}/Applications/iTerm.app/"
    assert mac_open_argv(iterm, SCRIPT) == ["open", "-a", iterm, str(SCRIPT)]


def test_settings_names_iterm2_as_detected_does_and_keeps_its_bundle_name() -> None:
    from aisquare.cli.ui.views.settings_tray import terminal_options

    options = terminal_options("", "darwin")
    assert ("iTerm2", "iTerm") in options
    assert [label for label, _value in options[1:]] == [
        "Terminal",
        "iTerm2",
        "Ghostty",
        "WezTerm",
        "kitty",
        "Alacritty",
        "Warp",
    ]
    assert ("kitty", "kitty") in terminal_options("", "linux")


def test_on_macos_the_tray_opens_rlx_in_the_detected_app() -> None:
    system = fake(
        files={**apps("Ghostty", "iTerm", "Terminal"), **remembered("com.googlecode.iterm2")}
    )
    argv = terminal_argv("darwin", rlx=RLX, command_file=SCRIPT, system=system)
    assert argv == ["open", "-a", "iTerm", str(SCRIPT)]


def test_on_macos_a_choice_wins_and_nothing_found_opens_the_script_as_the_mac_does() -> None:
    system = fake(files={**apps("iTerm", "Terminal"), **remembered("com.googlecode.iterm2")})
    assert terminal_argv(
        "darwin", rlx=RLX, choice="Terminal", command_file=SCRIPT, system=system
    ) == [
        "open",
        "-a",
        "Terminal",
        str(SCRIPT),
    ]
    assert terminal_argv("darwin", rlx=RLX, command_file=SCRIPT, system=fake()) == [
        "open",
        str(SCRIPT),
    ]
    with pytest.raises(TrayError):
        terminal_argv("darwin", rlx=RLX, system=system)


# --- Linux ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("terminal", "lead"),
    [
        ("foot", ("foot",)),
        ("kitty", ("kitty",)),
        ("gnome-terminal", ("gnome-terminal", "--")),
        ("/usr/bin/wezterm", ("/usr/bin/wezterm", "start", "--")),
        ("tilix", ("tilix", "-e")),
        ("foot --app-id=x", ("foot", "--app-id=x", "-e")),
    ],
)
def test_on_linux_terminal_comes_first_and_runs_as_its_terminal_takes_a_command(
    terminal: str, lead: tuple[str, ...]
) -> None:
    system = fake(
        env={"TERMINAL": terminal},
        programs=["xdg-terminal-exec", "x-terminal-emulator", "konsole"],
    )
    found = detect("linux", system)
    assert found is not None
    assert (found.lead, found.source) == (lead, "$TERMINAL")


def test_on_linux_the_terminal_asq_last_saw_stands_in_for_the_services_none() -> None:
    files = {MEMORY: json.dumps({"TERMINAL": "alacritty"})}
    found = detect("linux", fake(files=files, programs=["xdg-terminal-exec"]))
    assert found is not None and found.lead == ("alacritty", "-e")
    found = detect("linux", fake(env={"TERMINAL": "foot"}, files=files))
    assert found is not None and found.lead == ("foot",), "the service's own wins"


XDG = "/usr/bin/xdg-terminal-exec"
XDG_NEW = "#!/bin/sh\n# xdg-terminal-exec 0.13.0\n  --print-id) print_id=1 ;;\n"
XDG_OLD = '#!/bin/sh\n# xdg-terminal-exec 0.12.4\nexec_terminal "$@"\n'


@pytest.mark.parametrize(
    ("program", "answer", "shown", "runs"),
    [
        (XDG_NEW, "org.gnome.Ptyxis.desktop\n", "Detected: Ptyxis", True),
        (XDG_NEW, "foot.desktop:server\n", "Detected: foot", True),
        (XDG_NEW, None, "Detected: xdg-terminal-exec", True),
        (XDG_OLD, "kitty.desktop\n", "Detected: xdg-terminal-exec", False),
    ],
    ids=["desktop-id", "with-an-action", "says-nothing", "too-old-to-ask"],
)
def test_settings_names_the_app_xdg_terminal_exec_would_start(
    program: str, answer: str | None, shown: str, runs: bool
) -> None:
    """Asked with ``--print-id`` only where the program has that option: an older one would
    take it for a command, and open a terminal to run it."""
    asked: list[list[str]] = []
    system = fake(
        programs={"xdg-terminal-exec": XDG},
        files={XDG: program},
        answers={} if answer is None else {(XDG, "--print-id"): answer},
        asked=asked,
    )
    found = detect("linux", system)
    assert asked == [], "Open rlx runs it, and asks it nothing"
    assert terminal_app.described(found, system) == shown
    assert asked == ([[XDG, "--print-id"]] if runs else [])


def test_on_linux_xdg_terminal_exec_then_x_terminal_emulator() -> None:
    found = detect("linux", fake(programs=["xdg-terminal-exec", "x-terminal-emulator"]))
    assert found == Found("xdg-terminal-exec", "xdg-terminal-exec", lead=("xdg-terminal-exec",))
    system = fake(
        programs={"x-terminal-emulator": "/usr/bin/x-terminal-emulator", "konsole": "/usr/bin/k"},
        links={"/usr/bin/x-terminal-emulator": "/usr/bin/gnome-terminal.wrapper"},
    )
    found = detect("linux", system)
    assert found == Found(
        "gnome-terminal", "x-terminal-emulator", lead=("x-terminal-emulator", "-e")
    ), "named as Debian's alternatives link resolves"


def _gsettings(exec_: str, arg: str = "'-x'") -> dict[tuple[str, ...], str]:
    get = ("gsettings", "get", GNOME_TERMINAL_SCHEMA)
    return {(*get, "exec"): f"{exec_}\n", (*get, "exec-arg"): f"{arg}\n"}


def test_on_linux_gnomes_default_terminal_with_what_gnome_says_goes_first() -> None:
    asked: list[list[str]] = []
    system = fake(
        programs=["gsettings", "tilix", "xterm"], answers=_gsettings("'tilix'", "'-x'"), asked=asked
    )
    assert detect("linux", system) == Found("tilix", "GNOME's settings", lead=("tilix", "-x"))
    assert asked == [
        ["gsettings", "get", GNOME_TERMINAL_SCHEMA, "exec"],
        ["gsettings", "get", GNOME_TERMINAL_SCHEMA, "exec-arg"],
    ]
    unsaid = fake(programs=["gsettings", "tilix"], answers=_gsettings("'tilix'", "''"))
    found = detect("linux", unsaid)
    assert found is not None and found.lead == ("tilix", "-e"), "GNOME says nothing: -e"
    known = fake(programs=["gsettings", "gnome-terminal"], answers=_gsettings("'gnome-terminal'"))
    found = detect("linux", known)
    assert found is not None and found.lead == ("gnome-terminal", "--"), (
        "rlx's own way for one it knows"
    )


def test_on_linux_gnomes_default_that_is_not_installed_is_passed_over() -> None:
    system = fake(programs=["gsettings", "xterm"], answers=_gsettings("'gnome-terminal'"))
    assert detect("linux", system) == Found("xterm", "installed", lead=("xterm", "-e"))


KDEGLOBALS = f"{HOME}/.config/kdeglobals"


def test_on_linux_kdes_terminal_application_is_read_from_kdeglobals() -> None:
    files = {KDEGLOBALS: "[General]\nTerminalApplication=kitty\nColorScheme=Breeze\n"}
    found = detect("linux", fake(files=files, programs=["kitty", "konsole"]))
    assert found == Found("kitty", "KDE's settings", lead=("kitty",))
    elsewhere = {"/x/kdeglobals": "[General]\nTerminalApplication=konsole --separate\n"}
    system = fake(env={"XDG_CONFIG_HOME": "/x"}, files=elsewhere, programs=["konsole", "xterm"])
    found = detect("linux", system)
    assert found is not None and found.lead == ("konsole", "--separate", "-e")


def test_on_linux_the_desktops_own_setting_comes_first() -> None:
    files = {KDEGLOBALS: "[General]\nTerminalApplication=konsole\n"}
    programs = ["gsettings", "gnome-terminal", "konsole"]
    answers = _gsettings("'gnome-terminal'")
    on_kde = fake(
        env={"XDG_CURRENT_DESKTOP": "KDE"}, files=files, programs=programs, answers=answers
    )
    on_gnome = fake(
        env={"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}, files=files, programs=programs, answers=answers
    )
    assert detect("linux", on_kde) == Found("konsole", "KDE's settings", lead=("konsole", "-e"))
    found = detect("linux", on_gnome)
    assert found is not None and found.name == "gnome-terminal"


@pytest.mark.parametrize(
    "kdeglobals",
    ["[General]\nTerminalApplication=gone\n", "no section\n", "[General]\nOther=1\n"],
    ids=["not-installed", "unreadable", "unset"],
)
def test_on_linux_a_kde_setting_that_names_nothing_runnable_is_passed_over(kdeglobals: str) -> None:
    found = detect("linux", fake(files={KDEGLOBALS: kdeglobals}, programs=["foot"]))
    assert found == Found("foot", "installed", lead=("foot",))


def test_on_linux_kdes_expanded_key_and_its_own_default_on_a_kde_desktop() -> None:
    files = {KDEGLOBALS: "[General]\nTerminalApplication[$e]=foot\n"}
    found = detect("linux", fake(files=files, programs=["foot"]))
    assert found == Found("foot", "KDE's settings", lead=("foot",))
    programs = ["gnome-terminal", "konsole"]
    on_kde = fake(env={"XDG_CURRENT_DESKTOP": "KDE"}, programs=programs)
    assert detect("linux", on_kde) == Found("konsole", "KDE's default", lead=("konsole", "-e"))
    found = detect("linux", fake(programs=programs))
    assert found is not None and found.name == "gnome-terminal", "elsewhere: the common order"


def test_on_linux_the_common_ones_follow_and_none_is_none() -> None:
    found = detect("linux", fake(programs=["xterm", "foot", "konsole"]))
    assert found == Found("konsole", "installed", lead=("konsole", "-e"))
    assert detect("linux", fake()) is None


def test_on_linux_the_tray_opens_rlx_in_the_detected_terminal_and_a_choice_wins() -> None:
    system = fake(env={"TERMINAL": "foot"})
    assert terminal_argv("linux", rlx=RLX, system=system) == ["foot", *RLX]
    assert terminal_argv("linux", rlx=RLX, choice="xterm", system=system) == ["xterm", "-e", *RLX]
    with pytest.raises(TrayError, match="App settings"):
        terminal_argv("linux", rlx=RLX, system=fake())


# --- Windows and WSL -----------------------------------------------------------------------------

WT = ("{2EACA947-7F5F-4CFA-BA87-8F7FBEEFBE69}", "{E12CFF52-A866-4C77-9A90-F570A7AA2C6B}")
WT_PREVIEW = ("{06EC847C-C0A5-46B8-92CB-7C92F6E35CD5}", "{86633F1F-6454-40EC-89CE-DA4EBA977EE2}")
CONHOST = ("{B23D10C0-E52E-411E-9D5B-C09FDF709C7D}",) * 2
LET_WINDOWS_DECIDE = ("{00000000-0000-0000-0000-000000000000}",) * 2
"""``(DelegationConsole, DelegationTerminal)`` as Windows' settings write each choice
(microsoft/terminal's ``DelegationConfig`` and package manifests)."""


def _startup(console: str, terminal: str) -> dict[str, str]:
    return {"DelegationConsole": console, "DelegationTerminal": terminal}


@pytest.mark.parametrize(
    ("startup", "programs", "name"),
    [
        (_startup(*WT), [], "Windows Terminal"),
        (_startup(WT[0].lower(), WT[1].lower()), [], "Windows Terminal"),
        (_startup(*WT_PREVIEW), ["wt.exe"], "Windows Terminal Preview"),
        (_startup(*CONHOST), ["wt.exe"], "Windows Console Host"),
        (_startup(CONHOST[0], WT[1]), ["wt.exe"], "Windows Console Host"),
        (_startup(*LET_WINDOWS_DECIDE), ["wt.exe"], "Windows Terminal"),
        (_startup(LET_WINDOWS_DECIDE[0], WT_PREVIEW[1]), [], "Windows Console Host"),
        ({"DelegationTerminal": WT[1]}, [], "Windows Console Host"),
        ({}, ["wt.exe"], "Windows Terminal"),
        (_startup(*LET_WINDOWS_DECIDE), [], "Windows Console Host"),
        ({}, [], "Windows Console Host"),
    ],
    ids=[
        "wt",
        "wt-lowercase",
        "preview",
        "conhost-chosen",
        "conhost-either",
        "decide-wt",
        "decide-either",
        "half-unset",
        "unset-wt",
        "decide",
        "unset",
    ],
)
def test_on_windows_the_default_terminal_app_then_windows_terminal_then_the_console(
    startup: dict[str, str], programs: list[str], name: str
) -> None:
    """Either value at *Let Windows decide* (or missing), or at the console host, decides for
    both, as Windows reads them."""
    found = detect("win32", fake(registry=startup, programs=programs))
    assert found is not None and found.name == name


def _reg(name: str, guid: str) -> str:
    return f"\r\nHKEY_CURRENT_USER\\Console\\%%Startup\r\n    {name}    REG_SZ    {guid}\r\n\r\n"


REG = "/mnt/c/WINDOWS/system32/reg.exe"


def _query(name: str) -> tuple[str, ...]:
    return (REG, "query", CONSOLE_STARTUP, "/v", name)


def test_under_wsl_the_windows_sides_choice_is_read_through_interop() -> None:
    asked: list[list[str]] = []
    system = fake(
        programs={"reg.exe": REG},
        answers={
            _query("DelegationConsole"): _reg("DelegationConsole", WT[0]),
            _query("DelegationTerminal"): _reg("DelegationTerminal", WT[1]),
        },
        wsl=True,
        asked=asked,
        env={"TERMINAL": "foot"},
    )
    found = detect("linux", system)
    assert found == Found("Windows Terminal", "Windows' default terminal, on the Windows side")
    assert asked == [list(_query("DelegationConsole")), list(_query("DelegationTerminal"))]
    assert CONSOLE_STARTUP == r"HKCU\Console\%%Startup"
    conhost = replace(
        system,
        ask=lambda argv: _reg(argv[-1], CONHOST[0]) if argv[0] == REG else None,
    )
    found = detect("linux", conhost)
    assert found is not None and found.name == "Windows Console Host"


@pytest.mark.parametrize(
    ("env", "programs", "name"),
    [
        ({"WT_SESSION": "4b0c"}, {"reg.exe": REG}, "Windows Terminal"),
        (
            {},
            {"reg.exe": REG, "wt.exe": "/mnt/c/Users/me/AppData/Local/wt.exe"},
            "Windows Terminal",
        ),
        ({}, {"reg.exe": REG}, "Windows Console Host"),
    ],
    ids=["run-in-windows-terminal", "on-the-path", "neither"],
)
def test_under_wsl_letting_windows_decide_is_windows_terminal_where_it_is_installed(
    env: dict[str, str], programs: dict[str, str], name: str
) -> None:
    system = fake(env=env, programs=programs, wsl=True)  # reg.exe answers nothing: unset
    found = detect("linux", system)
    assert found is not None
    assert (found.name, found.source.endswith(", on the Windows side")) == (name, True)


def test_under_wsl_with_no_windows_program_reachable_nothing_is_found() -> None:
    assert detect("linux", fake(wsl=True, programs=["xterm"])) is None


def test_the_tray_never_opens_a_terminal_it_has_no_command_for() -> None:
    """Windows and WSL have no tray (``backend_for``); were Open rlx clicked there, what was
    found carries no command, and the menu says so rather than run rlx with no terminal."""
    system = fake(registry=_startup(*WT))
    with pytest.raises(TrayError):
        terminal_argv("win32", rlx=RLX, system=system)


# --- the tray, clicked ---------------------------------------------------------------------------


@pytest.fixture
def spawned(tray_seams: None, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_terminal", lambda argv: seen.append(list(argv)))
    monkeypatch.setattr(selfcli, "argv_for", lambda args: [*RLX, *args])
    return seen


def _machine(monkeypatch: pytest.MonkeyPatch, system: System) -> list[int]:
    """``System.here`` is ``system``; how many times it was asked for."""
    calls: list[int] = []

    def here(*_args: Any, **_kwargs: Any) -> System:
        calls.append(1)
        return system

    monkeypatch.setattr(System, "here", here)
    return calls


def test_open_rlx_finds_the_terminal_as_it_is_clicked(
    spawned: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _machine(monkeypatch, fake(env={"TERMINAL": "foot"}))
    item = Tray(platform="linux", read_status=dict)
    item.act(OPEN)
    item.act(OPEN)
    assert spawned == [["foot", *RLX], ["foot", *RLX]]
    assert len(calls) == 2, "each click reads it again: a terminal installed since is found"


def test_open_rlx_in_the_app_named_never_looks(
    spawned: list[list[str]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AISQUARE_HOME", str(tmp_path / "home"))
    calls = _machine(monkeypatch, fake())
    Tray(platform="linux", read_status=dict, terminal="konsole").act(OPEN)
    assert spawned == [["konsole", "-e", *RLX]]
    assert calls == []


def _stand_ins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """The service's PATH holds a tmux of its own; rlx is a stand-in that writes where its
    ``tmux`` is found (or ``none``). The tmux, and where rlx wrote."""
    bin_dir = tmp_path / "service bin"
    bin_dir.mkdir()
    tmux = bin_dir / "tmux"
    tmux.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tmux.chmod(0o755)
    found = tmp_path / "found"
    rlx = tmp_path / "rlx"
    out = shlex.quote(str(found))
    rlx.write_text(f"#!/bin/sh\ncommand -v tmux > {out} || echo none > {out}\n", encoding="utf-8")
    rlx.chmod(0o700)
    monkeypatch.setenv("PATH", os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"]))
    monkeypatch.setattr(selfcli, "argv_for", lambda args: [str(rlx), *args])
    (tmp_path / "service").mkdir()
    return tmux, found


@pytest.mark.skipif(sys.platform == "win32", reason="a .command is run by /bin/sh, on a Mac")
@pytest.mark.parametrize("app", ["Ghostty", "WezTerm", "kitty", "Alacritty"])
def test_an_app_started_with_the_script_runs_rlx_where_it_finds_tmux(
    app: str, spawned: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 2, M1: the app runs the script as its own command, with no login shell first, so
    with launchd's bare environment. The stand-in app does just that, and rlx still finds the
    service's tmux: the script carries the service's PATH."""
    tmux, found = _stand_ins(tmp_path, monkeypatch)
    item = Tray(platform="darwin", read_status=dict, terminal=app, folder=tmp_path / "service")
    item.act(OPEN)
    assert item.error is None, item.error
    (argv,) = spawned
    assert argv[:3] == ["open", "-na", app]
    script = argv[-1]
    done = subprocess.run([script], env={}, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert found.read_text(encoding="utf-8").strip() == str(tmux)


@pytest.mark.skipif(sys.platform == "win32", reason="a .command is run by /bin/sh, on a Mac")
def test_a_script_a_login_shell_runs_keeps_the_persons_path(
    spawned: list[list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Terminal (``open -a``) types the script into a login shell, whose PATH is the person's
    own: the script says none, as RB1 left it."""
    _tmux, _found = _stand_ins(tmp_path, monkeypatch)
    Tray(platform="darwin", read_status=dict, terminal="Terminal", folder=tmp_path / "service").act(
        OPEN
    )
    (argv,) = spawned
    assert argv[:3] == ["open", "-a", "Terminal"]
    assert "PATH" not in Path(argv[-1]).read_text(encoding="utf-8")


def test_the_suite_asks_the_os_nothing() -> None:
    """``tests/conftest.py::no_real_tray``: the one command seam refuses."""
    with pytest.raises(RuntimeError, match="no_real_tray"):
        terminal_app._ask(["gsettings", "get", GNOME_TERMINAL_SCHEMA, "exec"])


def test_a_real_machine_is_read_with_the_os_own_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """``System.here`` wires the real seams: the command one, the files, Windows' registry."""
    system = System.here(env={"HOME": HOME, "TERMINAL": "foot"}, which=lambda _name: None)
    assert system.ask is terminal_app._ask
    assert system.read is terminal_app._read
    assert system.registry is terminal_app._console_startup
    assert system.home == HOME
    assert system.memory == str(terminal_app.memory_path())
    assert system.env["TERMINAL"] == "foot"


# --- App settings ▸ User preferences ▸ Tray ------------------------------------------------------


def test_settings_says_what_was_detected_or_that_nothing_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(terminal_app, "detect", lambda **_: Found("Ghostty", "installed"))
    assert detected_terminal() == "Detected: Ghostty"
    monkeypatch.setattr(terminal_app, "detect", lambda **_: None)
    assert detected_terminal() is None
    assert DEFAULT_TERMINAL == "Your default terminal"

    def broken(**_: Any) -> Found:
        raise PermissionError("kdeglobals")

    monkeypatch.setattr(terminal_app, "detect", broken)
    assert detected_terminal() is None, "an odd machine names no app, and breaks no page"


async def _to_the_tray(app: FleetApp) -> TrayToggle:
    """App settings ▸ User preferences, as a person opens it: its Tray section."""
    app.post_message(AppSettingsSelected())
    await settle(app)
    app.query_one("#app-settings-tabs", TabbedContent).active = PREFERENCES_TAB
    await settle(app)
    return app.query_one(TrayToggle)


def test_settings_names_the_detected_app_under_the_choice_and_a_choice_still_wins(
    monkeypatch: pytest.MonkeyPatch, no_real_tmux: None
) -> None:
    reads: list[int] = []

    def detected(**_: Any) -> Found:
        reads.append(1)
        return Found("Ghostty", "installed")

    monkeypatch.setattr(terminal_app, "detect", detected)

    def shown(toggle: TrayToggle) -> tuple[str, str, str, str | None]:
        select: Select[str] = toggle.query_one("#tray-terminal", Select)
        line = toggle.query_one(f"#{DETECTED_LINE}", Static)
        said = str(line.render()) if line.display else None
        return (
            str(select._options[0][0]),
            str(select.value),
            str(select.query_one(SelectCurrent).label),
            said,
        )

    async def go(pilot: Pilot[None]) -> dict[str, object]:
        app = fleet_app(pilot)
        toggle = await _to_the_tray(app)
        select: Select[str] = toggle.query_one("#tray-terminal", Select)
        seen: dict[str, object] = {"unset": shown(toggle)}
        select.value = "kitty"
        await settle(app)
        seen["chosen"] = (shown(toggle), load_config().tray.terminal)
        toggle.reread(AppConfig(tray=TraySettings(terminal="tilix")))  # Reset all's re-read
        await settle(app)
        seen["reread"] = shown(toggle)
        select.value = ""
        await settle(app)
        seen["back"] = (shown(toggle), load_config().tray.terminal)
        return seen

    seen = drive(go, size=(100, 40))
    line = "Detected: Ghostty"
    default = DEFAULT_TERMINAL
    assert seen["unset"] == (default, "", default, line), "unset: the line names the app"
    assert seen["chosen"] == ((default, "kitty", "kitty", line), "kitty"), "a choice is kept"
    assert seen["reread"] == (default, "tilix", "tilix", line)
    assert seen["back"] == ((default, "", default, line), ""), "picked again: unset"
    assert reads, "read as the page showed"


def test_settings_shows_no_line_when_nothing_is_detected(
    monkeypatch: pytest.MonkeyPatch, no_real_tmux: None
) -> None:
    monkeypatch.setattr(terminal_app, "detect", lambda **_: None)

    async def go(pilot: Pilot[None]) -> tuple[bool, str]:
        app = fleet_app(pilot)
        toggle = await _to_the_tray(app)
        select: Select[str] = toggle.query_one("#tray-terminal", Select)
        line = toggle.query_one(f"#{DETECTED_LINE}", Static)
        return line.display, str(select.query_one(SelectCurrent).label)

    assert drive(go, size=(100, 40)) == (False, DEFAULT_TERMINAL)


def test_a_later_read_that_finds_nothing_clears_the_line(
    monkeypatch: pytest.MonkeyPatch, no_real_tmux: None
) -> None:
    """Tester's R3 (#6335): the page reads again each time it is shown, and a read that finds
    nothing (the app removed while rlx runs) takes the earlier ``Detected:`` line away."""
    found: list[Found | None] = [Found("Ghostty", "installed")]
    reads: list[int] = []

    def detected(**_: Any) -> Found | None:
        reads.append(1)
        return found[0]

    monkeypatch.setattr(terminal_app, "detect", detected)

    async def go(pilot: Pilot[None]) -> list[tuple[bool, str, int]]:
        app = fleet_app(pilot)
        toggle = await _to_the_tray(app)
        line = toggle.query_one(f"#{DETECTED_LINE}", Static)
        tabs = app.query_one("#app-settings-tabs", TabbedContent)
        seen = [(line.display, str(line.render()), len(reads))]
        found[0] = None
        tabs.active = DISPLAY_TAB
        await settle(app)
        tabs.active = PREFERENCES_TAB  # shown again: read again
        await settle(app)
        seen.append((line.display, str(line.render()), len(reads)))
        return seen

    first, again = drive(go, size=(100, 40))
    assert first == (True, "Detected: Ghostty", 1)
    assert again == (False, "", 2), "read again, found nothing: no line, and no old name"


@pytest.mark.parametrize("size", [(80, 24), (130, 40)], ids=["80x24", "130x40"])
@pytest.mark.parametrize("name", ["gnome-terminal", "xfce4-terminal", "Windows Console Host"])
def test_a_long_detected_name_is_drawn_whole(
    name: str, size: tuple[int, int], monkeypatch: pytest.MonkeyPatch, no_real_tmux: None
) -> None:
    """Round 3 (tester #6288, MINOR 1): in the closed select's 23 cells, ``Detected:
    gnome-terminal`` was drawn as ``Detected:`` and both Windows apps as ``Detected: Windows``.
    Read off the cells the screen draws, not a widget's text: the name is whole on its own
    line, and the select shows its whole choice."""
    monkeypatch.setattr(terminal_app, "detect", lambda **_: Found(name, "installed"))

    async def go(pilot: Pilot[None]) -> tuple[str, str]:
        app = fleet_app(pilot)
        toggle = await _to_the_tray(app)
        line = toggle.query_one(f"#{DETECTED_LINE}", Static)
        select = toggle.query_one("#tray-terminal", Select)
        line.scroll_visible(animate=False)
        await settle(app)
        rows: list[str] = [strip.text for strip in app.screen._compositor.render_strips()]

        def drawn(widget: Widget) -> str:
            region = widget.region
            assert region.height >= 1 and 0 <= region.y < len(rows), f"{widget.id} off screen"
            return rows[region.y][region.x : region.right]

        return drawn(line), drawn(select)

    line, select = drive(go, size=size)
    assert f"Detected: {name}" in line, line
    assert DEFAULT_TERMINAL in select, select
