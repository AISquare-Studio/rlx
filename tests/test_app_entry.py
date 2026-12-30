"""rlx in the installed apps, with its icon, opening rlx in the person's terminal (AE1, the
owner's report of 2026-12-05): the Linux ``.desktop`` entry and icons, the macOS
``~/Applications/rlx.app`` bundle, who writes them, and that only rlx's own files are removed.

Every folder is the test's own and no OS tool runs (``tests/conftest.py::no_real_app_entry``,
``no_real_login_item``, which names an installed ``rlx`` at ``<tmp>/os-login/bin/rlx``).
"""

from __future__ import annotations

import contextlib
import json
import os
import plistlib
import shutil
import struct
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import paths, spawn
from aisquare.core.version import __version__ as VERSION
from aisquare.services import app_entry, service_login, tray
from tests.conftest import AppEntryOs
from tests.test_lifecycle_upgrade import machine, tool  # noqa: F401 - fixtures, by name

ROOT = Path(__file__).resolve().parent.parent
REAL_DATA_HOME = app_entry.data_home
REAL_NAMED_HOME = service_login._named_home
REAL_APPLICATIONS_DIR = app_entry.applications_dir
"""The XDG and ~/Applications rules as shipped: the suite's guard (``no_real_app_entry``)
replaces both for every test, so the tests of the rules call these, which write nothing."""

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="native Windows has no app entry (install.ps1 is 0.10.4's)"
)
LINUX: dict[str, str] = {}
"""A Linux desktop's environment: no WSL variable."""


@pytest.fixture(autouse=True)
def default_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """The default home, as for a person (the suite's own is a named one, which gets no entry
    unless asked; :func:`test_a_named_home_gets_no_entry_unless_asked` says so)."""
    monkeypatch.setattr(service_login, "_named_home", lambda: None)


def cli(*args: str) -> Result:
    return CliRunner().invoke(app, list(args))


@pytest.fixture
def path_env(monkeypatch: pytest.MonkeyPatch) -> str:
    """The PATH the person's shell has when the entry is written: what the entry carries."""
    found = "/home/u/.local/bin:/usr/bin:/bin"
    monkeypatch.setenv("PATH", found)
    return found


def _desktop(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines[0] == "[Desktop Entry]"
    return dict(line.split("=", 1) for line in lines[1:] if line)


# --- the Linux entry ------------------------------------------------------------------------------


def test_the_desktop_entry_opens_rlx_through_this_install_with_the_shells_path(
    path_env: str,
) -> None:
    report = app_entry.write_entry("linux", LINUX)
    entry = app_entry.desktop_file()
    assert entry in report.files
    keys = _desktop(entry.read_text(encoding="utf-8"))
    program = str(service_login.entry_point())
    assert keys["Type"] == "Application"
    assert keys["Name"] == "rlx"
    assert keys["Exec"].startswith(f"env PATH={path_env} /bin/sh -c ")
    assert f"{program} app-entry open || " in keys["Exec"]
    assert "notify-send" in keys["Exec"]
    assert keys[app_entry.VERSION_KEY] == VERSION
    assert keys["TryExec"] == program
    assert keys["Icon"] == "rlx"
    assert keys["Terminal"] == "false"
    assert keys["Categories"] == "Development;"  # one main category: listed once in KDE's menu
    assert keys["Version"] == "1.4"  # desktop-file-validate's known versions
    assert keys[app_entry.DESKTOP_MARKER] == "rlx"
    assert "`" not in keys["Comment"] and "rlx " not in keys["Comment"].lower()[:4]


def test_the_icons_go_where_kde_and_gnome_look_and_carry_rlxs_marker() -> None:
    app_entry.write_entry("linux", LINUX)
    root = app_entry.data_home() / "icons" / "hicolor"
    svg = root / "scalable" / "apps" / "rlx.svg"
    assert app_entry.SVG_MARKER in svg.read_text(encoding="utf-8")
    for size in app_entry.SIZES:
        png = root / f"{size}x{size}" / "apps" / "rlx.png"
        data = png.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack(">II", data[16:24]) == (size, size)
        assert app_entry.PNG_MARKER in data
        assert app_entry.is_ours(png)


def test_the_menus_are_told_where_a_tool_for_it_exists(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = {"update-desktop-database", "kbuildsycoca6", "kbuildsycoca5"}
    monkeypatch.setattr(shutil, "which", lambda name: name if name in there else None)
    app_entry.write_entry("linux", LINUX)
    apps = str(app_entry.desktop_file().parent)
    assert no_real_app_entry.calls == [
        ["update-desktop-database", "-q", apps],
        ["kbuildsycoca6"],  # one KDE is enough
    ]


def test_no_tool_for_the_menus_is_no_failure(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    report = app_entry.write_entry("linux", LINUX)
    assert app_entry.desktop_file().is_file()
    assert no_real_app_entry.calls == []
    assert report.notes == ()


def test_a_tool_that_fails_is_said_and_the_entry_stays(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: name)
    no_real_app_entry.ok = False
    report = app_entry.write_entry("linux", LINUX)
    assert app_entry.desktop_file().is_file()
    assert any("update-desktop-database did not finish" in note for note in report.notes)


@pytest.mark.parametrize(
    ("word", "quoted"),
    [
        ("/usr/bin", "/usr/bin"),
        ("PATH=/a b:/c", '"PATH=/a b:/c"'),
        ('say "hi"', '"say \\\\"hi\\\\""'),
        ("100%", "100%%"),
        ("a\nb", '"a\\nb"'),
        ("PATH=/home/o'brien/bin", '"PATH=/home/o\'brien/bin"'),
        ("a\tb", '"a\\tb"'),
        ("$HOME/x", '"\\\\$HOME/x"'),
    ],
)
def test_exec_quotes_each_word_as_the_desktop_entry_spec_says(word: str, quoted: str) -> None:
    assert app_entry.desktop_exec([word], {}) == quoted


def test_in_wsl_and_on_windows_no_entry_is_written() -> None:
    assert app_entry.platform_of("linux", {"WSL_DISTRO_NAME": "Ubuntu"}) is None
    assert app_entry.platform_of("win32", {}) is None
    with pytest.raises(app_entry.AppEntryError):
        app_entry.write_entry("win32", {})
    assert app_entry.entry_status("linux", {"WSL_DISTRO_NAME": "Ubuntu"}).state == "not here"
    assert not app_entry.desktop_file().exists()


# --- the macOS bundle -----------------------------------------------------------------------------


def test_the_bundle_is_a_minimal_app_in_the_persons_own_applications(path_env: str) -> None:
    report = app_entry.write_entry("darwin", {})
    bundle = app_entry.bundle()
    assert bundle.parent == app_entry.applications_dir()
    assert bundle.parent != Path("/Applications")
    contents = bundle / "Contents"
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    assert bundle.name == "rlx Terminal.app"
    assert info["CFBundleName"] == info["CFBundleDisplayName"] == "rlx Terminal"
    assert info["CFBundleIdentifier"] == "studio.aisquare.rlx.terminal"  # never the rlx app's
    assert info["CFBundleExecutable"] == "rlx"
    assert info["CFBundleIconFile"] == "rlx"
    assert info["CFBundlePackageType"] == "APPL"
    assert info[app_entry.BUNDLE_MARKER] == "rlx"
    program = contents / "MacOS" / "rlx"
    assert program.stat().st_mode & 0o111
    text = program.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")
    assert f"export PATH={path_env}\n" in text
    last = text.rstrip().splitlines()[-1]
    assert last.startswith(f"{service_login.entry_point()} app-entry open || {app_entry.OSASCRIPT}")
    assert app_entry.NOT_OPENED in last and "giving up after" in last
    icns = (contents / "Resources" / "rlx.icns").read_bytes()
    assert icns[:4] == b"icns" and struct.unpack(">I", icns[4:8])[0] == len(icns)
    assert set(report.files) == set(app_entry.bundle_files())


def test_the_bundle_is_registered_with_launch_services(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lsregister = tmp_path / "lsregister"
    lsregister.write_text("")
    monkeypatch.setattr(app_entry, "LSREGISTER", lsregister)
    app_entry.write_entry("darwin", {})
    assert no_real_app_entry.calls == [[str(lsregister), "-f", str(app_entry.bundle())]]
    app_entry.remove_entry("darwin", {})
    assert no_real_app_entry.calls[-1] == [str(lsregister), "-u", str(app_entry.bundle())]


def test_a_bundle_that_is_not_rlxs_is_left_alone() -> None:
    contents = app_entry.bundle() / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "someone else's"}))
    with pytest.raises(app_entry.AppEntryError, match="not rlx's"):
        app_entry.write_entry("darwin", {})
    assert app_entry.remove_entry("darwin", {}).files == ()
    assert (contents / "Info.plist").exists()


# --- only ours ------------------------------------------------------------------------------------


def test_remove_takes_away_only_the_files_that_carry_rlxs_marker() -> None:
    app_entry.write_entry("linux", LINUX)
    theirs = app_entry.data_home() / "icons" / "hicolor" / "64x64" / "apps" / "other.png"
    theirs.write_bytes(b"\x89PNG\r\n\x1a\nnot ours")
    entry = app_entry.desktop_file()
    report = app_entry.remove_entry("linux", LINUX)
    assert entry in report.files
    assert not entry.exists()
    assert theirs.exists()
    assert not any(app_entry.data_home().rglob("rlx.png"))


def test_a_desktop_file_someone_else_wrote_is_neither_replaced_nor_removed() -> None:
    entry = app_entry.desktop_file()
    entry.parent.mkdir(parents=True)
    entry.write_text("[Desktop Entry]\nType=Application\nName=rlx\nExec=rlx\n", encoding="utf-8")
    with pytest.raises(app_entry.AppEntryError, match="not rlx's"):
        app_entry.write_entry("linux", LINUX)
    app_entry.remove_entry("linux", LINUX)
    assert entry.read_text(encoding="utf-8").endswith("Exec=rlx\n")


def test_the_bundles_folders_go_only_once_empty() -> None:
    app_entry.write_entry("darwin", {})
    extra = app_entry.bundle() / "Contents" / "Resources" / "notes.txt"
    extra.write_text("the person's")
    report = app_entry.remove_entry("darwin", {})
    assert set(report.files) == set(app_entry.bundle_files())
    assert extra.exists()
    assert not (app_entry.bundle() / "Contents" / "Info.plist").exists()


def test_removed_by_the_person_no_update_writes_it_back_until_they_add_it() -> None:
    app_entry.write_entry("linux", LINUX)
    app_entry.remove_entry("linux", LINUX)
    assert app_entry.removed_by_person("linux", LINUX)
    assert app_entry.write_if_wanted("linux", LINUX) is None
    assert not app_entry.desktop_file().exists()
    assert app_entry.entry_status("linux", LINUX).state == "removed"
    app_entry.write_entry("linux", LINUX)
    assert not app_entry.removed_by_person("linux", LINUX)
    assert app_entry.entry_status("linux", LINUX).state == "in place"


def test_uninstall_removes_it_without_keeping_it_from_a_later_install() -> None:
    app_entry.write_entry("linux", LINUX)
    app_entry.remove_entry("linux", LINUX, remember=False)
    assert not app_entry.removed_by_person()
    assert app_entry.write_if_wanted("linux", LINUX) is not None


# --- whose ----------------------------------------------------------------------------------------


def test_a_named_home_gets_no_entry_unless_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
    assert app_entry.write_if_wanted("linux", LINUX) is None
    assert not any(app_entry.data_home().rglob("*.desktop"))
    assert app_entry.entry_status("linux", LINUX).state == "named"
    report = app_entry.write_entry(
        "linux", LINUX
    )  # asked: rlx app-entry install, run for that home
    entry = app_entry.desktop_file()
    assert entry.name.startswith("rlx-") and entry.name != "rlx.desktop"
    keys = _desktop(entry.read_text(encoding="utf-8"))
    assert keys["Name"] == "rlx (sandbox-home)"
    assert f"{paths.HOME_ENV_VAR}=" in keys["Exec"]  # the suite names its home so
    assert keys["Icon"] == entry.stem
    assert entry in report.files
    # Asked once, it is refreshed with the rest from then on: unchanged, nothing is rewritten;
    # stale (another install's program), it is (NIT 1 of #8785).
    assert app_entry.write_if_wanted("linux", LINUX) is None
    moved = tmp_path / "new-install" / "rlx"
    monkeypatch.setattr(service_login, "entry_point", lambda: moved)
    assert app_entry.entry_status("linux", LINUX).state == "stale"
    assert app_entry.write_if_wanted("linux", LINUX) is not None
    assert _desktop(entry.read_text(encoding="utf-8"))["TryExec"] == str(moved)


def test_init_writes_the_default_homes_entry() -> None:
    result = cli("init", "--yes", "--no-onboard", "--no-service")
    assert result.exit_code == 0, result.output
    found = app_entry.entry_status()
    if app_entry.platform_of() is None:
        assert found.state == "not here"
    else:
        assert found.state == "in place", found


def test_an_update_refreshes_exec_to_the_install_now_in_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path_env: str
) -> None:
    app_entry.write_entry("linux", LINUX)
    assert app_entry.entry_status("linux", LINUX).state == "in place"
    moved = tmp_path / "new-install" / "bin" / "rlx"
    monkeypatch.setattr(service_login, "entry_point", lambda: moved)
    assert app_entry.entry_status("linux", LINUX).state == "stale"
    said = app_entry.write_if_wanted("linux", LINUX)
    assert said is not None and "in place" in said
    keys = _desktop(app_entry.desktop_file().read_text(encoding="utf-8"))
    assert keys["TryExec"] == str(moved)
    assert f"{moved} app-entry open || " in keys["Exec"]
    assert app_entry.entry_status("linux", LINUX).state == "in place"


def test_every_upgrade_writes_it_through_the_new_installs_service_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rlx service refresh`` is the step every upgrade runs on the install it put in place,
    whichever release runs the upgrade (0.10.2.1's too, which knows nothing of the entry): so
    the first update to 0.10.3 is what puts rlx in the installed apps."""
    from aisquare.cli import service as service_cli

    monkeypatch.setattr(service_cli, "_after_an_install", lambda _host: None)
    result = cli("service", "refresh")
    assert result.exit_code == 0, result.output
    if app_entry.platform_of() is None:
        assert "app entry" not in result.output
    else:
        assert "rlx's app entry is in place" in result.output
        assert app_entry.entry_status().state == "in place"
    # Its JSON stays the login item's and the service's (pinned by their own tests).
    assert set(json.loads(cli("--json", "service", "refresh").output)) == {"refreshed", "service"}


def test_a_refresh_after_the_person_removed_it_leaves_it_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aisquare.cli import service as service_cli

    monkeypatch.setattr(service_cli, "_after_an_install", lambda _host: None)
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry("linux", LINUX)
    app_entry.remove_entry("linux", LINUX)
    result = cli("service", "refresh")
    assert "app entry" not in result.output
    assert not app_entry.desktop_file().exists()


# --- opening rlx ----------------------------------------------------------------------------------


def test_the_entry_opens_rlx_through_the_trays_own_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def opened(platform: str, **kwargs: Any) -> None:
        seen.update(kwargs, platform=platform)

    monkeypatch.setattr(tray, "open_rlx_in_terminal", opened)
    config = paths.config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('config_version = 3\n[tray]\nterminal = "wezterm start --"\n')
    app_entry.open_from_entry("linux")
    assert seen["platform"] == "linux"
    assert seen["terminal"] == "wezterm start --"
    assert seen["carry"] == tuple(spawn.place_env_vars())


def test_the_tray_opens_rlx_through_the_same_function(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(tray, "open_rlx_in_terminal", lambda platform, **kw: seen.append(kw))
    tray.Tray(platform="linux", terminal="kitty", carry=("TMUX_TMPDIR",)).open_rlx()
    assert seen == [{"terminal": "kitty", "folder": None, "carry": ("TMUX_TMPDIR",)}]


def test_the_shared_path_opens_the_detected_terminal_on_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(tray, "_spawn_terminal", lambda argv: spawned.append(list(argv)))
    tray.open_rlx_in_terminal("linux", terminal="konsole -e")
    assert spawned[0][:2] == ["konsole", "-e"]
    assert spawned[0][2:] == [sys.executable, "-P", "-m", "aisquare"]


# --- the Doctor, the CLI, the wheel ---------------------------------------------------------------


def test_the_doctor_row_says_whether_it_is_in_place_and_offers_to_write_it() -> None:
    from aisquare.services import diagnostics

    if app_entry.platform_of() is None:
        assert diagnostics._check_app_entry() is None
        return
    missing = diagnostics._check_app_entry()
    assert missing is not None and missing.status.value == "warn"
    assert missing.fix is not None and missing.fix.endswith("app-entry install")
    app_entry.write_entry()
    there = diagnostics._check_app_entry()
    assert there is not None and there.status.value == "ok"
    assert "rlx is in the installed apps" in there.detail
    app_entry.remove_entry()
    removed = diagnostics._check_app_entry()
    assert removed is not None and removed.status.value == "ok"
    assert "removed by you" in removed.detail


def test_status_json_and_its_exit() -> None:
    result = cli("--json", "app-entry", "status")
    if app_entry.platform_of() is None:
        assert json.loads(result.output)["state"] == "not here"
        return
    assert result.exit_code == 3
    assert json.loads(result.output)["state"] == "absent"
    assert cli("app-entry", "install").exit_code == 0
    done = cli("--json", "app-entry", "status")
    assert done.exit_code == 0 and json.loads(done.output)["state"] == "in place"


def test_the_icons_are_the_glyphs_own_render() -> None:
    """The shipped icons are scripts/render_app_icons.py's render of core.glyph: rerender them
    with that script when the glyph changes."""
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "render_app_icons.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_tool_seam_is_registered() -> None:
    assert "aisquare/services/app_entry.py::_run_tool" in spawn.SEAMS


# --- the review of #875 (seq 8778) ----------------------------------------------------------------


@pytest.mark.parametrize("where", ["linux", "darwin"])
def test_the_same_install_read_from_a_shell_with_another_path_is_in_place(
    where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MAJOR 2: the entry carries the writing shell's PATH; another shell's is no other install."""
    monkeypatch.setenv("PATH", "/home/u/.local/bin:/usr/bin:/bin")
    app_entry.write_entry(where, LINUX)
    monkeypatch.setenv("PATH", "/opt/homebrew/bin:/home/u/.local/bin:/usr/bin:/bin")
    assert app_entry.entry_status(where, LINUX).state == "in place"


@pytest.mark.parametrize("where", ["linux", "darwin"])
def test_another_release_another_program_or_another_icon_reads_stale(
    where: app_entry.Platform, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_entry.write_entry(where, LINUX)
    with monkeypatch.context() as scoped:  # scoped: the suite's own guards stay in place
        scoped.setattr(app_entry, "__version__", "0.10.9")
        assert (
            app_entry.entry_status(where, LINUX).detail == f"in place, but rlx {VERSION} wrote it"
        )
    with monkeypatch.context() as scoped:
        scoped.setattr(service_login, "entry_point", lambda: tmp_path / "other" / "rlx")
        found = app_entry.entry_status(where, LINUX)
        assert found.detail == "in place, but it opens another install of rlx"
    assert app_entry.entry_status(where, LINUX).state == "in place"
    icon = next(p for p in app_entry.wanted_files(where, LINUX) if p.suffix in (".png", ".icns"))
    data = icon.read_bytes()
    icon.write_bytes(data[:-12] + bytes(12) if icon.suffix == ".icns" else data + b"\0")
    found = app_entry.entry_status(where, LINUX)
    assert found.detail == "in place, but its icon is not this release's"


def test_a_development_install_has_no_entry_and_no_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    """MINOR 3: a checkout, a venv or uvx's cache reads "not here", in the entry's own words."""
    from aisquare.services import diagnostics, install_route

    def refused() -> Path:
        raise service_login.LoginError("this rlx is a checkout, which a login item should not run")

    class Route:
        kind = install_route.EDITABLE

        @staticmethod
        def describe() -> str:
            return "an editable install of a checkout"

    monkeypatch.setattr(service_login, "entry_point", refused)
    monkeypatch.setattr(install_route, "detect", lambda: Route())
    found = app_entry.entry_status("linux", LINUX)
    assert found.state == "not here"
    assert (
        found.detail
        == "this rlx is an editable install of a checkout: an app entry opens an installed rlx"
    )
    assert "login item" not in found.detail
    assert app_entry.write_if_wanted("linux", LINUX) is None
    if app_entry.platform_of() is not None:
        assert diagnostics._check_app_entry() is None


def _stand_ins(folder: Path, rlx_exit: int) -> tuple[Path, Path]:
    folder.mkdir()
    said = folder / "said.txt"
    rlx = folder / "rlx"
    rlx.write_text(f"#!/bin/sh\nexit {rlx_exit}\n")
    notify = folder / "notify-send"
    notify.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{said}"\n')
    rlx.chmod(0o755)
    notify.chmod(0o755)
    return rlx, said


@pytest.mark.skipif(sys.platform == "win32", reason="the entry's line is /bin/sh's")
def test_the_linux_entry_says_why_when_the_rlx_it_runs_cannot_open(tmp_path: Path) -> None:
    """MAJOR 1 (a): after a move back to 0.10.2.1, which has no `app-entry`, a click tells the
    person, in words with no command, instead of doing nothing."""
    rlx, said = _stand_ins(tmp_path / "old", rlx_exit=2)
    line = app_entry.linux_line([str(rlx), "app-entry", "open"])
    env = {"PATH": f"{rlx.parent}:/usr/bin:/bin"}
    subprocess.run(["/bin/sh", "-c", line], env=env, check=False, timeout=30)
    words = said.read_text().splitlines()
    assert words[-2:] == [app_entry.NOT_OPENED, app_entry.NOT_OPENED_WHY]
    assert "`" not in app_entry.NOT_OPENED_WHY and "app-entry" not in app_entry.NOT_OPENED_WHY

    rlx_ok, said_ok = _stand_ins(tmp_path / "new", rlx_exit=0)
    subprocess.run(
        ["/bin/sh", "-c", app_entry.linux_line([str(rlx_ok), "app-entry", "open"])],
        env={"PATH": f"{rlx_ok.parent}:/usr/bin:/bin"},
        check=False,
        timeout=30,
    )
    assert not said_ok.exists()


def test_the_bundle_says_why_through_an_alert_with_its_words_as_arguments() -> None:
    line = app_entry.mac_line(["/x/rlx", "app-entry", "open"])
    assert line.startswith(f"/x/rlx app-entry open || {app_entry.OSASCRIPT} -e ")
    assert line.endswith(f"'{app_entry.NOT_OPENED}' '{app_entry.NOT_OPENED_WHY}'")
    assert "display alert (item 1 of argv) message (item 2 of argv)" in line


@pytest.mark.parametrize("where", ["darwin", "linux"])
def test_a_failed_open_says_its_own_reason_where_the_person_clicked(
    where: str, no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert app_entry.say_on_the_desktop("no terminal app found to open rlx in", where)
    argv = no_real_app_entry.calls[-1]
    assert argv[0] == (app_entry.OSASCRIPT if where == "darwin" else "notify-send")
    assert argv[-2:] == [app_entry.NOT_OPENED, "no terminal app found to open rlx in"]
    assert app_entry.say_on_the_desktop("what it says", where, title="another title")
    assert no_real_app_entry.calls[-1][-2:] == ["another title", "what it says"]


def test_the_open_verb_says_its_reason_and_ends_well(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch
) -> None:
    def none(*_a: Any, **_k: Any) -> None:
        raise tray.TrayError("no terminal app found to open rlx in")

    monkeypatch.setattr(tray, "open_rlx_in_terminal", none)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    result = cli("app-entry", "open")
    assert result.exit_code == 0  # said where the person clicked: no second, generic word
    if app_entry.platform_of() is not None:
        assert no_real_app_entry.calls[-1][-1] == "no terminal app found to open rlx in"


def test_a_move_back_before_the_entry_takes_every_homes_away(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """MAJOR 1 (b): run by 0.10.3, a move back to a release with no app entry takes it away, as
    it does the login item, and says so."""
    from aisquare.services import lifecycle

    assert lifecycle.lacks_the_app_entry("0.10.2.1")
    assert not lifecycle.lacks_the_app_entry("0.10.3")
    assert not lifecycle.lacks_the_app_entry("0.10.4")
    where = app_entry.platform_of() or "linux"
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
    app_entry.write_entry()
    assert len({p.name.split(".")[0] for p in app_entry.ours_everywhere()}) >= 2
    said = lifecycle._no_app_entry_for(app_entry, "0.10.2.1")
    assert said == "rlx's app entry was taken away from your apps: 0.10.2.1 cannot open from it"
    assert app_entry.ours_everywhere() == []
    assert not app_entry.removed_by_person()  # a later install adds it again
    assert lifecycle._no_app_entry_for(app_entry, "0.10.2.1") is None


@pytest.mark.parametrize("where", ["linux", "darwin"])
def test_uninstall_from_the_default_home_takes_every_homes_entry(
    where: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """MINOR 4: the run that takes every home's login item takes every home's entry; a named
    home's own run, its own alone."""
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    mine = set(app_entry.ours_in_place())
    monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
    app_entry.write_entry()
    theirs = set(app_entry.ours_in_place())
    assert set(lifecycle._app_entry_files(every_home=True)) == mine | theirs
    assert set(lifecycle._app_entry_files(every_home=False)) == theirs
    gone = app_entry.remove_files(lifecycle._app_entry_files(every_home=True))
    assert set(gone.files) == mine | theirs
    assert app_entry.ours_everywhere() == []


def test_a_newline_in_a_named_homes_folder_adds_no_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """NIT 6: the Desktop Entry spec's string escapes, in Name and TryExec as in Exec."""
    monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "x\nTerminal=true")
    app_entry.write_entry("linux", LINUX)
    lines = app_entry.desktop_file().read_text(encoding="utf-8").splitlines()
    assert "Terminal=true" not in lines
    assert any(line.startswith("Name=rlx (x\\nTerminal=true)") for line in lines)


# --- the tester's and the second reviewer's parts (#8783, #8785, #8790) ---------------------------


def test_a_folder_rlx_may_not_write_is_said_and_never_fails_init(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """M1 of #8783: an OSError writing the entry never fails rlx init, the installer or
    onboarding: it is said in words."""
    shut = tmp_path / "read-only"
    shut.mkdir()
    shut.chmod(0o500)
    monkeypatch.setattr(app_entry, "data_home", lambda environ=None: shut / "share")
    monkeypatch.setattr(app_entry, "applications_dir", lambda: shut / "Applications")
    try:
        said = app_entry.write_if_wanted()
        if app_entry.platform_of() is not None:
            assert said is not None and said.startswith("rlx's app entry was not written: ")
            assert "could not be written" in said
        result = cli("init", "--yes", "--no-onboard", "--no-service")
        assert result.exit_code == 0, result.output
    finally:
        shut.chmod(0o700)


@pytest.mark.parametrize("where", ["linux", "darwin"])
def test_a_removal_through_the_os_is_the_persons_and_stays(
    where: app_entry.Platform, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M4 of #8783 (ruled): the Trash, the desktop's menu editor or rm count as the person's
    removal: never written back, and the Doctor's row is ok, "removed by you"."""
    from aisquare.services import diagnostics

    app_entry.write_entry(where, LINUX)
    for path in app_entry.ours_in_place(where, LINUX):
        path.unlink()
    assert app_entry.removed_by_person(where, LINUX)
    assert app_entry.write_if_wanted(where, LINUX) is None
    found = app_entry.entry_status(where, LINUX)
    assert (found.state, found.detail) == (
        "removed",
        "removed by you; adding it again puts it back",
    )
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    row = diagnostics._check_app_entry()
    assert row is not None and row.status.value == "ok" and "removed by you" in row.detail
    app_entry.write_entry(where, LINUX)  # added again, by the person
    assert app_entry.entry_status(where, LINUX).state == "in place"


def test_uninstall_and_a_move_back_forget_the_record_so_an_install_writes_it_again() -> None:
    from aisquare.services import lifecycle

    app_entry.write_entry("linux", LINUX)
    gone = app_entry.remove_files(app_entry.ours_everywhere("linux", LINUX), "linux", LINUX)
    app_entry.forget(gone.files, "linux", LINUX)
    assert not app_entry.removed_by_person("linux", LINUX)
    assert app_entry.write_if_wanted("linux", LINUX) is not None
    assert lifecycle.lacks_the_app_entry("0.10.2.1")


def test_an_entry_in_place_is_not_written_again(no_real_app_entry: AppEntryOs) -> None:
    """A MINOR of #8783: init and every update rewrite nothing, and ask no menu or Launch
    Services to refresh, when nothing changed."""
    assert app_entry.write_if_wanted("linux", LINUX) is not None
    entry = app_entry.desktop_file()
    before = entry.stat().st_mtime_ns
    calls = len(no_real_app_entry.calls)
    assert app_entry.write_if_wanted("linux", LINUX) is None
    assert entry.stat().st_mtime_ns == before
    assert len(no_real_app_entry.calls) == calls


def test_a_link_is_never_ours(tmp_path: Path) -> None:
    """NIT 1 of #8785: a symlink, even to one of rlx's own files, is not rlx's to remove."""
    app_entry.write_entry("linux", LINUX)
    real = app_entry.desktop_file()
    link = tmp_path / "rlx.desktop"
    link.symlink_to(real)
    assert app_entry.is_ours(real) and not app_entry.is_ours(link)


@pytest.mark.parametrize("name", ["rlx.png", "rlx.svg"])
def test_a_persons_own_rlx_icon_is_neither_replaced_nor_removed(name: str) -> None:
    """MINOR 3 of #8785: an icon file of the person's at rlx's own name carries no marker: the
    write refuses it, and a removal leaves it."""
    folder = "scalable" if name.endswith(".svg") else "48x48"
    theirs = app_entry.data_home() / "icons" / "hicolor" / folder / "apps" / name
    theirs.parent.mkdir(parents=True)
    theirs.write_bytes(b"<svg>the person's own</svg>" if name.endswith(".svg") else b"\x89PNG mine")
    with pytest.raises(app_entry.AppEntryError, match="not rlx's"):
        app_entry.write_entry("linux", LINUX)
    assert not app_entry.is_ours(theirs)
    app_entry.remove_files(app_entry.ours_everywhere("linux", LINUX), "linux", LINUX)
    app_entry.remove_entry("linux", LINUX)
    assert theirs.exists()


def test_the_bundles_program_hands_on_every_argument_and_path_as_written(tmp_path: Path) -> None:
    """MINOR 1 of #8785: the program's quoting, run by /bin/sh: a path to rlx with a space, an
    apostrophe and a $, and a PATH with a space."""
    odd = tmp_path / "it's a $HOME dir"
    odd.mkdir()
    said = tmp_path / "said.txt"
    rlx = odd / "rlx"
    rlx.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" "$PATH" > "{said}"\n')
    rlx.chmod(0o755)
    path = f"/Applications/My Tools/bin:{odd}:/usr/bin:/bin"
    program = tmp_path / "program"
    program.write_text(app_entry.program_text([str(rlx), *app_entry.OPEN_ARGS], {"PATH": path}))
    program.chmod(0o755)
    subprocess.run(["/bin/sh", str(program)], env={}, check=True, timeout=30)
    assert said.read_text().splitlines() == ["app-entry", "open", path]


def test_the_xdg_rule_and_the_persons_own_applications_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """MINOR of #8783, MINOR 2 of #8785: the rules as shipped (they write nothing here)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    assert REAL_DATA_HOME({}) == tmp_path / ".local" / "share"
    assert REAL_DATA_HOME({"XDG_DATA_HOME": "/srv/data"}) == Path("/srv/data")
    assert REAL_DATA_HOME({"XDG_DATA_HOME": "relative/data"}) == tmp_path / ".local" / "share"
    assert REAL_DATA_HOME({"XDG_DATA_HOME": ""}) == tmp_path / ".local" / "share"
    assert REAL_APPLICATIONS_DIR() == tmp_path / "Applications"
    assert REAL_APPLICATIONS_DIR() != Path("/Applications")


def test_the_bundle_has_its_own_identity_beside_the_rlx_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MAJOR of #8790: rlxapp is /Applications/rlx.app, studio.aisquare.rlx: the entry's bundle
    is "rlx Terminal", studio.aisquare.rlx.terminal; an earlier rlx.app of the entry's own (its
    marker) goes on the next write, and one that is not the entry's stays."""
    folder = app_entry.applications_dir()
    earlier = folder / "rlx.app" / "Contents"
    earlier.mkdir(parents=True)
    (earlier / "Info.plist").write_bytes(
        plistlib.dumps(
            {"CFBundleIdentifier": "studio.aisquare.rlx", app_entry.BUNDLE_MARKER: "rlx"}
        )
    )
    app_entry.write_entry("darwin", {})
    assert not (folder / "rlx.app").exists()
    assert (folder / "rlx Terminal.app" / "Contents" / "Info.plist").exists()
    theirs = folder / "rlx.app" / "Contents"
    theirs.mkdir(parents=True)
    (theirs / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "studio.aisquare.rlx"})
    )
    app_entry.write_entry("darwin", {})
    assert (theirs / "Info.plist").exists()


def test_a_named_homes_bundle_and_ids_carry_its_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """NIT of #8790: a named home's own names, its tag the login item's."""
    monkeypatch.setattr(service_login, "_named_home", lambda: tmp_path / "it's mine")
    tag = service_login.home_tag()
    assert tag is not None
    assert app_entry.entry_id() == f"rlx-{tag}"
    app_entry.write_entry("darwin", {})
    bundle = app_entry.bundle()
    assert bundle.name == "rlx Terminal (it's mine).app"
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleIdentifier"] == f"studio.aisquare.rlx.terminal.{tag}"
    app_entry.write_entry("linux", LINUX)
    assert app_entry.desktop_file().name == f"rlx-{tag}.desktop"


def test_the_install_message_names_the_bundle_not_its_info_plist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "darwin")
    result = cli("app-entry", "install")
    assert result.exit_code == 0, result.output
    assert "rlx Terminal.app" in result.output and "Info.plist" not in result.output


def test_uninstall_lists_the_entry_takes_it_and_does_not_keep_it_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A MINOR of #8790: the plan names the files, the run removes them, and a later install
    writes the entry again (not the person's removal)."""
    from aisquare.services import install_route, lifecycle

    where = app_entry.platform_of() or "linux"
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    plan = lifecycle.uninstall_plan()
    assert set(plan.app_entry) == set(app_entry.ours_in_place())
    assert plan.app_entry
    monkeypatch.setattr(lifecycle, "_stop_the_service_for_good", lambda every: None)
    monkeypatch.setattr(install_route, "exec_replace", lambda *a, **k: None)
    lifecycle.uninstall(plan)
    assert app_entry.ours_in_place() == []
    assert not app_entry.removed_by_person()
    assert app_entry.write_if_wanted() is not None


def test_the_doctors_app_entry_row_follows_the_service_row() -> None:
    """A MINOR of #8790: the row is in the Doctor's run, right after the service's."""
    from aisquare.services import diagnostics

    names = [check.name for check in diagnostics.doctor()]
    if app_entry.platform_of() is None:
        assert "app entry" not in names
        return
    assert names.index("app entry") == names.index("service") + 1


# --- the delta review of 159d29fb (#8830) ---------------------------------------------------------


class _RefuseNewAisquareImports:
    """What a process holds after ``uv tool install --force`` swapped its package for an older
    release's: any aisquare module it had not imported yet cannot be imported (the older release
    has no such file, or another one)."""

    def find_spec(self, name: str, path: object = None, target: object = None) -> None:
        if name == "aisquare" or name.startswith("aisquare."):
            raise ImportError(f"{name}: the package was swapped by the installer")
        return None


def test_a_move_back_takes_the_entry_with_the_module_imported_before_the_installer(
    runner: CliRunner, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C1 of #8830: on a move back below 0.10.3 the upgrade imported services.app_entry after
    the installer had swapped the package, so it crashed after the install: no service started
    again, no report. Now it is imported before the installer, beside service_login."""
    import aisquare.services as services_package
    from aisquare.services import install_route, lifecycle

    where = app_entry.platform_of() or "linux"
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    assert app_entry.ours_in_place()
    request.getfixturevalue("tool")  # tests/test_lifecycle_upgrade.py's uv tool install
    upgrades = request.getfixturevalue("machine")
    monkeypatch.setattr(lifecycle, "__version__", "0.10.3")
    upgrades.new_version = "0.10.2.1"
    installer = install_route.run_installer

    def swapped(argv: Any, *, env: Any, to_stderr: bool) -> int:
        code = installer(argv, env=env, to_stderr=to_stderr)
        monkeypatch.delitem(sys.modules, "aisquare.services.app_entry")
        monkeypatch.delattr(services_package, "app_entry")
        monkeypatch.setattr(sys, "meta_path", [_RefuseNewAisquareImports(), *sys.meta_path])
        return code

    monkeypatch.setattr(install_route, "run_installer", swapped)
    result = runner.invoke(app, ["--json", "upgrade", "--version", "0.10.2.1", "--yes"])
    kept = [finder for finder in sys.meta_path if not isinstance(finder, _RefuseNewAisquareImports)]
    monkeypatch.setattr(sys, "meta_path", kept)
    assert result.exit_code == 0, result.output
    report = json.loads([line for line in result.stdout.splitlines() if line.strip()][-1])
    assert (
        "rlx's app entry was taken away from your apps: 0.10.2.1 cannot open from it"
        in report["notes"]
    )
    assert app_entry.ours_in_place() == []


def test_the_record_is_kept_by_the_path_written_so_a_rename_is_no_removal() -> None:
    """NIT 3 of #8830: a later release that names its files anew reads no removal from a
    record of the old name."""
    app_entry.write_entry("linux", LINUX)
    ledger = app_entry.ledger_file("linux", LINUX)
    record = json.loads(ledger.read_text())
    assert record == {str(app_entry.desktop_file()): "written"}
    ledger.write_text(
        json.dumps({str(app_entry.desktop_file().with_name("old-rlx.desktop")): "written"})
    )
    app_entry.desktop_file().unlink()
    assert not app_entry.removed_by_person("linux", LINUX)
    assert app_entry.write_if_wanted("linux", LINUX) is not None


def test_the_ledger_lies_beside_the_entries_as_a_dotfile() -> None:
    app_entry.write_entry("linux", LINUX)
    assert app_entry.ledger_file("linux", LINUX).parent == app_entry.desktop_file().parent
    app_entry.write_entry("darwin", {})
    assert app_entry.ledger_file("darwin", {}).parent == app_entry.applications_dir()
    assert app_entry.ledger_file("darwin", {}).name.startswith(".")


@pytest.mark.parametrize("key", ["NoDisplay", "Hidden"])
def test_a_hide_in_the_menu_editor_is_kept_when_the_entry_is_rewritten(
    key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MINOR 3 of #8830 (the manager's ruling): a hide the menu editor wrote into rlx's own
    file is the person's choice: a refresh for a new release keeps it."""
    app_entry.write_entry("linux", LINUX)
    entry = app_entry.desktop_file()
    entry.write_text(entry.read_text(encoding="utf-8") + f"{key}=true\n", encoding="utf-8")
    assert app_entry.entry_status("linux", LINUX).detail == "in place, hidden from your menu by you"
    monkeypatch.setattr(app_entry, "__version__", "0.10.9")
    assert app_entry.entry_status("linux", LINUX).state == "stale"
    assert app_entry.write_if_wanted("linux", LINUX) is not None
    assert _desktop(entry.read_text(encoding="utf-8"))[key] == "true"


def test_the_installer_says_the_entry_is_in_place_even_when_init_wrote_it_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MINOR 1 of #8830: the installer's one line about the entry."""
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_if_wanted("linux", LINUX)  # what the quiet init did first
    result = cli("app-entry", "install", "--if-wanted")
    assert result.exit_code == 0, result.output
    assert result.output.startswith("rlx is in your installed apps: "), result.output


# --- tester-entry's delta of 159d29fb (#8834) -----------------------------------------------------


def test_a_move_back_with_a_problem_after_the_installer_still_says_the_entry_went(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A67 of #8834: the return after the installer when the new install did not answer as
    asked carries the entry's words, as the move that went well does (A68, the test above)."""
    from aisquare.services import install_route, lifecycle

    where = app_entry.platform_of() or "linux"
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    request.getfixturevalue("tool")
    upgrades = request.getfixturevalue("machine")
    monkeypatch.setattr(lifecycle, "__version__", "0.10.3")
    upgrades.new_version = "0.10.2.1"
    monkeypatch.setattr(
        lifecycle, "_verify", lambda plan, ran: ("0.10.2.1", "the new install did not answer")
    )
    monkeypatch.setattr(install_route, "run_installer", lambda argv, *, env, to_stderr: 0)
    report = lifecycle.upgrade(lifecycle.upgrade_plan("0.10.2.1"))
    assert report.problem == "the new install did not answer"
    words = "rlx's app entry was taken away from your apps: 0.10.2.1 cannot open from it"
    assert words in report.notes
    assert app_entry.ours_in_place() == []


@pytest.mark.parametrize(
    "run_from", ["a move back from the named home", "uninstall from the default"]
)
def test_two_real_homes_rlx_taking_both_entries_reads_as_no_ones_removal(
    run_from: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """MINOR 2 of #8830 and #8834, with two real homes, each its own state.json: the default
    home under a HOME of its own, and a home RLX_HOME names. A move back run from the named home,
    or an uninstall from the default home, takes both entries; neither home then reads it as
    "removed by you": the default home's comes back, and the named home's reads as a named
    home's (written only when asked)."""
    from aisquare.core import paths as core_paths
    from aisquare.services import lifecycle

    monkeypatch.setattr(service_login, "_named_home", REAL_NAMED_HOME)
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    user = tmp_path / "user"
    user.mkdir()
    named = tmp_path / "sandbox-home"
    monkeypatch.setenv("HOME", str(user))
    # The scratch HOME as this account's own folder: a home under any other HOME is named
    # (SV2, the manager's ruling on #876), and this one is the default home.
    monkeypatch.setattr(service_login, "_account_home", lambda: user)
    for name in (core_paths.RLX_HOME_ENV, core_paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)

    def in_the_named_home(yes: bool) -> None:
        if yes:
            monkeypatch.setenv(core_paths.RLX_HOME_ENV, str(named))
        else:
            monkeypatch.delenv(core_paths.RLX_HOME_ENV, raising=False)
        assert service_login.named_home() == (named if yes else None)

    in_the_named_home(False)
    assert app_entry.write_if_wanted() is not None  # the default home's, as an install writes
    default_entry = app_entry.desktop_file()
    in_the_named_home(True)
    app_entry.write_entry()  # asked, for the named home
    assert app_entry.desktop_file() != default_entry
    if run_from == "a move back from the named home":
        assert lifecycle._no_app_entry_for(app_entry, "0.10.2.1") is not None
    else:
        in_the_named_home(False)
        files = lifecycle._app_entry_files(every_home=True)  # uninstall's two lines, as run
        app_entry.remove_files(files)
        app_entry.forget(files)
    assert app_entry.ours_everywhere() == []
    in_the_named_home(True)
    assert not app_entry.removed_by_person()
    assert app_entry.entry_status().state == "named"
    in_the_named_home(False)
    assert not app_entry.removed_by_person()
    assert app_entry.write_if_wanted() is not None
    assert default_entry.exists()
    for home in (user / ".rlx", named):
        state = home / "state.json"
        assert not state.exists() or "app_entry" not in json.loads(state.read_text())


def test_the_uninstall_plan_takes_every_homes_entry_only_when_it_is_machine_wide(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A26 of #8834: the plan's every-home scope follows its login items' (``only is None``)."""
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()
    mine = set(app_entry.ours_in_place())
    with monkeypatch.context() as other:
        other.setattr(service_login, "_named_home", lambda: tmp_path / "other-home")
        app_entry.write_entry()
        theirs = set(app_entry.ours_in_place())
    assert set(lifecycle.uninstall_plan().app_entry) == mine | theirs  # machine-wide
    monkeypatch.setattr(lifecycle, "_named_home_run", lambda: True)
    assert set(lifecycle.uninstall_plan().app_entry) == mine  # a named home's run: its own


def test_tryexec_carries_the_desktop_entry_escapes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A09 of #8834: TryExec, as Name, gets the string escapes."""
    odd = tmp_path / "back\\slash" / "rlx"
    monkeypatch.setattr(service_login, "entry_point", lambda: odd)
    app_entry.write_entry("linux", LINUX)
    text = app_entry.desktop_file().read_text(encoding="utf-8")
    raw = [line for line in text.splitlines() if line.startswith("TryExec=")]
    assert raw == [f"TryExec={str(odd).replace(chr(92), chr(92) * 2)}"]


def test_every_homes_entries_include_an_earlier_rlx_app_of_the_entrys_own() -> None:
    """A73 of #8834: uninstall and a move back take an earlier ``~/Applications/rlx.app`` that
    carries the entry's marker (a release candidate's name), never one that does not."""
    earlier = app_entry.applications_dir() / "rlx.app" / "Contents"
    earlier.mkdir(parents=True)
    (earlier / "Info.plist").write_bytes(plistlib.dumps({app_entry.BUNDLE_MARKER: "rlx"}))
    assert earlier / "Info.plist" in app_entry.ours_everywhere("darwin", {})
    (earlier / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": "studio.aisquare.rlx"})
    )
    assert app_entry.ours_everywhere("darwin", {}) == []


# --- reviewer-entry's delta of 1f69521f (#8844), with the manager's ruling ------------------------


def _uninstall_runs_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """``lifecycle.uninstall`` with nothing of the machine's: no service stop, no package
    removal, and no home deleted by a purge."""
    from aisquare.services import install_route, lifecycle

    monkeypatch.setattr(lifecycle, "_stop_the_service_for_good", lambda every: None)
    monkeypatch.setattr(install_route, "exec_replace", lambda *a, **k: None)
    monkeypatch.setattr(lifecycle, "_purge", lambda home: (True, None))


@pytest.mark.parametrize("purge", [False, True])
def test_a_plain_uninstall_keeps_the_record_and_purge_deletes_it(
    purge: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The MINOR of #8844, as the manager ruled: a plain ``rlx uninstall`` keeps rlx's record of
    its app entries, as it keeps config.toml, so an entry the person removed stays removed after
    a reinstall; ``--purge`` deletes it. Either way the plan names it."""
    from aisquare.cli import install as install_cli
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()
    app_entry.remove_entry()  # the person's choice: nothing in place, the record kept
    ledger = app_entry.ledger_file("linux")
    assert ledger.is_file()
    plan = lifecycle.uninstall_plan(purge=purge)
    assert plan.app_entry == ()
    assert plan.app_entry_record == ledger
    assert plan.takes_the_app_entry_record is purge
    assert install_cli._uninstall_plan_json(plan)["app_entry_record"] == {
        "path": str(ledger),
        "scope": "every home",
        "action": "delete" if purge else "keep",
    }
    install_cli._emit_uninstall_plan(plan)
    said = capsys.readouterr().out
    line = (
        f"{paths.shown(ledger)} — rlx's record of its app entries (one you removed stays removed)"
    )
    assert line in said, said
    assert (f"DELETE {line}" in said) is purge, said
    _uninstall_runs_here(monkeypatch)
    report = lifecycle.uninstall(plan)
    assert report.app_entry_record_taken is purge
    assert report.app_entry_record_error is None
    assert ledger.exists() is not purge
    assert app_entry.removed_by_person() is not purge
    install_cli._emit_uninstall_report(report)  # listed among what it removed, when it did
    done = capsys.readouterr().out
    assert (f"✓ deleted {paths.shown(ledger)}" in done) is purge, done


@pytest.mark.parametrize("purge", [False, True])
def test_an_uninstall_that_forgets_every_record_names_no_ledger(
    purge: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The MINOR of #8864: with only records the run's own forget takes (the entry in place,
    written by rlx), the ledger goes with the entries, so the plan names it neither kept nor
    deleted, and the run leaves none."""
    from aisquare.cli import install as install_cli
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()  # in place, recorded as written: the common case
    ledger = app_entry.ledger_file("linux")
    assert ledger.is_file()
    plan = lifecycle.uninstall_plan(purge=purge)
    assert plan.app_entry
    assert plan.app_entry_record is None
    assert not plan.takes_the_app_entry_record
    assert install_cli._uninstall_plan_json(plan)["app_entry_record"] is None
    install_cli._emit_uninstall_plan(plan)
    said = capsys.readouterr().out
    assert "rlx's record of its app entries" not in said, said
    _uninstall_runs_here(monkeypatch)
    report = lifecycle.uninstall(plan)
    assert not report.app_entry_record_taken
    assert not ledger.exists()
    assert not app_entry.removed_by_person()
    assert app_entry.write_if_wanted() is not None  # a reinstall writes it again


def test_a_record_another_home_keeps_outlives_a_named_homes_plan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The record's scope against the plan's files: machine-wide, a record no file of the plan
    is (a removal, an unreadable ledger) outlives it; for a named home, only its own counts."""
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()  # the default home's, written
    mine = app_entry.ours_in_place()
    ledger = app_entry.ledger_file("linux")
    assert app_entry.record_held(every_home=True, taking=mine) is None
    assert app_entry.record_held(every_home=True, taking=()) == ledger
    with monkeypatch.context() as named:
        named.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
        assert app_entry.record_held(every_home=False, taking=()) is None  # none of its own
        app_entry.write_entry()
        theirs = app_entry.ours_in_place()
        assert app_entry.record_held(every_home=False, taking=theirs) is None
        assert app_entry.record_held(every_home=False, taking=()) == ledger
    assert app_entry.record_held(every_home=True, taking=[*mine, *theirs]) is None
    ledger.write_text("{not json", encoding="utf-8")
    assert app_entry.record_held(every_home=True, taking=mine) == ledger  # nothing rewrites it


@pytest.mark.parametrize(
    ("variable", "named_by"),
    [
        ("RLX_HOME", "RLX_HOME"),
        (None, "HOME, a folder other than this account's own"),
    ],
)
def test_a_named_homes_row_says_what_names_it_in_sv2s_words(
    variable: str | None, named_by: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The NIT of #8864: the row of a home with no entry yet says what names it as SV2's
    installer line does, a HOME other than the account's own folder included."""
    from aisquare.core import paths as core_paths

    monkeypatch.setattr(service_login, "_named_home", REAL_NAMED_HOME)
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setattr(service_login, "_account_home", lambda: tmp_path / "account")
    for name in (core_paths.RLX_HOME_ENV, core_paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    if variable is not None:
        monkeypatch.setenv(variable, str(tmp_path / "named-home"))
    assert service_login.named_home() is not None
    found = app_entry.entry_status()
    assert found.state == "named"
    assert found.detail == (
        f"this home is named by {named_by}, and a named home gets one only when asked"
    )


def test_a_named_homes_purge_forgets_its_own_record_and_keeps_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ledger is every home's: a named home's ``--purge`` forgets that home's record in it,
    and the default home's stays."""
    from aisquare.cli import install as install_cli
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()  # the default home's
    default_key = str(app_entry.desktop_file())
    ledger = app_entry.ledger_file("linux")
    with monkeypatch.context() as named:
        named.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
        named.setattr(lifecycle, "_named_home_run", lambda: True)
        app_entry.write_entry()
        app_entry.remove_entry()  # this home's, removed by the person
        assert app_entry.removed_by_person()
        plan = lifecycle.uninstall_plan(purge=True)
        assert not plan.machine_wide
        assert plan.app_entry_record == ledger
        assert plan.takes_the_app_entry_record
        assert install_cli._uninstall_plan_json(plan)["app_entry_record"] == {
            "path": str(ledger),
            "scope": "this home",
            "action": "delete",
        }  # D17 of #8873
        install_cli._emit_uninstall_plan(plan)
        said = capsys.readouterr().out
        line = f"DELETE this home's record in {paths.shown(ledger)} — rlx's record of its app"
        assert line in said, said
        _uninstall_runs_here(named)
        report = lifecycle.uninstall(plan)
        assert report.app_entry_record_taken
        install_cli._emit_uninstall_report(report)
        assert f"✓ deleted this home's record in {paths.shown(ledger)}" in capsys.readouterr().out
        assert not app_entry.removed_by_person()
        assert app_entry.record_held(every_home=False) is None
    assert json.loads(ledger.read_text(encoding="utf-8")) == {default_key: "written"}


def test_a_named_homes_purge_rewrites_no_ledger_it_cannot_read(tmp_path: Path) -> None:
    """Only a record this home has is forgotten: a ledger that cannot be read (read as empty)
    is left as it is, never deleted for being empty."""
    ledger = app_entry.ledger_file("linux", LINUX)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("{not json", encoding="utf-8")
    assert app_entry.drop_record(every_home=False, platform="linux", environ=LINUX) is None
    assert ledger.read_text(encoding="utf-8") == "{not json"


def test_the_doctors_in_place_row_says_a_hide_is_the_persons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The NIT of #8844: the Doctor's row says what ``rlx app-entry status`` does."""
    from aisquare.services import diagnostics

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()
    shown = diagnostics._check_app_entry()
    assert shown is not None and not shown.detail.endswith(app_entry.HIDDEN_BY_PERSON)
    entry = app_entry.desktop_file()
    entry.write_text(entry.read_text(encoding="utf-8") + "Hidden=true\n", encoding="utf-8")
    hidden = diagnostics._check_app_entry()
    assert hidden is not None and hidden.status.value == "ok"
    assert hidden.fix is None  # the person's choice: nothing to do
    assert hidden.detail.startswith("rlx is in the installed apps: ")
    assert hidden.detail.endswith("; hidden from your menu by you")


def test_the_last_record_forgotten_deletes_the_ledger() -> None:
    """L09 of #8846: an empty ledger is deleted, never kept as ``{}``."""
    app_entry.write_entry("linux", LINUX)
    ledger = app_entry.ledger_file("linux", LINUX)
    assert ledger.is_file()
    gone = app_entry.remove_files(app_entry.ours_in_place("linux", LINUX), "linux", LINUX)
    app_entry.forget(gone.files, "linux", LINUX)
    assert not ledger.exists()


@pytest.mark.parametrize("held", ["{not json", "[1, 2]", '{"x": 3}'])
def test_a_ledger_that_cannot_be_read_stops_nothing(held: str) -> None:
    """L10 of #8846: a ledger that cannot be read is read as no record: the status and the
    refresh go on, and the write puts a valid one in its place."""
    ledger = app_entry.ledger_file("linux", LINUX)
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(held, encoding="utf-8")
    assert not app_entry.removed_by_person("linux", LINUX)
    assert app_entry.entry_status("linux", LINUX).state == "absent"
    assert app_entry.write_if_wanted("linux", LINUX) is not None
    assert app_entry.entry_status("linux", LINUX).state == "in place"
    assert json.loads(ledger.read_text(encoding="utf-8")) == {
        str(app_entry.desktop_file()): "written"
    }
    assert app_entry.record_held(every_home=False, platform="linux", environ=LINUX) == ledger


# --- tester-entry's delta of ad98c39c (#8873) -----------------------------------------------------


@pytest.mark.parametrize("held", ["a named home's removal", "a ledger it cannot read"])
def test_a_machine_wide_purge_deletes_the_ledger_whatever_it_holds(
    held: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D03 of #8873: a machine-wide --purge deletes the ledger file, even when it holds another
    home's record, or cannot be read; never only this home's record forgotten. And D18: the
    result's --json says it was deleted."""
    from aisquare.cli import install as install_cli
    from aisquare.core.state import RuntimeState
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "linux")
    app_entry.write_entry()  # the default home's, in place
    ledger = app_entry.ledger_file("linux")
    if held == "a named home's removal":
        with monkeypatch.context() as named:
            named.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
            app_entry.write_entry()
            app_entry.remove_entry()  # the named home's person's choice, kept in the ledger
        assert len(json.loads(ledger.read_text(encoding="utf-8"))) == 2
    else:
        ledger.write_text("{not json", encoding="utf-8")
    plan = lifecycle.uninstall_plan(purge=True)
    assert plan.machine_wide
    assert plan.app_entry_record == ledger
    assert plan.takes_the_app_entry_record
    _uninstall_runs_here(monkeypatch)
    report = lifecycle.uninstall(plan)
    assert report.app_entry_record_taken
    assert not ledger.exists()
    monkeypatch.setattr(install_cli, "get_state", lambda: RuntimeState(json_output=True))
    capsys.readouterr()
    install_cli._emit_uninstall_report(report)
    result = json.loads(capsys.readouterr().out)
    assert result["app_entry_record"] == {
        "path": str(ledger),
        "scope": "every home",
        "deleted": True,
        "error": None,
    }  # D18 of #8873


# --- AE1b: RR1's final read (seq 8926): an entry rlx cannot take away -----------------------------

ROOT_WRITES_ANYWHERE = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root may write in any folder"
)


def _shut_folder(where: str) -> Path:
    """A folder of this home's entry that rlx may not write, as RR1's probe made it: the bundle's
    ``Contents/MacOS``, or the folder of one Linux icon (the others are in their own)."""
    if where == "darwin":
        return app_entry.bundle() / "Contents" / "MacOS"
    return next(iter(app_entry.icon_files())).parent


@contextlib.contextmanager
def _shut(folder: Path) -> Iterator[None]:
    folder.chmod(0o555)
    try:
        yield
    finally:
        folder.chmod(0o755)


@ROOT_WRITES_ANYWHERE
@pytest.mark.parametrize("where", ["darwin", "linux"])
def test_an_uninstall_whose_entry_cannot_be_removed_goes_on_says_it_and_a_rerun_takes_it(
    where: app_entry.Platform,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    no_real_app_entry: AppEntryOs,
) -> None:
    """RR1's MINOR 1: removing the entry raised out of the uninstall, after the service was
    stopped and the hooks taken, and every rerun raised the same way. Now it is fail-open, as
    each hook site is: the steps after it run (here --purge's take of rlx's record), the entry is
    said in a note that names its file and what the person can do, and once the folder can be
    written the next run takes it. The bundle keeps its Info.plist, so it is still rlx's."""
    from aisquare.cli import install as install_cli
    from aisquare.cli.ui.views.doctor import names_a_command
    from aisquare.core.state import RuntimeState
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    with monkeypatch.context() as named:  # a record that outlives the entry, for --purge
        named.setattr(service_login, "_named_home", lambda: tmp_path / "sandbox-home")
        app_entry.write_entry()
        app_entry.remove_entry()
    app_entry.write_entry()
    files = app_entry.ours_in_place()
    shut = _shut_folder(where)
    stuck = next(path for path in files if path.parent == shut)
    ledger = app_entry.ledger_file(where)
    plan = lifecycle.uninstall_plan(purge=True)
    assert set(plan.app_entry) == set(files) and plan.takes_the_app_entry_record
    _uninstall_runs_here(monkeypatch)
    monkeypatch.setattr(app_entry, "LSREGISTER", Path("/bin/sh"))  # a tool there, never run
    no_real_app_entry.calls.clear()

    with _shut(shut):
        report = lifecycle.uninstall(plan)

    assert report.app_entry_left == ((stuck, "Permission denied"),)
    if where == "darwin":  # the bundle is still there to open: Launch Services keeps it
        assert not any("-u" in call for call in no_real_app_entry.calls), no_real_app_entry.calls
    assert stuck not in report.app_entry_removed and report.app_entry_removed
    assert report.app_entry_record_taken, "the steps after it ran: rlx's record, for --purge"
    assert report.app_entry_record_error is None and not ledger.exists()
    assert not report.failed, "said, and it fails nothing"
    entry = app_entry.bundle() if where == "darwin" else stuck
    [note] = [n for n in report.notes if n.startswith("rlx's app entry was not removed: ")]
    assert f"{paths.shown(stuck)} could not be deleted (Permission denied)" in note, note
    assert f"delete {paths.shown(entry)} yourself" in note, note
    assert not names_a_command(note), note
    install_cli._emit_uninstall_report(report)
    assert f"· {note}" in capsys.readouterr().out
    monkeypatch.setattr(install_cli, "get_state", lambda: RuntimeState(json_output=True))
    install_cli._emit_uninstall_report(report)
    said = json.loads(capsys.readouterr().out)["app_entry"]
    assert said["not_removed"] == [{"path": str(stuck), "error": "Permission denied"}]
    assert stuck in app_entry.ours_in_place(), "still rlx's, for the next run"

    again = lifecycle.uninstall(lifecycle.uninstall_plan())
    assert again.app_entry_left == () and stuck in again.app_entry_removed
    assert app_entry.ours_in_place() == []
    assert not any(n.startswith("rlx's app entry was not removed") for n in again.notes)


@ROOT_WRITES_ANYWHERE
@pytest.mark.parametrize("package_goes", [False, True])
def test_the_note_says_uninstall_again_only_while_rlx_stays_installed(
    package_goes: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the package goes there is no rlx to run again: the note then says to delete it."""
    import dataclasses

    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "darwin")
    app_entry.write_entry()
    plan = dataclasses.replace(
        lifecycle.uninstall_plan(),
        package_reason=None if package_goes else "this rlx is a checkout",
        only_home=None,
    )
    _uninstall_runs_here(monkeypatch)
    with _shut(_shut_folder("darwin")):
        report = lifecycle.uninstall(plan)
    assert report.package_runs is package_goes
    [note] = [n for n in report.notes if n.startswith("rlx's app entry was not removed: ")]
    assert ("uninstall again" in note) is not package_goes, note
    assert f"delete {paths.shown(app_entry.bundle())} yourself" in note, note


@ROOT_WRITES_ANYWHERE
@pytest.mark.parametrize("where", ["darwin", "linux"])
def test_app_entry_remove_says_what_it_cannot_take_exits_1_and_takes_it_once_it_can(
    where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RR1's MINOR 1, ``rlx app-entry remove``: no traceback, the file and the OS's reason, a
    non-zero exit; run again once the folder can be written, it takes the rest."""
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: where)
    app_entry.write_entry()
    shut = _shut_folder(where)
    stuck = next(path for path in app_entry.ours_in_place() if path.parent == shut)

    with _shut(shut):
        result = cli("app-entry", "remove")

    assert result.exit_code == 1, result.output
    assert not isinstance(result.exception, OSError), result.exception
    assert "Traceback" not in result.output
    assert (
        f"✗ rlx's app entry was not removed: {paths.shown(stuck)} could not be deleted "
        "(Permission denied)"
    ) in result.output, result.output
    assert stuck in app_entry.ours_in_place()
    again = cli("app-entry", "remove")
    assert again.exit_code == 0, again.output
    assert "✓ removed rlx's app entry:" in again.output
    assert app_entry.ours_in_place() == []


@ROOT_WRITES_ANYWHERE
def test_app_entry_install_says_an_earlier_bundle_it_cannot_take_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RR1's MINOR 1, ``rlx app-entry install``: a release candidate's bundle (``rlx.app``)
    that cannot be taken away raised out of the install. Now the new entry is in place, the
    earlier one is said, and the run exits 1; the installer's and updates' line says it and
    never fails; once the folder can be written, the next install takes it."""
    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "darwin")
    earlier = app_entry.earlier_bundle()
    assert earlier != app_entry.bundle()
    for path, kind in app_entry.bundle_files(earlier).items():
        path.parent.mkdir(parents=True, exist_ok=True)
        data = plistlib.dumps({app_entry.BUNDLE_MARKER: "rlx"}) if kind == "plist" else b"x"
        path.write_bytes(data)
    stuck = earlier / "Contents" / "MacOS" / "rlx"

    with _shut(stuck.parent):
        said = app_entry.write_if_wanted()
        result = cli("app-entry", "install")

    assert said is not None and said.startswith("rlx's app entry is in place ("), said
    left = f"{paths.shown(stuck)} could not be deleted (Permission denied)"
    assert f"; an earlier entry stays: {left}" in said, said
    assert result.exit_code == 1, result.output
    assert not isinstance(result.exception, OSError), result.exception
    assert "✓ rlx is in your installed apps: " in result.output, result.output
    assert f"✗ an earlier rlx app entry is still in your apps: {left}" in result.output
    assert app_entry.is_ours(app_entry.bundle() / "Contents" / "Info.plist")
    assert app_entry.is_ours(earlier / "Contents" / "Info.plist"), "still rlx's, for next time"
    again = cli("app-entry", "install")
    assert again.exit_code == 0, again.output
    assert not earlier.exists()


@ROOT_WRITES_ANYWHERE
def test_a_move_back_says_an_entry_it_cannot_take(monkeypatch: pytest.MonkeyPatch) -> None:
    """The move back below 0.10.3 (``lifecycle._no_app_entry_for``) caught the raise; with
    ``remove_files`` fail-open it reads what was left, and says it as before."""
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "darwin")
    app_entry.write_entry()
    with _shut(_shut_folder("darwin")):
        said = lifecycle._no_app_entry_for(app_entry, "0.10.2.1")
    assert said is not None
    assert said.startswith("rlx's app entry could not be taken away ("), said
    assert "could not be deleted (Permission denied)): 0.10.2.1 cannot open from it" in said


def test_the_applications_folder_rlx_made_goes_with_its_last_entry_and_no_other_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """RR1's NIT 3: a new Mac has no ~/Applications, and writing the bundle made it; the
    uninstall left it empty. The ledger now records that rlx made it, and the uninstall that
    takes the last entry takes the folder too while it is empty. One the person made, or put
    anything in, stays."""
    from aisquare.services import lifecycle

    monkeypatch.setattr(app_entry, "platform_of", lambda platform=None, environ=None: "darwin")
    _uninstall_runs_here(monkeypatch)
    folder = app_entry.applications_dir()
    ledger = app_entry.ledger_file("darwin")
    assert not folder.exists()

    app_entry.write_entry()
    assert json.loads(ledger.read_text(encoding="utf-8"))[app_entry.FOLDER_KEY] == "created"
    plan = lifecycle.uninstall_plan()
    assert plan.app_entry_record is None, "the mark is no record that outlives the entry"
    lifecycle.uninstall(plan)
    assert not folder.exists(), "made by rlx, and empty: gone with the entry"

    folder.mkdir()  # the person's own
    app_entry.write_entry()
    assert app_entry.FOLDER_KEY not in json.loads(ledger.read_text(encoding="utf-8"))
    lifecycle.uninstall(lifecycle.uninstall_plan())
    assert folder.is_dir() and not any(folder.iterdir()), "the person's own folder stays"

    folder.rmdir()
    app_entry.write_entry()
    (folder / "Theirs.app").mkdir()  # the person's own app, beside rlx's
    lifecycle.uninstall(lifecycle.uninstall_plan())
    assert (folder / "Theirs.app").is_dir()
    (folder / "Theirs.app").rmdir()

    # Kept by a plain uninstall with the person's removal on record; --purge takes both. (The
    # last run took the ledger, and the folder stayed for the person's app: rlx's mark went
    # with the ledger, so rlx no longer counts that folder its own.)
    folder.rmdir()
    app_entry.write_entry()
    app_entry.remove_entry()  # the person's choice, recorded beside the mark
    lifecycle.uninstall(lifecycle.uninstall_plan())
    assert ledger.is_file(), "a plain uninstall keeps rlx's record"
    report = lifecycle.uninstall(lifecycle.uninstall_plan(purge=True))
    assert report.app_entry_record_taken and report.app_entry_record_error is None
    assert not folder.exists(), "the ledger deleted, the folder rlx made goes with it"
