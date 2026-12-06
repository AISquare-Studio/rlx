"""rlx in the installed apps (AE1, owner-reported for 0.10.3): an entry with rlx's icon that opens
rlx in the person's own terminal, as the tray's *Open rlx* does.

- **Linux:** ``$XDG_DATA_HOME/applications/rlx.desktop`` (``~/.local/share`` by default), with
  the icon in ``$XDG_DATA_HOME/icons/hicolor``: ``scalable/apps/rlx.svg`` and PNGs at the sizes
  KDE's and GNOME's menus draw (:data:`SIZES`). Then the desktop's menu caches are refreshed
  where a tool for it exists (``update-desktop-database``, ``kbuildsycoca6``/``kbuildsycoca5``);
  none there is no failure.
- **macOS:** ``~/Applications/rlx.app``, a minimal bundle whose program opens rlx and exits,
  registered with Launch Services (``lsregister -f``) so Spotlight and Launchpad find it at once.
  Written here, so it carries no quarantine. Never ``/Applications``.
- Native Windows and WSL: nothing (``install.ps1`` is out of scope for 0.10.3).

**How it opens rlx.** The entry runs ``rlx app-entry open`` (:data:`OPEN_ARGS`) on this install
(``service_login.entry_point``, the program the login item runs), and that opens rlx through the
tray's own path, ``services.tray.open_rlx_in_terminal``: App settings' terminal, else the
person's own (KDE's ``TerminalApplication``, GNOME's default, ``xdg-terminal-exec``, … on Linux;
the terminal app rlx was last opened in on a Mac). So the entry and the tray open the same
terminal the same way. Not ``Terminal=true``: the desktop then picks its own terminal, never the
one App settings names. A launcher starts the entry with the desktop session's environment,
whose ``PATH`` lacks what a shell profile adds (``~/.local/bin``, Homebrew's tmux): so the entry
carries what the login item carries (``service_login.service_env``: ``PATH``, and for a named
home its variable and where its tmux and accounts are).

**Whose entry.** The default home's, written by the installer, ``rlx init``, ``rlx upgrade`` and
asq's and the Doctor's Update (which run the new install's :func:`write_if_wanted`, so ``Exec``
names the install now in place). A home a variable names gets none unless asked
(``rlx app-entry install`` run for it), as with the login item; its files are its own
(``rlx-<tag>``, :func:`entry_id`). One the person removed (``rlx app-entry remove``) is not
written back by an update: the choice is kept in ``state.json`` (:data:`STATE_KEY`) until they
install it again.

**Only ours.** Every file carries a marker (:func:`is_ours`): the ``.desktop`` file's
:data:`DESKTOP_MARKER` key, the SVG's :data:`SVG_MARKER` comment, the PNGs' ``tEXt`` chunk
(:data:`PNG_MARKER`), the bundle's ``Info.plist`` key :data:`BUNDLE_MARKER`. Removing takes away
the marked files alone, and a bundle's folders only once they are empty.

The icons are package data (``aisquare/assets/app_entry/``), rendered from ``core.glyph``'s own
paths by ``scripts/render_app_icons.py`` and held to a fresh render by
``tests/test_app_entry.py``: the CLI never imports ``core.glyph`` (``tests/test_tray_imports``).
"""

from __future__ import annotations

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Literal

from aisquare.core import atomic, paths, spawn
from aisquare.core.version import PRODUCT_NAME, __version__

OPEN_ARGS = ("app-entry", "open")
"""What the entry runs on this install: :func:`open_from_entry`."""
STATE_KEY = "app_entry"
"""``state.json``'s record of the person's choice: ``{"removed": true}`` once they removed the
entry, so no update writes it back."""
BUNDLE_ID = "studio.aisquare.rlx"
"""The macOS bundle's identifier (a named home's adds ``.<tag>``)."""
DESKTOP_MARKER = "X-AISquare-App-Entry"
"""The ``.desktop`` key that says rlx wrote the file (its value is the entry's id)."""
SVG_MARKER = "<!-- rlx app entry -->"
PNG_MARKER = b"Software\x00rlx app entry"
"""The body of the ``tEXt`` chunk every icon PNG carries."""
BUNDLE_MARKER = "AISquareAppEntry"
"""The ``Info.plist`` key that says rlx wrote the bundle."""
SIZES = (16, 22, 24, 32, 48, 64, 128, 256)
"""The PNG sizes written under ``hicolor``: KDE's and GNOME's menus, launchers and docks."""
COMMENT = "Your AI coding agents, in your terminal"
"""The entry's one line (``Comment``): plain words, no command (R13)."""
TOOL_SECONDS = 20.0
"""The bound on one cache refresh or registration: the entry is in place either way."""
LSREGISTER = Path(
    "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/"
    "LaunchServices.framework/Versions/A/Support/lsregister"
)
ASSETS = "aisquare.assets.app_entry"
"""The package that holds the icons (:func:`asset`)."""

Platform = Literal["linux", "darwin"]
State = Literal["in place", "stale", "absent", "removed", "named", "not here"]


class AppEntryError(Exception):
    """Why the entry could not be written or opened, in words for the person."""


@dataclass(frozen=True)
class Report:
    """What :func:`write_entry` or :func:`remove_entry` did: its files, and anything to say."""

    files: tuple[Path, ...] = ()
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Status:
    """Whether the entry is in place, for the Doctor and ``rlx app-entry status``."""

    state: State
    where: Path | None = None
    detail: str = ""
    files: tuple[Path, ...] = field(default=())


# --- where ----------------------------------------------------------------------------------------


def platform_of(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> Platform | None:
    """``linux`` or ``darwin`` where an entry is written; ``None`` on native Windows and in WSL,
    whose Linux side has no desktop menu of its own."""
    found = sys.platform if platform is None else platform
    env = os.environ if environ is None else environ
    if found == "darwin":
        return "darwin"
    if found.startswith("linux"):
        if env.get("WSL_DISTRO_NAME") or env.get("WSL_INTEROP"):
            return None
        return "linux"
    return None


def entry_id() -> str:
    """``rlx`` for the default home; ``rlx-<tag>`` for a home a variable names, the tag its login
    item takes (``service_login.home_tag``), so two homes never share a file."""
    from aisquare.services import service_login

    tag = service_login.home_tag()
    return PRODUCT_NAME if tag is None else f"{PRODUCT_NAME}-{tag}"


def display_name() -> str:
    """``rlx``, or ``rlx (<home's folder>)`` for a named home's entry."""
    from aisquare.services import service_login

    named = service_login.named_home()
    return PRODUCT_NAME if named is None else f"{PRODUCT_NAME} ({named.name})"


def data_home(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_DATA_HOME``, else ``~/.local/share`` (the XDG base directory rule: a relative
    value is ignored)."""
    env = os.environ if environ is None else environ
    value = env.get("XDG_DATA_HOME", "")
    if value and os.path.isabs(value):
        return Path(value)
    return Path.home() / ".local" / "share"


def desktop_file(environ: Mapping[str, str] | None = None) -> Path:
    return data_home(environ) / "applications" / f"{entry_id()}.desktop"


def icon_files(environ: Mapping[str, str] | None = None) -> dict[Path, str]:
    """Each Linux icon file and the asset it is a copy of."""
    root = data_home(environ) / "icons" / "hicolor"
    name = entry_id()
    found = {root / "scalable" / "apps" / f"{name}.svg": "rlx.svg"}
    for size in SIZES:
        found[root / f"{size}x{size}" / "apps" / f"{name}.png"] = f"rlx-{size}.png"
    return found


def applications_dir() -> Path:
    """``~/Applications``: the person's own Applications folder, never the system's."""
    return Path.home() / "Applications"


def bundle() -> Path:
    """``~/Applications/<id>.app``."""
    return applications_dir() / f"{entry_id()}.app"


def bundle_files() -> dict[Path, str]:
    """Each file of the bundle rlx writes, by what it is."""
    contents = bundle() / "Contents"
    return {
        contents / "Info.plist": "plist",
        contents / "PkgInfo": "pkginfo",
        contents / "MacOS" / PRODUCT_NAME: "program",
        contents / "Resources" / f"{PRODUCT_NAME}.icns": "rlx.icns",
    }


def asset(name: str) -> bytes:
    """One of the icons shipped in the wheel (``aisquare/assets/app_entry``)."""
    return resources.files(ASSETS).joinpath(name).read_bytes()


# --- what it says ---------------------------------------------------------------------------------


def entry_command() -> tuple[list[str], dict[str, str]]:
    """What the entry runs, and the environment it runs it with: this install's ``rlx`` (as
    the login item names it) and :data:`OPEN_ARGS`, with what the login item carries of THIS
    process's environment (the shell, installer or update writing it).
    :class:`AppEntryError` for a checkout, a development venv or uvx's cache."""
    from aisquare.services import service_login

    try:
        program = service_login.entry_point()
    except service_login.LoginError as exc:
        raise AppEntryError(str(exc)) from exc
    carried = service_login.service_env()
    if service_login.named_home() is None:
        carried = {name: value for name, value in carried.items() if name == "PATH"}
    return [str(program), *OPEN_ARGS], carried


_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


def _desktop_word(word: str) -> str:
    """One argument as the Desktop Entry spec quotes it: in double quotes when it holds a
    reserved character, with ``"``, `````, ``$`` and ``\\`` escaped inside."""
    if word and not any(ch in _RESERVED for ch in word):
        return word
    escaped = "".join("\\" + ch if ch in '"`$\\' else ch for ch in word)
    return f'"{escaped}"'


def desktop_exec(argv: Sequence[str], env: Mapping[str, str]) -> str:
    """The ``Exec`` value: ``env NAME=value … <argv>``, quoted (spec: quoting first, then the
    string's own escapes, then ``%`` doubled, as field codes start with it)."""
    words = [*(["env", *(f"{k}={v}" for k, v in env.items())] if env else []), *argv]
    line = " ".join(_desktop_word(word) for word in words)
    return line.replace("\\", "\\\\").replace("%", "%%")


def desktop_text(argv: Sequence[str], env: Mapping[str, str]) -> str:
    """The ``.desktop`` file: an application in the Development and Utility menus, opening rlx
    by :func:`desktop_exec`, with its icon by name and :data:`DESKTOP_MARKER`."""
    name = entry_id()
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.5",
        f"Name={display_name()}",
        f"Comment={COMMENT}",
        f"Exec={desktop_exec(argv, env)}",
        f"TryExec={argv[0]}",
        f"Icon={name}",
        "Terminal=false",
        "StartupNotify=false",
        "Categories=Development;Utility;",
        "Keywords=agents;claude;codex;terminal;tmux;",
        f"{DESKTOP_MARKER}={name}",
    ]
    return "\n".join(lines) + "\n"


def program_text(argv: Sequence[str], env: Mapping[str, str]) -> str:
    """The bundle's program: a shell script that sets what the entry carries and runs
    :func:`open_from_entry` on this install, then ends (Launch Services starts it with launchd's
    environment, never a shell profile's)."""
    lines = ["#!/bin/sh", "# rlx's app entry: opens rlx in your terminal app."]
    lines += [f"export {name}={shlex.quote(value)}" for name, value in env.items()]
    lines.append(f"exec {shlex.join(argv)}")
    return "\n".join(lines) + "\n"


def info_plist() -> bytes:
    from aisquare.services import service_login

    tag = service_login.home_tag()
    return plistlib.dumps(
        {
            "CFBundleName": PRODUCT_NAME,
            "CFBundleDisplayName": display_name(),
            "CFBundleIdentifier": BUNDLE_ID if tag is None else f"{BUNDLE_ID}.{tag}",
            "CFBundleExecutable": PRODUCT_NAME,
            "CFBundleIconFile": PRODUCT_NAME,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "CFBundleInfoDictionaryVersion": "6.0",
            "LSMinimumSystemVersion": "11.0",
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
            BUNDLE_MARKER: entry_id(),
        }
    )


def entry_files_planned(
    platform: Platform, environ: Mapping[str, str] | None = None
) -> dict[Path, tuple[bytes, int]]:
    """Every file the entry is, with its bytes and mode, on ``platform``."""
    argv, env = entry_command()
    if platform == "linux":
        files = {desktop_file(environ): (desktop_text(argv, env).encode(), 0o644)}
        for path, name in icon_files(environ).items():
            files[path] = (asset(name), 0o644)
        return files
    found: dict[Path, tuple[bytes, int]] = {}
    for path, kind in bundle_files().items():
        if kind == "plist":
            found[path] = (info_plist(), 0o644)
        elif kind == "pkginfo":
            found[path] = (b"APPL????", 0o644)
        elif kind == "program":
            found[path] = (program_text(argv, env).encode(), 0o755)
        else:
            found[path] = (asset(kind), 0o644)
    return found


# --- ours -----------------------------------------------------------------------------------------


def is_ours(path: Path) -> bool:
    """Whether ``path`` is a file rlx's entry wrote, by the marker inside it."""
    try:
        if path.is_symlink() or not path.is_file():
            return False
        data = path.read_bytes()
    except OSError:
        return False
    if path.suffix == ".desktop":
        return f"\n{DESKTOP_MARKER}=".encode() in data
    if path.suffix == ".svg":
        return SVG_MARKER.encode() in data
    if path.suffix == ".png":
        return PNG_MARKER in data
    if path.name == "Info.plist":
        try:
            return BUNDLE_MARKER in plistlib.loads(data)
        except Exception:  # plistlib raises several kinds on a file that is not one
            return False
    return False


def _bundle_is_ours() -> bool:
    return is_ours(bundle() / "Contents" / "Info.plist")


# --- write, remove, read --------------------------------------------------------------------------


def write_entry(platform: str | None = None, environ: Mapping[str, str] | None = None) -> Report:
    """Write (or refresh) the entry for this home, clear a removal the person recorded, and
    let the desktop know. :class:`AppEntryError` where there is none to write: native Windows,
    WSL, a checkout or development venv, or a file in the way that is not ours."""
    where = platform_of(platform, environ)
    if where is None:
        raise AppEntryError("rlx adds an app entry on macOS and on a Linux desktop only")
    files = entry_files_planned(where, environ)
    if where == "darwin":
        # The bundle is ours as a whole, by its Info.plist: one that is not, rlx leaves alone.
        if bundle().exists() and not _bundle_is_ours():
            raise AppEntryError(f"{paths.shown(bundle())} is there and is not rlx's: left as it is")
    else:
        for path in files:
            if path.exists() and not is_ours(path):
                raise AppEntryError(f"{paths.shown(path)} is there and is not rlx's: left as it is")
    for path, (data, mode) in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic.write_replacing(path, data)
        path.chmod(mode)
    _record_removed(False)
    notes = _let_the_desktop_know(where, environ, removed=False)
    return Report(tuple(files), tuple(notes))


def ours_in_place(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> list[Path]:
    """This home's entry files that are there and rlx's (what :func:`remove_entry` takes away): the
    ``.desktop`` file and icons, or the bundle's files once its ``Info.plist`` is ours."""
    where = platform_of(platform, environ)
    if where == "linux":
        return [p for p in (desktop_file(environ), *icon_files(environ)) if is_ours(p)]
    if where == "darwin" and _bundle_is_ours():
        return [p for p in bundle_files() if p.is_file() and not p.is_symlink()]
    return []


def remove_entry(
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    remember: bool = True,
) -> Report:
    """Take away the entry's files, those that carry rlx's marker alone. ``remember``: record
    that the person removed it, so no update writes it back (not when ``rlx uninstall`` takes it
    with the rest: a later install adds it again)."""
    where = platform_of(platform, environ)
    gone: list[Path] = []
    if where == "linux":
        for path in (desktop_file(environ), *icon_files(environ)):
            if is_ours(path):
                path.unlink()
                gone.append(path)
    elif where == "darwin" and _bundle_is_ours():
        for path in bundle_files():
            if path.is_file() and not path.is_symlink():
                path.unlink()
                gone.append(path)
        for folder in (
            bundle() / "Contents" / "MacOS",
            bundle() / "Contents" / "Resources",
            bundle() / "Contents",
            bundle(),
        ):
            try:
                folder.rmdir()  # only an empty one: anything else in it is not ours
            except OSError:
                break
    if remember:
        _record_removed(True)
    notes = _let_the_desktop_know(where, environ, removed=True) if gone and where else []
    return Report(tuple(gone), tuple(notes))


def entry_status(platform: str | None = None, environ: Mapping[str, str] | None = None) -> Status:
    """Whether this home's entry is in place, and as this install would write it."""
    from aisquare.services import service_login

    where = platform_of(platform, environ)
    if where is None:
        return Status("not here", detail="rlx adds an app entry on macOS and on a Linux desktop")
    main = desktop_file(environ) if where == "linux" else bundle() / "Contents" / "Info.plist"
    shown = desktop_file(environ) if where == "linux" else bundle()
    if not is_ours(main):
        if removed_by_person():
            return Status("removed", shown, "removed by you; adding it again puts it back")
        if service_login.named_home() is not None:
            return Status("named", shown, "a home a variable names gets one only when asked")
        return Status("absent", shown, "not in place")
    try:
        wanted = entry_files_planned(where, environ)
    except AppEntryError as exc:
        found = tuple(wanted_files(where, environ))
        return Status("in place", shown, f"in place (not compared: {exc})", found)
    stale = [p for p, (data, _) in wanted.items() if not _holds(p, data)]
    if stale:
        return Status(
            "stale", shown, "in place but written by another install of rlx", tuple(wanted)
        )
    return Status("in place", shown, "in place", tuple(wanted))


def wanted_files(where: Platform, environ: Mapping[str, str] | None = None) -> list[Path]:
    if where == "linux":
        return [desktop_file(environ), *icon_files(environ)]
    return list(bundle_files())


def _holds(path: Path, data: bytes) -> bool:
    try:
        return path.read_bytes() == data
    except OSError:
        return False


def removed_by_person() -> bool:
    from aisquare.core import state_file

    record = state_file.read_state().get(STATE_KEY)
    return isinstance(record, dict) and record.get("removed") is True


def _record_removed(removed: bool) -> None:
    from aisquare.core import state_file

    if removed:
        state_file.update_state(STATE_KEY, {"removed": True})
    elif removed_by_person():
        state_file.update_state(STATE_KEY, None)


def write_if_wanted(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """What the installer, ``rlx init`` and an update run: write or refresh the default home's
    entry, unless the person removed it. A named home's is refreshed only when it has one. A
    line for the person, or ``None`` when there is nothing to say (no entry here, or the
    person's choice kept)."""
    from aisquare.services import service_login

    where = platform_of(platform, environ)
    if where is None or removed_by_person():
        return None
    if service_login.named_home() is not None and entry_status(platform, environ).state not in (
        "in place",
        "stale",
    ):
        return None
    try:
        report = write_entry(platform, environ)
    except AppEntryError as exc:
        return f"rlx's app entry was not written: {exc}"
    shown = desktop_file(environ) if where == "linux" else bundle()
    return f"rlx's app entry is in place ({paths.shown(shown)})" + "".join(
        f"; {n}" for n in report.notes
    )


# --- the desktop ----------------------------------------------------------------------------------


def _let_the_desktop_know(
    where: Platform | None, environ: Mapping[str, str] | None, *, removed: bool
) -> list[str]:
    """Refresh the menu caches (Linux) or Launch Services (macOS), each where its tool is;
    a tool missing or failing is said, never raised: the files are in place either way."""
    notes: list[str] = []
    if where == "linux":
        apps = desktop_file(environ).parent
        for argv in (
            ["update-desktop-database", "-q", str(apps)],
            ["kbuildsycoca6"],
            ["kbuildsycoca5"],
        ):
            if shutil.which(argv[0]) is None:
                continue
            if not _run_tool(argv):
                notes.append(f"{argv[0]} did not finish: the menu shows rlx after its next refresh")
            if argv[0].startswith("kbuildsycoca"):
                break  # one KDE is enough
    elif (
        where == "darwin"
        and LSREGISTER.exists()
        and not _run_tool([str(LSREGISTER), "-u" if removed else "-f", str(bundle())])
    ):
        notes.append("Launch Services did not answer: Spotlight finds rlx after its next scan")
    return notes


def _run_tool(argv: Sequence[str]) -> bool:
    """The one place the entry runs a tool of the OS (``core.spawn.SEAMS``): a menu cache's or
    Launch Services', bounded, quiet, with no agent's identity. Whether it succeeded."""
    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TOOL_SECONDS,
            check=False,
            env=spawn.untraced_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


# --- open -----------------------------------------------------------------------------------------


def open_from_entry(platform: str | None = None) -> None:
    """What the entry runs: rlx in the person's terminal, through the tray's own path
    (``services.tray.open_rlx_in_terminal``) with App settings' terminal. :class:`AppEntryError`
    when no terminal app is found."""
    from aisquare.core.config import load_config
    from aisquare.core.spawn import place_env_vars
    from aisquare.services import service_host, tray

    terminal = ""
    try:
        terminal = load_config().tray.terminal
    except Exception:  # an unreadable config.toml still opens rlx, in the detected terminal
        terminal = ""
    try:
        tray.open_rlx_in_terminal(
            sys.platform if platform is None else platform,
            terminal=terminal,
            folder=service_host.service_dir(),
            carry=tuple(place_env_vars()),
        )
    except tray.TrayError as exc:
        raise AppEntryError(str(exc)) from exc
