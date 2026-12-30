"""rlx in the installed apps (AE1, owner-reported for 0.10.3): an entry with rlx's icon that opens
rlx in the person's own terminal, as the tray's *Open rlx* does.

- **Linux:** ``$XDG_DATA_HOME/applications/rlx.desktop`` (``~/.local/share`` by default), with
  the icon in ``$XDG_DATA_HOME/icons/hicolor``: ``scalable/apps/rlx.svg`` and PNGs at the sizes
  KDE's and GNOME's menus draw (:data:`SIZES`). Then the desktop's menu caches are refreshed
  where a tool for it exists (``update-desktop-database``, ``kbuildsycoca6``/``kbuildsycoca5``);
  none there is no failure.
- **macOS:** ``~/Applications/rlx Terminal.app`` (:data:`MAC_NAME`), a minimal bundle whose
  program opens rlx and exits,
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
(``rlx-<tag>``, :func:`entry_id`). One the person removed (``rlx app-entry remove``, the Trash,
a menu editor, ``rm``) is not written back by an update, until they install it again; a hide a
menu editor wrote into it is kept (:data:`KEPT_KEYS`). rlx keeps its record beside the entries
(:data:`LEDGER`), so every home reads it.

**Only ours.** Every file carries a marker (:func:`is_ours`): the ``.desktop`` file's
:data:`DESKTOP_MARKER` key, the SVG's :data:`SVG_MARKER` comment, the PNGs' ``tEXt`` chunk
(:data:`PNG_MARKER`), the bundle's ``Info.plist`` key :data:`BUNDLE_MARKER`. Removing takes away
the marked files alone, and a bundle's folders only once they are empty. A file that cannot be
taken (a folder rlx may not write) is said, never raised (:attr:`Report.not_removed`): the rest
goes on, and the next run takes it (RR1's MINOR 1). ``~/Applications``, which a new Mac does not
have, goes with the last entry when rlx made it and it is empty (:data:`FOLDER_KEY`).

The icons are package data (``aisquare/assets/app_entry/``), rendered from ``core.glyph``'s own
paths by ``scripts/render_app_icons.py`` and held to a fresh render by
``tests/test_app_entry.py``: the CLI never imports ``core.glyph`` (``tests/test_tray_imports``).
"""

from __future__ import annotations

import contextlib
import json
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
from aisquare.core.version import PRODUCT_NAME, __version__, release_name

OPEN_ARGS = ("app-entry", "open")
"""What the entry runs on this install: :func:`open_from_entry`."""
LEDGER = ".rlx-app-entries.json"
"""rlx's record of its entries, beside them (``~/.local/share/applications``, ``~/Applications``;
menus and Finder skip a dotfile): each entry's main file (its ``.desktop`` file, its bundle's
``Info.plist``) by its path, ``written`` or ``removed``. One record every home reads, so a move
back or an uninstall run from any home forgets every entry it takes (:func:`forget`); and kept
by the path written, so a later release that names its files anew never reads a renamed entry
as removed."""
FOLDER_KEY = "."
"""The :data:`LEDGER`'s record of its own folder: ``created`` when rlx made ``~/Applications``
for the bundle (a new Mac has none). The last entry's record forgotten, or the ledger deleted by
``--purge``, takes the folder too while it is empty (:func:`_take_made_folder`); one the person
made, or put anything in, stays (RR1's NIT 3)."""
CREATED = "created"
"""The :data:`FOLDER_KEY` record's one value."""
HIDDEN_BY_PERSON = "hidden from your menu by you"
"""What the status and the Doctor's row add when a menu editor hid rlx's own entry."""
KEPT_KEYS = ("NoDisplay", "Hidden")
"""The ``.desktop`` keys a menu editor writes into rlx's own file to hide it: the person's
choice, kept when the entry is rewritten."""
BUNDLE_ID = "studio.aisquare.rlx.terminal"
"""The macOS bundle's identifier (a named home's adds ``.<tag>``): its own, never the rlx app's
(``studio.aisquare.rlx``, ``/Applications/rlx.app``), so Spotlight lists both apart."""
MAC_NAME = f"{PRODUCT_NAME} Terminal"
"""The macOS bundle's name (``~/Applications/rlx Terminal.app``), beside the rlx app's ``rlx``.
On Linux the entry is ``rlx``."""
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
VERSION_KEY = "X-AISquare-App-Entry-Version"
"""The ``.desktop`` key naming the release that wrote it (the bundle's is its ``Info.plist``'s
``CFBundleShortVersionString``): what :func:`entry_status` compares, with the program and the
icons, never the ``PATH`` it carries."""
NOT_OPENED = "rlx did not open"
NOT_OPENED_WHY = "This rlx cannot open from your apps. Open your terminal and start rlx there."
"""What the entry itself says when the rlx it runs cannot open from it: a release from before
the entry (after a move back), or one that ended with no word of its own. Plain words, no
command (R13)."""
OSASCRIPT = "/usr/bin/osascript"
ALERT_SECONDS = 300.0
"""How long the macOS alert waits for the person before it gives up (and its tool's bound)."""

Platform = Literal["linux", "darwin"]
State = Literal["in place", "stale", "absent", "removed", "named", "not here"]


class AppEntryError(Exception):
    """Why the entry could not be written or opened, in words for the person."""


class NotInstalled(AppEntryError):
    """This rlx is a checkout, a development venv or uvx's cache: an app entry opens an
    installed rlx, so there is none to write here (read as "not here", never a warning)."""


@dataclass(frozen=True)
class Report:
    """What :func:`write_entry` or :func:`remove_entry` did: its files, and anything to say."""

    files: tuple[Path, ...] = ()
    notes: tuple[str, ...] = ()
    where: Path | None = None
    """The entry as a person finds it: the ``.desktop`` file, or the bundle."""
    not_removed: tuple[tuple[Path, str], ...] = ()
    """Each of rlx's files that could not be taken away, with the OS's reason (a folder rlx may
    not write): said by every caller, never raised (RR1's MINOR 1)."""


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


def mac_name() -> str:
    """``rlx Terminal``, or ``rlx Terminal (<home's folder>)`` for a named home's bundle."""
    from aisquare.services import service_login

    named = service_login.named_home()
    return MAC_NAME if named is None else f"{MAC_NAME} ({named.name})"


def bundle() -> Path:
    """``~/Applications/rlx Terminal.app`` (a named home's, ``rlx Terminal (<folder>).app``)."""
    return applications_dir() / f"{mac_name()}.app"


def earlier_bundle() -> Path:
    """Where a release candidate of this entry put this home's bundle (``~/Applications/
    rlx.app``, ``rlx-<tag>.app``), with the rlx app's own name: removed on the next write when it
    carries rlx's marker. The rlx app's own ``/Applications/rlx.app`` is never looked at."""
    return applications_dir() / f"{entry_id()}.app"


def bundle_files(app: Path | None = None) -> dict[Path, str]:
    """Each file of the bundle rlx writes (this home's, or ``app``), by what it is."""
    contents = (bundle() if app is None else app) / "Contents"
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
        raise NotInstalled(_not_installed_words(str(exc))) from exc
    carried = service_login.service_env()
    if service_login.named_home() is None:
        carried = {name: value for name, value in carried.items() if name == "PATH"}
    return [str(program), *OPEN_ARGS], carried


def _not_installed_words(reason: str) -> str:
    """The login item's refusal (``service_login.entry_point``) in the entry's own words."""
    from aisquare.services import install_route

    route = install_route.detect()
    if route.kind in (install_route.EDITABLE, install_route.VENV, install_route.UVX):
        return f"this rlx is {route.describe()}: an app entry opens an installed rlx"
    return f"an app entry opens an installed rlx: {reason}"


_RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


def _desktop_string(text: str) -> str:
    """A Desktop Entry string value's own escapes: a backslash, a newline, a tab and a carriage
    return written as ``\\\\``, ``\\n``, ``\\t`` and ``\\r``, so no value adds a key or a line."""
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t").replace("\r", "\\r")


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
    return _desktop_string(line).replace("%", "%%")


def _open_or_say(argv: Sequence[str], say: Sequence[str], *, if_there: str | None = None) -> str:
    """The shell line the entry runs: ``argv``, and when it fails, ``say`` (the OS's own way to
    tell the person, only where ``if_there`` is installed when it is named): so an rlx that
    cannot open from the entry (one from before it, after a move back) never fails unseen."""
    said = shlex.join(say)
    if if_there is not None:
        said = f"{{ command -v {if_there} >/dev/null 2>&1 && {said}; }}"
    return f"{shlex.join(argv)} || {said}"


def mac_alert(text: str, title: str = NOT_OPENED) -> list[str]:
    """macOS's alert saying ``title`` and ``text`` (``osascript``, its words passed as
    arguments, never into the script)."""
    return [
        OSASCRIPT,
        "-e",
        "on run argv",
        "-e",
        "display alert (item 1 of argv) message (item 2 of argv) giving up after "
        f"{int(ALERT_SECONDS) - 10}",
        "-e",
        "end run",
        title,
        text,
    ]


def linux_notice(text: str, title: str = NOT_OPENED) -> list[str]:
    """A desktop notification saying ``title`` and ``text`` (``notify-send``)."""
    return ["notify-send", "-a", PRODUCT_NAME, "-i", entry_id(), title, text]


def desktop_text(
    argv: Sequence[str], env: Mapping[str, str], kept: Mapping[str, str] | None = None
) -> str:
    """The ``.desktop`` file: an application in the Development and Utility menus, opening rlx
    by :func:`desktop_exec`, with its icon by name and :data:`DESKTOP_MARKER`."""
    name = entry_id()
    lines = [
        "[Desktop Entry]",
        "Type=Application",
        "Version=1.4",
        f"Name={_desktop_string(display_name())}",
        f"Comment={COMMENT}",
        f"Exec={desktop_exec(['/bin/sh', '-c', linux_line(argv)], env)}",
        f"TryExec={_desktop_string(argv[0])}",
        f"Icon={name}",
        "Terminal=false",
        "StartupNotify=false",
        "Categories=Development;",
        "Keywords=agents;claude;codex;terminal;tmux;",
        f"{DESKTOP_MARKER}={name}",
        f"{VERSION_KEY}={__version__}",
        *(f"{key}={value}" for key, value in (kept or {}).items()),
    ]
    return "\n".join(lines) + "\n"


def linux_line(argv: Sequence[str]) -> str:
    """What the ``.desktop`` entry runs through ``/bin/sh -c``: rlx, else a notice."""
    return _open_or_say(argv, linux_notice(NOT_OPENED_WHY), if_there="notify-send")


def mac_line(argv: Sequence[str]) -> str:
    """What the bundle's program runs: rlx, else an alert."""
    return _open_or_say(argv, mac_alert(NOT_OPENED_WHY))


def program_text(argv: Sequence[str], env: Mapping[str, str]) -> str:
    """The bundle's program: a shell script that sets what the entry carries and runs
    :func:`open_from_entry` on this install, then ends (Launch Services starts it with launchd's
    environment, never a shell profile's)."""
    lines = ["#!/bin/sh", "# rlx's app entry: opens rlx in your terminal app, or says why not."]
    lines += [f"export {name}={shlex.quote(value)}" for name, value in env.items()]
    lines.append(mac_line(argv))
    return "\n".join(lines) + "\n"


def info_plist() -> bytes:
    from aisquare.services import service_login

    tag = service_login.home_tag()
    return plistlib.dumps(
        {
            "CFBundleName": mac_name(),
            "CFBundleDisplayName": mac_name(),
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
        entry = desktop_file(environ)
        kept = _hidden_by_person(entry)
        files = {entry: (desktop_text(argv, env, kept).encode(), 0o644)}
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
        # The bundle is ours as a whole, by its Info.plist: one that is not, rlx leaves alone
        # (folders with no Info.plist left in them, from files taken out one by one, are ours).
        if (bundle() / "Contents" / "Info.plist").exists() and not _bundle_is_ours():
            raise AppEntryError(f"{paths.shown(bundle())} is there and is not rlx's: left as it is")
    else:
        for path in files:
            if path.exists() and not is_ours(path):
                raise AppEntryError(f"{paths.shown(path)} is there and is not rlx's: left as it is")
    made = where == "darwin" and not os.path.lexists(applications_dir())
    try:
        for path, (data, mode) in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic.write_replacing(path, data)
            path.chmod(mode)
    except OSError as exc:
        what = paths.shown(Path(exc.filename)) if exc.filename else "a file of it"
        raise AppEntryError(f"{what} could not be written ({exc.strerror or exc})") from exc
    _mark(where, environ, written=True, made_folder=made)
    notes = _let_the_desktop_know(where, environ, removed=False)
    left: tuple[tuple[Path, str], ...] = ()
    if where == "darwin":
        earlier = earlier_bundle()
        if earlier != bundle() and is_ours(earlier / "Contents" / "Info.plist"):
            taken = remove_files(list(bundle_files(earlier)), where, environ)
            forget(taken.files, where, environ)
            notes += taken.notes
            left = taken.not_removed
    shown = desktop_file(environ) if where == "linux" else bundle()
    return Report(tuple(files), tuple(notes), shown, left)


def ours_in_place(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> list[Path]:
    """This home's entry files that are there and rlx's (what :func:`remove_entry` takes away):
    the ``.desktop`` file and icons, or the bundle's files once its ``Info.plist`` is ours."""
    where = platform_of(platform, environ)
    if where == "linux":
        return [p for p in (desktop_file(environ), *icon_files(environ)) if is_ours(p)]
    if where == "darwin" and _bundle_is_ours():
        return [p for p in bundle_files() if p.is_file() and not p.is_symlink()]
    return []


def ours_everywhere(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> list[Path]:
    """Every home's entry files that are rlx's: ``rlx`` and each named home's ``rlx-<tag>``,
    found by their markers (``rlx uninstall`` from the default home or with ``--all``, and a
    move back to a release before the entry)."""
    where = platform_of(platform, environ)
    found: list[Path] = []
    if where == "linux":
        apps = desktop_file(environ).parent
        icons = data_home(environ) / "icons" / "hicolor"
        candidates = [
            *apps.glob(f"{PRODUCT_NAME}.desktop"),
            *apps.glob(f"{PRODUCT_NAME}-*.desktop"),
        ]
        for size in ("scalable", *(f"{s}x{s}" for s in SIZES)):
            folder = icons / size / "apps"
            for pattern in (f"{PRODUCT_NAME}.*", f"{PRODUCT_NAME}-*.*"):
                candidates += [p for p in folder.glob(pattern) if p.suffix in (".svg", ".png")]
        found = [p for p in sorted(set(candidates)) if is_ours(p)]
    elif where == "darwin":
        folder = applications_dir()
        patterns = (f"{MAC_NAME}.app", f"{MAC_NAME} (*).app", f"{PRODUCT_NAME}.app")
        bundles = {hit for pattern in patterns for hit in folder.glob(pattern)}
        for app in sorted(bundles | set(folder.glob(f"{PRODUCT_NAME}-*.app"))):
            if is_ours(app / "Contents" / "Info.plist"):
                found += [p for p in bundle_files(app) if p.is_file() and not p.is_symlink()]
    return found


def remove_entry(
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    remember: bool = True,
) -> Report:
    """Take away this home's entry files, those that carry rlx's marker alone. ``remember``:
    record that the person removed it, so no update writes it back (not when ``rlx uninstall``
    takes it with the rest: a later install adds it again)."""
    report = remove_files(ours_in_place(platform, environ), platform, environ)
    where = platform_of(platform, environ)
    if remember and where is not None:
        _mark(where, environ, written=False)
    else:
        forget(report.files, platform, environ)
    return report


def remove_files(
    files: Sequence[Path], platform: str | None = None, environ: Mapping[str, str] | None = None
) -> Report:
    """Take away ``files`` (from :func:`ours_in_place` or :func:`ours_everywhere`), each only
    while it is still rlx's: a ``.desktop`` file or icon by its own marker, a bundle's files
    by its ``Info.plist``'s, which goes last. A bundle's folders go only once empty."""
    where = platform_of(platform, environ)
    gone: list[Path] = []
    left: list[tuple[Path, str]] = []
    apps: list[Path] = []
    taken: list[Path] = []
    if where == "darwin":
        for path in files:
            app = _bundle_of(path)
            if app not in apps and is_ours(app / "Contents" / "Info.plist"):
                apps.append(app)
        for app in apps:
            owned = bundle_files(app)
            for path in sorted(owned, key=lambda p: p.name == "Info.plist"):
                try:
                    if path in files and path.is_file() and not path.is_symlink():
                        path.unlink()
                        gone.append(path)
                except OSError as exc:
                    # The rest of this bundle stays, its Info.plist with it: still rlx's, so the
                    # next run finds it and takes it (RR1's MINOR 1).
                    left.append((path, _reason(exc)))
                    break
            else:
                taken.append(app)
                contents = app / "Contents"
                for folder in (contents / "MacOS", contents / "Resources", contents, app):
                    try:
                        if folder.is_dir() and not folder.is_symlink():
                            folder.rmdir()  # only an empty one: anything else in it is not ours
                    except OSError:
                        break
    elif where == "linux":
        for path in files:
            try:
                if is_ours(path):
                    path.unlink()
                    gone.append(path)
            except OSError as exc:  # each file is rlx's by its own marker: the others still go
                left.append((path, _reason(exc)))
    notes: list[str] = []
    if gone and where == "linux":
        notes = _let_the_desktop_know(where, environ, removed=True)
    for app in taken:  # a bundle that stays is still there to open: Launch Services keeps it
        notes += _let_the_desktop_know(where, environ, removed=True, app=app)
    return Report(tuple(gone), tuple(notes), not_removed=tuple(left))


def _bundle_of(path: Path) -> Path:
    """The bundle one of its files (:func:`bundle_files`) is in."""
    return path.parents[2] if path.parent.name in ("MacOS", "Resources") else path.parents[1]


def _reason(exc: OSError) -> str:
    return exc.strerror or str(exc) or type(exc).__name__


def not_removed_words(report: Report) -> str | None:
    """What :attr:`Report.not_removed` holds, in words: each file and why it could not be
    deleted; ``None`` when every file went."""
    if not report.not_removed:
        return None
    return "; ".join(
        f"{paths.shown(path)} could not be deleted ({why})" for path, why in report.not_removed
    )


def entries_left(report: Report) -> str:
    """The entries :attr:`Report.not_removed`'s files belong to, as a person deletes them: the
    bundle (``~/Applications/rlx Terminal.app``), or the ``.desktop`` file or icon itself."""
    entries = (
        _bundle_of(path) if path.parent.name in ("MacOS", "Resources", "Contents") else path
        for path, _ in report.not_removed
    )
    return ", ".join(paths.shown(entry) for entry in dict.fromkeys(entries))


def entry_status(platform: str | None = None, environ: Mapping[str, str] | None = None) -> Status:
    """Whether this home's entry is in place, and as this install would write it: its program,
    its release and its icons (not the ``PATH`` it carries, which is the writing shell's)."""
    from aisquare.services import service_login

    where = platform_of(platform, environ)
    if where is None:
        return Status("not here", detail="rlx adds an app entry on macOS and on a Linux desktop")
    main = desktop_file(environ) if where == "linux" else bundle() / "Contents" / "Info.plist"
    shown = desktop_file(environ) if where == "linux" else bundle()
    files = tuple(wanted_files(where, environ))
    if not is_ours(main):
        if removed_by_person(where, environ):
            return Status("removed", shown, "removed by you; adding it again puts it back")
        if service_login.named_home() is not None:
            # SV2's own words for what names it, as its installer line says them (#8864 NIT).
            named_by = service_login._named_by()
            return Status(
                "named",
                shown,
                f"this home is named by {named_by}, and a named home gets one only when asked",
            )
        try:
            entry_command()
        except NotInstalled as exc:
            return Status("not here", detail=str(exc))
        except AppEntryError:
            pass
        return Status("absent", shown, "not in place")
    try:
        differs = _differs(where, environ)
    except AppEntryError as exc:
        return Status("in place", shown, f"in place (not compared: {exc})", files)
    if differs is not None:
        return Status("stale", shown, f"in place, but {differs}", files)
    if where == "linux" and _hidden_by_person(main):
        return Status("in place", shown, f"in place, {HIDDEN_BY_PERSON}", files)
    return Status("in place", shown, "in place", files)


def _differs(where: Platform, environ: Mapping[str, str] | None) -> str | None:
    """How the entry in place differs from what this install writes: another program, another
    release, or another icon; ``None`` when it does not."""
    argv, _env = entry_command()
    if where == "linux":
        keys = _desktop_keys(desktop_file(environ))
        if keys.get("TryExec") != _desktop_string(argv[0]):
            return "it opens another install of rlx"
        if keys.get(VERSION_KEY) != __version__:
            return _written_by(keys.get(VERSION_KEY))
        icons = icon_files(environ)
    else:
        contents = bundle() / "Contents"
        try:
            info = plistlib.loads((contents / "Info.plist").read_bytes())
            program = (contents / "MacOS" / PRODUCT_NAME).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return "it cannot be read"
        if mac_line(argv) not in program.splitlines():
            return "it opens another install of rlx"
        if info.get("CFBundleShortVersionString") != __version__:
            return _written_by(info.get("CFBundleShortVersionString"))
        icons = {contents / "Resources" / f"{PRODUCT_NAME}.icns": "rlx.icns"}
    for path, name in icons.items():
        if not _holds(path, asset(name)):
            return "its icon is not this release's"
    return None


def _written_by(release: object) -> str:
    """Which release wrote an entry that is not this one's (``release_name``, VR1)."""
    if isinstance(release, str) and release:
        return f"{release_name(release)} wrote it"
    return "an earlier rlx wrote it"


def _desktop_keys(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def wanted_files(where: Platform, environ: Mapping[str, str] | None = None) -> list[Path]:
    if where == "linux":
        return [desktop_file(environ), *icon_files(environ)]
    return list(bundle_files())


def _holds(path: Path, data: bytes) -> bool:
    try:
        return path.read_bytes() == data
    except OSError:
        return False


def removed_by_person(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> bool:
    """Whether the person took this home's entry away: with ``rlx app-entry remove``, or through
    the OS (the Trash, the desktop's menu editor, ``rm``) once rlx had written it there. Either
    way no update writes it back, as a login item taken away in the OS's own settings stays
    away; adding it again (``rlx app-entry install``) is theirs to do. Read from the
    :data:`LEDGER` by this entry's own path."""
    where = platform_of(platform, environ)
    if where is None:
        return False
    main = _main_file(where, environ)
    said = _ledger(where, environ).get(str(main))
    return said == "removed" or (said == "written" and not is_ours(main))


def forget(
    files: Sequence[Path], platform: str | None = None, environ: Mapping[str, str] | None = None
) -> None:
    """Forget the entries ``files`` were (their main files' records): ``rlx uninstall`` and a
    move back take them as rlx's own doing, for every home at once, and the next install writes
    them again. Best effort: the ledger that cannot be written keeps its records."""
    where = platform_of(platform, environ)
    if where is None:
        return
    mains = _mains(files)
    with contextlib.suppress(OSError):  # best effort: the entry is as it is either way
        record = _ledger(where, environ)
        left = {key: value for key, value in record.items() if key not in mains}
        if left != record:
            _write_ledger(where, environ, left)


def record_held(
    *,
    every_home: bool,
    taking: Sequence[Path] = (),
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """The :data:`LEDGER`, where it holds a record that outlives the uninstall taking the entry
    files ``taking`` (which forgets theirs, :func:`forget`), so what ``rlx uninstall`` keeps and
    ``--purge`` would take: any such record for a machine-wide run (the file), this home's own
    for a named home's run (the ledger is every home's). A ledger that cannot be read outlives
    it too (nothing rewrites it). ``None`` where none does: the ledger then goes with the
    entries. A plain uninstall keeps it, as it keeps ``config.toml``, so an entry the person
    removed stays removed after a reinstall (review of #875, #8864 MINOR)."""
    where = platform_of(platform, environ)
    if where is None:
        return None
    ledger = ledger_file(where, environ)
    if not ledger.is_file() or ledger.is_symlink():
        return None
    taken = _mains(taking)
    record = _ledger(where, environ)
    if every_home:
        entries = [key for key in record if key != FOLDER_KEY]  # the folder's mark goes with them
        return ledger if not record or any(key not in taken for key in entries) else None
    mine = str(_main_file(where, environ))
    return ledger if mine in record and mine not in taken else None


def drop_record(
    *, every_home: bool, platform: str | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """``rlx uninstall --purge``'s take of :func:`record_held`: the ledger deleted for a
    machine-wide run, this home's record in it forgotten for a named home's. Why it could not
    be, else ``None``."""
    where = platform_of(platform, environ)
    if where is None:
        return None
    try:
        if every_home:
            ledger = ledger_file(where, environ)
            made = _ledger(where, environ).get(FOLDER_KEY) == CREATED
            if ledger.is_file() and not ledger.is_symlink():
                ledger.unlink()
                if made:
                    _take_made_folder(ledger.parent)
        else:
            record = _ledger(where, environ)
            if record.pop(str(_main_file(where, environ)), None) is not None:
                _write_ledger(where, environ, record)  # the other homes' records stay
    except OSError as exc:
        return str(exc) or type(exc).__name__
    return None


def _mains(files: Sequence[Path]) -> set[str]:
    """The entries' main files among ``files`` (their ``.desktop`` file, their bundle's
    ``Info.plist``), as the :data:`LEDGER` keeps them."""
    return {str(path) for path in files if path.suffix == ".desktop" or path.name == "Info.plist"}


def _main_file(where: Platform, environ: Mapping[str, str] | None) -> Path:
    return desktop_file(environ) if where == "linux" else bundle() / "Contents" / "Info.plist"


def ledger_file(where: Platform, environ: Mapping[str, str] | None = None) -> Path:
    folder = desktop_file(environ).parent if where == "linux" else applications_dir()
    return folder / LEDGER


def _ledger(where: Platform, environ: Mapping[str, str] | None) -> dict[str, str]:
    try:
        found = json.loads(ledger_file(where, environ).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in found.items()
        if v in ("written", "removed") or (k == FOLDER_KEY and v == CREATED)
    }


def _write_ledger(
    where: Platform, environ: Mapping[str, str] | None, record: dict[str, str]
) -> None:
    target = ledger_file(where, environ)
    if not any(key != FOLDER_KEY for key in record):  # no entry's record left
        if target.is_file() and not target.is_symlink():
            target.unlink()
            if record.get(FOLDER_KEY) == CREATED:
                _take_made_folder(target.parent)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic.write_replacing(target, json.dumps(record, indent=1, sort_keys=True) + "\n")


def _mark(
    where: Platform,
    environ: Mapping[str, str] | None,
    *,
    written: bool,
    made_folder: bool = False,
) -> None:
    """Record this home's entry as rlx wrote it, or as the person removed it; and that rlx made
    the folder it is in (``made_folder``, :data:`FOLDER_KEY`)."""
    with contextlib.suppress(OSError):  # best effort: the entry is as it is either way
        record = _ledger(where, environ)
        record[str(_main_file(where, environ))] = "written" if written else "removed"
        if made_folder:
            record[FOLDER_KEY] = CREATED
        _write_ledger(where, environ, record)


def _take_made_folder(folder: Path) -> None:
    """The folder rlx made for its entries (``~/Applications``), once nothing is left in it:
    ``rmdir`` takes only an empty one, so anything the person put there keeps it, Finder's
    ``.DS_Store`` too. Best effort, never said: it is empty either way."""
    with contextlib.suppress(OSError):
        if not folder.is_symlink():
            folder.rmdir()


def _hidden_by_person(entry: Path) -> dict[str, str]:
    """The hide a menu editor wrote into rlx's own ``.desktop`` file (:data:`KEPT_KEYS`)."""
    if not is_ours(entry):
        return {}
    keys = _desktop_keys(entry)
    return {key: "true" for key in KEPT_KEYS if keys.get(key, "").strip().lower() == "true"}


def write_if_wanted(
    platform: str | None = None, environ: Mapping[str, str] | None = None
) -> str | None:
    """What the installer, ``rlx init`` and an update run: write or refresh the default home's
    entry, unless the person removed it. A named home's is refreshed only when it has one. A
    line for the person, or ``None`` when there is nothing to say (no entry here, or the
    person's choice kept)."""
    from aisquare.services import service_login

    where = platform_of(platform, environ)
    if where is None or removed_by_person(platform, environ):
        return None
    state = entry_status(platform, environ).state
    if state == "in place":
        return None  # nothing changed: no file rewritten, no menu or Launch Services refresh
    if service_login.named_home() is not None and state != "stale":
        return None  # a named home's is written only when asked, then refreshed
    try:
        report = write_entry(platform, environ)
    except NotInstalled:
        return None  # a development install: an app entry opens an installed rlx
    except (AppEntryError, OSError) as exc:  # never fails init, the installer or an update
        return f"rlx's app entry was not written: {exc}"
    shown = desktop_file(environ) if where == "linux" else bundle()
    left = not_removed_words(report)  # an earlier bundle that stays: said, never a failure
    notes = (*report.notes, *(() if left is None else (f"an earlier entry stays: {left}",)))
    return f"rlx's app entry is in place ({paths.shown(shown)})" + "".join(f"; {n}" for n in notes)


# --- the desktop ----------------------------------------------------------------------------------


def _let_the_desktop_know(
    where: Platform | None,
    environ: Mapping[str, str] | None,
    *,
    removed: bool,
    app: Path | None = None,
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
        and not _run_tool([str(LSREGISTER), "-u" if removed else "-f", str(app or bundle())])
    ):
        notes.append("Launch Services did not answer: Spotlight finds rlx after its next scan")
    return notes


def say_on_the_desktop(text: str, platform: str | None = None, *, title: str = NOT_OPENED) -> bool:
    """Tell the person why rlx did not open, where they clicked: macOS's alert, or a desktop
    notification where ``notify-send`` is. Whether it was said. With a ``title``, what the menu
    bar says as it goes, with no menu left to say it in (``tray.Tray.stop_agents_and_quit``)."""
    where = platform_of(platform)
    if where == "darwin":
        return _run_tool(mac_alert(text, title), seconds=ALERT_SECONDS)
    if where == "linux" and shutil.which("notify-send") is not None:
        return _run_tool(linux_notice(text, title))
    return False


def _run_tool(argv: Sequence[str], seconds: float = TOOL_SECONDS) -> bool:
    """The one place the entry runs a tool of the OS (``core.spawn.SEAMS``): a menu cache's,
    Launch Services', or the alert or notice that says why rlx did not open; bounded, quiet,
    with no agent's identity. Whether it succeeded."""
    try:
        done = subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=seconds,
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
