"""rlx's home in a folder the person chose (``services.home_place``, 0.10.8).

Every test has a user home of its own and no home variable, so nothing here reads or writes this
machine's ``~/.rlx``. What the disk of a real folder answers is asked of the disk the tests run
on; the answers of disks it does not have (exFAT, a network share) are stood in for.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import disks, home_mark, paths
from aisquare.services import home_place, project_trust
from aisquare.services.home_place import PlaceRefused

posix = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


@pytest.fixture
def person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The person's own folder, with no rlx home in it and no variable that names one."""
    home = tmp_path / "person"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    yield home


@pytest.fixture
def ssd(tmp_path: Path) -> Path:
    """A folder that stands for another disk."""
    disk = tmp_path / "ssd"
    disk.mkdir()
    return disk


def _why(text: str | Path, **kwargs: int) -> str:
    with pytest.raises(PlaceRefused) as refused:
        home_place.look_at(str(text), **kwargs)
    return refused.value.reason


# --- which folder -------------------------------------------------------------------------------


@posix
def test_rlx_always_gets_a_folder_of_its_own_in_the_chosen_one(person: Path, ssd: Path) -> None:
    (ssd / "photos").mkdir()

    for chosen in (ssd, ssd / "new", ssd / "rlx-home", ssd / "new" / "rlx-home"):
        target = home_place.look_at(str(chosen))
        assert target.folder.name == "rlx-home" and target.folder.parent.name != "rlx-home"
        assert target.folder in (ssd / "rlx-home", ssd / "new" / "rlx-home"), target

    assert sorted(entry.name for entry in ssd.iterdir()) == ["photos"], "a look leaves nothing"


@posix
@pytest.mark.parametrize(
    "spell",
    [str, lambda p: f"'{p}'", lambda p: str(p).replace(" ", "\\ "), lambda p: f"  {p}/ "],
    ids=["plain", "quoted", "dropped", "spaces"],
)
def test_a_folder_is_read_as_a_person_or_a_terminal_writes_it(
    person: Path, ssd: Path, spell: Callable[[Path], str]
) -> None:
    folder = ssd / "my disk"
    folder.mkdir()

    assert home_place.look_at(spell(folder)).folder == folder / "rlx-home"


@posix
def test_a_tilde_is_the_person_s_own_folder(person: Path) -> None:
    assert home_place.look_at("~/big").folder == person / "big" / "rlx-home"


@posix
def test_what_cannot_hold_a_home_is_refused_in_one_sentence(
    person: Path, ssd: Path, tmp_path: Path
) -> None:
    (ssd / "notes.txt").write_text("x", encoding="utf-8")
    repo = ssd / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "deep").mkdir()
    full = ssd / "full" / "rlx-home"
    full.mkdir(parents=True)
    (full / "letter").write_text("x", encoding="utf-8")
    foreign = ssd / "foreign" / "rlx-home"
    foreign.mkdir(parents=True)
    (foreign / "rlx.db").write_text("x", encoding="utf-8")
    closed = ssd / "closed"
    closed.mkdir()

    assert _why("  ") == "name a folder"
    assert _why("big") == "big is not a whole path: start it with / or ~"
    assert _why(ssd / "gone" / "x") == f"{ssd}/gone is not there. Its disk may not be connected"
    assert _why(ssd / "notes.txt") == f"{ssd}/notes.txt is a file, not a folder"
    assert _why(repo / "deep") == (
        f"{repo}/deep is in the git repository {repo}, where rlx's files could be committed"
    )
    assert _why(ssd / "full") == f"{full} has files in it already: choose another folder"
    assert _why(ssd / "foreign") == (
        f"{foreign} holds the files of another rlx: choose another folder"
    )
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    if os.geteuid() != 0:
        closed.chmod(0o500)
        try:
            assert _why(closed) == f"you may not write in {closed}"
        finally:
            closed.chmod(0o700)


@posix
def test_a_folder_inside_the_home_is_refused(person: Path) -> None:
    (person / ".rlx" / "cache").mkdir(parents=True)

    for inside in ("~/.rlx", "~/.rlx/cache"):
        assert "is in rlx's own folder, ~/.rlx" in _why(inside)


@posix
def test_a_folder_a_cloud_service_copies_is_refused(person: Path, ssd: Path) -> None:
    library = person / "Library"
    for name, service in (
        ("Library/Mobile Documents/com~apple~CloudDocs", "iCloud"),
        ("Library/CloudStorage/GoogleDrive-me", "Google Drive"),
        ("Library/CloudStorage/OneDrive-Work", "OneDrive"),
        ("Dropbox (Work)", "Dropbox"),
        ("OneDrive - Work", "OneDrive"),
    ):
        (person / name).mkdir(parents=True)
        assert _why(person / name).startswith(f"{service} copies "), name
    (person / "Documents").mkdir()
    assert home_place.look_at("~/Documents").folder == person / "Documents" / "rlx-home"
    (library / "Mobile Documents" / "com~apple~CloudDocs" / "Documents").mkdir()
    assert _why("~/Documents").startswith("iCloud copies "), "iCloud keeps Documents too now"

    (ssd / "synced").mkdir()
    (ssd / "synced" / ".dropbox.cache").mkdir()
    assert _why(ssd / "synced").startswith("Dropbox copies "), "on another disk, by its own mark"


@posix
def test_a_place_where_no_disk_is_connected_is_refused(
    person: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A disk that went can leave its empty folder behind, on the computer's own disk."""
    where = home_place._where_a_disk_was
    monkeypatch.setattr(os.path, "ismount", lambda path: str(path) == "/Volumes/SSD")

    assert where(Path("/Volumes")) and where(Path("/Volumes/Old"))
    assert where(Path("/Volumes/Old/rlx")) and where(Path("/media/me/Old"))
    assert not where(Path("/Volumes/SSD")) and not where(Path("/Volumes/SSD/rlx"))
    assert not where(person)


# --- the disk -----------------------------------------------------------------------------------


@posix
def test_a_folder_of_another_computer_is_refused(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(disks, "disk_of", lambda folder: disks.Disk(ssd, "smbfs", network=True))

    assert "is a folder of another computer" in _why(ssd)


@posix
def test_the_room_is_what_goes_there_and_a_twentieth_and_never_under_a_gigabyte(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = [999_000_000]
    monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=free[0]))

    assert _why(ssd) == "there is not enough room: 999.0 MB free, and rlx needs 1.0 GB"
    free[0] = 20_900_000_000
    assert _why(ssd, needs=20_000_000_000) == (
        "there is not enough room: 20.9 GB free, and rlx needs 21.0 GB"
    )
    free[0] = 21_000_000_000
    assert home_place.look_at(str(ssd), needs=20_000_000_000).free == 21_000_000_000


@posix
@pytest.mark.parametrize(
    ("short", "kind", "said"),
    [
        ('["modes", "names", "sockets"]', "exfat", "cannot keep your sign-ins private"),
        ('["locks", "store"]', "odd", "lacks what rlx's files need (locks, a database two"),
    ],
    ids=["exfat", "no-locks"],
)
def test_a_disk_that_lacks_something_is_refused_with_its_format_and_the_way_out(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch, short: str, kind: str, said: str
) -> None:
    """What exFAT, FAT, HFS+ and APFS disk images answered on macOS is in the task's design."""
    monkeypatch.setattr(home_place, "_TRIES", f"print('''{short}''')")
    monkeypatch.setattr(disks, "disk_of", lambda folder: disks.Disk(ssd, kind))

    why = _why(ssd)

    shown = {"exfat": "exFAT"}.get(kind, kind)
    better = "APFS" if sys.platform == "darwin" else "ext4"
    assert why.startswith(f"this disk {said}"), why
    assert why.endswith(
        f"It is formatted as {shown}. Choose a folder on a disk formatted as {better}"
    ), why
    assert list(ssd.iterdir()) == []


@posix
def test_a_disk_that_goes_during_the_tries_is_no_traceback(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS ends a program whose store's disk is pulled (a bus error): it is not rlx."""
    monkeypatch.setattr(home_place, "_TRIES", "import os; os.kill(os.getpid(), 10)")

    assert _why(ssd) == f"the disk of {ssd} did not answer. It may not be connected"


@posix
def test_this_disk_passes_every_try_and_is_told_from_others(person: Path, ssd: Path) -> None:
    target = home_place.look_at(str(ssd))

    assert target.disk is not None and target.disk.kind and not target.disk.network
    assert os.stat(target.disk.top).st_dev == os.stat(ssd).st_dev, "its own top folder"
    assert not target.other_disk, "both are in one temporary folder"
    again = disks.disk_of(person)
    assert again == target.disk
    assert disks.volume_id(target.disk) == disks.volume_id(again)
    assert disks.computer_id() == disks.computer_id()


def test_linux_s_list_of_disks_is_read_by_the_deepest_and_the_latest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("Linux's paths")
    root = Path(os.path.realpath(tmp_path))
    named = str(root / "my ssd").replace(" ", "\\040")
    listed = tmp_path / "mountinfo"
    listed.write_text(
        "22 1 8:1 / / rw - ext4 /dev/sda1 rw\n"
        f"30 22 8:17 / {named} rw,nosuid shared:5 - vfat /dev/sdb1 rw\n"
        f"31 30 0:52 / {named} rw shared:6 - nfs4 box:/share rw\n"
        "broken line\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(disks, "_MOUNTS", listed)

    assert disks._linux_disk_of(root) == disks.Disk(Path("/"), "ext4")
    assert disks._linux_disk_of(root / "my ssd" / "x") == disks.Disk(
        root / "my ssd", "nfs4", network=True
    )


# --- a new home ---------------------------------------------------------------------------------


@posix
def test_a_new_home_is_a_link_and_everything_stays_spelled_from_it(person: Path, ssd: Path) -> None:
    runner = CliRunner()

    made = runner.invoke(app, ["move-home", "--to", str(ssd)])
    assert made.exit_code == 0, made.output
    folder = ssd / "rlx-home"
    assert made.output.replace("\n", " ").strip() == (
        f"rlx keeps its files in {folder}. ~/.rlx leads there."
    )
    assert runner.invoke(app, ["init", "--local", "--yes", "--no-project"]).exit_code == 0

    link = person / ".rlx"
    assert link.is_symlink() and os.readlink(link) == str(folder)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert paths.home_of() == (link, paths.NEW), "by its one name"
    assert (folder / "config.toml").is_file() and (folder / "rlx.db").is_file()
    assert sorted(entry.name for entry in person.iterdir() if entry.name.startswith(".rlx")) == [
        ".rlx",
        ".rlx-place.json",
    ]


@posix
@pytest.mark.parametrize("everyone", [False, True])
def test_a_disk_that_every_user_of_the_computer_can_read_is_said(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch, everyone: bool
) -> None:
    real = disks.disk_of

    def set_up_so(folder: Path) -> disks.Disk | None:
        found = real(folder)
        return None if found is None else replace(found, for_every_user=everyone)

    monkeypatch.setattr(disks, "disk_of", set_up_so)
    made = CliRunner().invoke(app, ["move-home", "--to", str(ssd)])
    assert made.exit_code == 0, made.output
    said = " ".join(made.output.split())
    assert (home_place.EVERY_USER_CAN_READ in said) is everyone
    another = ssd.with_name("another")
    another.mkdir()
    looked = CliRunner().invoke(app, ["move-home", "--to", str(another), "--dry-run"])
    assert looked.exit_code == 0, looked.output
    assert (home_place.EVERY_USER_CAN_READ in " ".join(looked.output.split())) is everyone


@posix
def test_the_two_small_files_say_which_home_it_is(person: Path, ssd: Path) -> None:
    started = home_place.start_home_in(str(ssd))

    place, mark = home_mark.read_place(), home_mark.read_mark(started.folder)
    assert place is not None and mark is not None
    assert (place.folder, place.id, place.count) == (ssd / "rlx-home", mark.id, 1)
    assert mark.known_as == os.path.realpath(person) + "/.rlx" and mark.left is None
    assert mark.computer == disks.computer_id()
    for small in (paths.place_record_path(), started.folder / paths.MARK):
        assert stat.S_IMODE(small.stat().st_mode) == 0o600, small


@posix
def test_a_start_that_stopped_before_its_link_is_taken_up(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as crash:

        def killed(self: Path, target: Path, target_is_directory: bool = False) -> None:
            raise KeyboardInterrupt

        crash.setattr(Path, "symlink_to", killed)
        with pytest.raises(KeyboardInterrupt):
            home_place.start_home_in(str(ssd))
    first = home_mark.read_mark(ssd / "rlx-home")
    assert first is not None and not os.path.lexists(person / ".rlx"), "no home yet"

    started = home_place.start_home_in(str(ssd))

    again = home_mark.read_mark(started.folder)
    assert again is not None and again.id == first.id
    assert home_place.start_home_in(str(ssd)) == started, "said twice, made once"


@posix
@pytest.mark.parametrize("there", [".rlx", ".aisquare"])
@pytest.mark.parametrize("away", [False, True], ids=["folder", "link-to-nothing"])
def test_no_new_home_is_made_beside_one_that_is_there_or_away(
    person: Path, ssd: Path, there: str, away: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One that is there is moved, which the command asks for first; off a terminal it stops."""
    monkeypatch.setattr(project_trust, "run_by_an_agent", lambda above=None: False)
    if away:
        (person / there).symlink_to(person / "unplugged" / "rlx-home")
    else:
        (person / there).mkdir()

    result = CliRunner().invoke(app, ["--json", "move-home", "--to", str(ssd)])

    error = "home_place_refused" if away else "home_move_unconfirmed"
    assert result.exit_code == 1 and json.loads(result.stdout)["error"] == error, result.output
    why = f"rlx's files are in ~/{there} already"
    if away and there == ".rlx":
        why = f"rlx's files are in {person}/unplugged/rlx-home, and that disk is not connected"
    with pytest.raises(PlaceRefused, match=why):
        home_place.start_home_in(str(ssd))
    assert list(ssd.iterdir()) == [] and not paths.place_record_path().exists()


@posix
def test_a_variable_that_names_the_home_keeps_it(
    person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(person / "mine"))

    with pytest.raises(PlaceRefused, match="RLX_HOME says where rlx's files are"):
        home_place.start_home_in(str(ssd))


def test_windows_says_not_yet(person: Path, ssd: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")

    assert _why(ssd) == "rlx cannot keep its files in another folder on Windows yet"
