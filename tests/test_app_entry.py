"""rlx in the installed apps, with its icon, opening rlx in the person's terminal (AE1, the
owner's report of 2026-12-05): the Linux ``.desktop`` entry and icons, the macOS
``~/Applications/rlx.app`` bundle, who writes them, and that only rlx's own files are removed.

Every folder is the test's own and no OS tool runs (``tests/conftest.py::no_real_app_entry``,
``no_real_login_item``, which names an installed ``rlx`` at ``<tmp>/os-login/bin/rlx``).
"""

from __future__ import annotations

import json
import plistlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli.app import app
from aisquare.core import paths, spawn
from aisquare.services import app_entry, service_login, tray
from tests.conftest import AppEntryOs

ROOT = Path(__file__).resolve().parent.parent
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
    assert keys["Exec"] == f"env PATH={path_env} {program} app-entry open"
    assert keys["TryExec"] == program
    assert keys["Icon"] == "rlx"
    assert keys["Terminal"] == "false"
    assert keys["Categories"] == "Development;Utility;"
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
    assert info["CFBundleName"] == "rlx"
    assert info["CFBundleIdentifier"] == "studio.aisquare.rlx"
    assert info["CFBundleExecutable"] == "rlx"
    assert info["CFBundleIconFile"] == "rlx"
    assert info["CFBundlePackageType"] == "APPL"
    assert info[app_entry.BUNDLE_MARKER] == "rlx"
    program = contents / "MacOS" / "rlx"
    assert program.stat().st_mode & 0o111
    text = program.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")
    assert f"export PATH={path_env}\n" in text
    assert text.rstrip().endswith(f"{service_login.entry_point()} app-entry open")
    icns = (contents / "Resources" / "rlx.icns").read_bytes()
    assert icns[:4] == b"icns" and struct.unpack(">I", icns[4:8])[0] == len(icns)
    assert set(report.files) == set(app_entry.bundle_files())


def test_the_bundle_is_registered_with_launch_services(
    no_real_app_entry: AppEntryOs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tool = tmp_path / "lsregister"
    tool.write_text("")
    monkeypatch.setattr(app_entry, "LSREGISTER", tool)
    app_entry.write_entry("darwin", {})
    assert no_real_app_entry.calls == [[str(tool), "-f", str(app_entry.bundle())]]
    app_entry.remove_entry("darwin", {})
    assert no_real_app_entry.calls[-1] == [str(tool), "-u", str(app_entry.bundle())]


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
    assert app_entry.removed_by_person()
    assert app_entry.write_if_wanted("linux", LINUX) is None
    assert not app_entry.desktop_file().exists()
    assert app_entry.entry_status("linux", LINUX).state == "removed"
    app_entry.write_entry("linux", LINUX)
    assert not app_entry.removed_by_person()
    assert app_entry.write_if_wanted("linux", LINUX) is not None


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
    # Asked once, it is refreshed with the rest from then on.
    assert app_entry.write_if_wanted("linux", LINUX) is not None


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
    assert keys["Exec"].endswith(f"{moved} app-entry open")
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


def test_no_terminal_found_is_said_in_words(monkeypatch: pytest.MonkeyPatch) -> None:
    def none(*_a: Any, **_k: Any) -> None:
        raise tray.TrayError("no terminal app found to open rlx in: name one in App settings")

    monkeypatch.setattr(tray, "open_rlx_in_terminal", none)
    result = cli("app-entry", "open")
    assert result.exit_code != 0
    assert "no terminal app found" in result.output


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
