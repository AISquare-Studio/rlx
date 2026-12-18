"""``core.folders``: the person's own Downloads folder on each OS, and showing them a file there.

Each platform's answer is asked for here on every platform: Linux's ``user-dirs.dirs`` is a file in
the test's own home, Windows' known folder a stand-in, and no test opens a window.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from aisquare.core import folders


def _user_dirs(home: Path, text: str, config: str = ".config") -> None:
    folder = home / config
    folder.mkdir(parents=True)
    (folder / "user-dirs.dirs").write_text(text, encoding="utf-8")


def test_macos_is_downloads_in_the_home(tmp_path: Path) -> None:
    _user_dirs(tmp_path, 'XDG_DOWNLOAD_DIR="$HOME/Elsewhere"\n')
    assert folders.downloads_dir(platform="darwin", home=tmp_path, env={}) == tmp_path / "Downloads"


@pytest.mark.parametrize(
    ("line", "folder"),
    [
        ('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"', "Téléchargements"),
        ('  XDG_DOWNLOAD_DIR = "$HOME/a \\"b\\" c"  ', 'a "b" c'),
        ('XDG_DOWNLOAD_DIR="$HOME/old"\nXDG_DOWNLOAD_DIR="$HOME/new"', "new"),
        # xdg-user-dirs' way of saying there is none: the rest of the desktop saves in the home
        ('XDG_DOWNLOAD_DIR="$HOME/"', "."),
        ('XDG_DOWNLOAD_DIR="$HOME"', "."),
        ('XDG_DOWNLOAD_DIR="relative"', "Downloads"),
        ('#XDG_DOWNLOAD_DIR="$HOME/off"', "Downloads"),
        ('XDG_DESKTOP_DIR="$HOME/Bureau"', "Downloads"),
        ("", "Downloads"),
    ],
)
def test_linux_is_where_the_desktop_keeps_it(tmp_path: Path, line: str, folder: str) -> None:
    _user_dirs(tmp_path, f"# This file is written by xdg-user-dirs-update\n{line}\n")
    found = folders.downloads_dir(platform="linux", home=tmp_path, env={})
    assert found == tmp_path / folder


def test_linux_reads_the_config_home_it_is_told_of_and_takes_an_absolute_folder(
    tmp_path: Path,
) -> None:
    away = (tmp_path / "data" / "dl").as_posix()
    _user_dirs(tmp_path, f'XDG_DOWNLOAD_DIR="{away}"\n', config="conf")
    env = {"XDG_CONFIG_HOME": str(tmp_path / "conf")}
    found = folders.downloads_dir(platform="linux", home=tmp_path / "home", env=env)
    if away.startswith("/"):  # a Windows runner's path is no POSIX one, and is left alone
        assert found == Path(away)
    plain = folders.downloads_dir(platform="linux", home=tmp_path / "home", env={})
    assert plain == tmp_path / "home" / "Downloads", "no file: the usual folder"


def test_windows_is_the_known_folder_wherever_it_was_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    moved = tmp_path / "OneDrive" / "Downloads"
    monkeypatch.setattr(folders, "_known_folder", lambda: moved)
    assert folders.downloads_dir(platform="win32", home=tmp_path, env={}) == moved
    monkeypatch.setattr(folders, "_known_folder", lambda: None)
    assert folders.downloads_dir(platform="win32", home=tmp_path, env={}) == tmp_path / "Downloads"


def test_the_file_manager_is_asked_its_own_way(tmp_path: Path) -> None:
    file = tmp_path / "a, b.png"
    assert folders.show_command(file, platform="darwin") == ("open", "-R", str(file))
    # in quotes of its own: a comma ends the path for Explorer, and Python would add none for one
    assert folders.show_command(file, platform="win32") == f'explorer /select,"{file}"'
    assert folders.show_command(file, platform="linux") == ("xdg-open", str(tmp_path))


@pytest.mark.parametrize(
    ("env", "platform", "shows"),
    [
        ({}, "darwin", True),
        ({}, "win32", True),
        ({"SSH_CONNECTION": "a"}, "darwin", False),
        ({}, "linux", False),
        ({"DISPLAY": ":0"}, "linux", True),
        ({"WAYLAND_DISPLAY": "w", "SSH_TTY": "/dev/pts/1"}, "linux", False),
    ],
)
def test_a_window_is_opened_only_in_front_of_the_person(
    env: dict[str, str], platform: str, shows: bool
) -> None:
    assert folders.can_show(env, platform=platform) is shows


def test_show_in_folder_asks_once_and_never_over_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, ...]] = []

    def show(argv: tuple[str, ...]) -> bool:
        asked.append(argv)
        return True

    monkeypatch.setattr(folders, "_show", show)
    monkeypatch.setattr(folders, "can_show", lambda: False)
    assert not folders.show_in_folder(tmp_path / "a.png")
    assert asked == []
    monkeypatch.setattr(folders, "can_show", lambda: True)
    assert folders.show_in_folder(tmp_path / "a.png")
    assert len(asked) == 1


def test_a_path_is_read_from_the_home_on() -> None:
    assert folders.as_read(Path.home() / "Downloads" / "a.png") == str(
        Path("~") / "Downloads" / "a.png"
    )
    assert folders.as_read(Path("/elsewhere/a.png")) == str(Path("/elsewhere/a.png"))
