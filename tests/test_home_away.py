"""rlx while its home's disk is not connected (``core.home_away``, 0.10.8): it says where the home
is, and makes, reads and writes nothing in its place.

The home is in a folder that stands for another disk, in a user home of the test's own. Pulling
the disk out is that folder renamed: ``~/.rlx`` then leads to nothing, as it does on a real one.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare import statusline
from aisquare.cli.app import app
from aisquare.core import claude_accounts, disks, home_away, home_mark, paths
from aisquare.core.locking import held, open_lock_file
from aisquare.core.workspace import project_id_for
from aisquare.services import home_change, home_delete, home_place

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


@dataclass
class Kept:
    """A home kept on a disk of the test's own."""

    person: Path
    disk: Path

    @property
    def folder(self) -> Path:
        return self.disk / "rlx-home"

    @property
    def link(self) -> Path:
        return self.person / ".rlx"

    def pull(self) -> None:
        self.disk.rename(self.disk.with_name("drawer"))

    def plug(self) -> None:
        self.disk.with_name("drawer").rename(self.disk)

    def everything(self) -> list[str]:
        """Every name in the person's folder and where disks are, but the drawer's."""
        root = self.person.parent
        return sorted(
            str(found.relative_to(root))
            for found in root.rglob("*")
            if "drawer" not in found.relative_to(root).parts
        )


@pytest.fixture
def kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Kept]:
    person, disk = tmp_path / "person", tmp_path / "ssd"
    person.mkdir()
    disk.mkdir()
    monkeypatch.setenv("HOME", str(person))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    home_place.start_home_in(str(disk))
    made = CliRunner().invoke(app, ["init", "--local", "--yes", "--no-project"])
    assert made.exit_code == 0, made.output
    yield Kept(person, disk)


AWAY = [
    ["status"],
    ["doctor"],
    ["fleet", "ls"],
    ["board"],
    ["init", "--local", "--yes", "--no-project"],
    ["upgrade", "--yes"],
    ["config", "set", "experimental.opencode", "true"],
]


def test_every_command_says_where_the_home_is_and_makes_nothing(kept: Kept) -> None:
    kept.pull()
    before = kept.everything()

    for command in AWAY:
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 1, (command, result.output)
        assert isinstance(result.exception, SystemExit), (command, result.exception)
        assert result.output.replace("\n", " ").strip() == (
            f"✗ rlx's files are in {kept.folder}, and that disk is not connected. Connect it, "
            "then try again."
        ), command
    as_json = CliRunner().invoke(app, ["--json", "status"])

    assert json.loads(as_json.stdout)["error"] == "home_away"
    assert kept.everything() == before, "no new home, and nothing where the disk was"
    kept.plug()
    assert CliRunner().invoke(app, ["status"]).exit_code == 0, "as it was once it is back"


def test_a_hook_is_silent_and_writes_nothing(kept: Kept) -> None:
    kept.pull()
    before = kept.everything()

    for event in ("session-start", "session-end", "user-prompt-submit"):
        hook = CliRunner().invoke(app, ["hook", event], input=json.dumps({"session_id": "x"}))
        assert hook.exit_code == 0 and hook.output == "", (event, hook.output)

    assert kept.everything() == before


def test_an_old_home_beside_it_is_never_used_instead(kept: Kept) -> None:
    """0.10.7 falls back to it: a board of weeks ago, in the place of today's."""
    (kept.person / ".aisquare").mkdir()
    (kept.person / ".aisquare" / paths.OLD_STORE).write_text("old", encoding="utf-8")
    kept.pull()

    assert paths.home_of() == (kept.link, paths.NEW)
    assert statusline.home() == kept.link
    assert CliRunner().invoke(app, ["status"]).exit_code == 1
    kept.link.unlink()
    assert paths.home_of() == (kept.link, paths.NEW), "nor once the link is gone too"
    assert statusline.home() == kept.link


def test_another_folder_in_its_place_is_not_the_home(kept: Kept) -> None:
    """A disk of the same name, and an older copy of the home: neither is written to."""
    kept.pull()
    kept.folder.mkdir(parents=True)
    empty = home_away.why_no_home()
    assert empty is not None and (empty.kind, empty.usable) == ("other", False)
    assert "it does not hold rlx's files" in empty.said
    place = home_mark.read_place()
    assert place is not None
    home_mark.write_mark(kept.folder, home_mark.Mark(place.id, place.count - 1))
    older = home_away.why_no_home()
    assert older is not None and "it holds an older copy of rlx's files" in older.said
    home_mark.write_mark(kept.folder, home_mark.Mark(place.id, place.count, left="2027-01-01"))
    left = home_away.why_no_home()
    assert left is not None and left.said == older.said

    store = sqlite3.connect(kept.folder / "rlx.db", isolation_level=None)
    store.execute("CREATE TABLE notes (body TEXT)")
    home_change._close_for_good(store)
    store.close()

    before, mark = kept.everything(), home_mark.read_mark(kept.folder)
    assert CliRunner().invoke(app, ["status"]).exit_code == 1
    refused = CliRunner().invoke(app, ["move-home", "--to", str(kept.disk), "--yes"])
    assert refused.exit_code == 1, refused.output
    assert kept.everything() == before and home_mark.read_mark(kept.folder) == mark
    assert home_delete.is_closed(kept.folder / "rlx.db")


@pytest.mark.parametrize("what", ["computer", "disk"])
def test_the_home_on_another_computer_or_a_copied_disk_is_asked_about(
    kept: Kept, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    """The same files twice are two homes as soon as both are used: never taken silently."""
    place, mark = home_mark.read_place(), home_mark.read_mark(kept.link)
    assert place is not None and mark is not None
    if what == "computer":
        monkeypatch.setattr(disks, "computer_id", lambda: "another one")
        said = "but they were last used on another computer"
    else:
        monkeypatch.setattr(disks, "volume_id", lambda disk: "another one")
        said = "but on another disk than before, maybe a copy of it"
    if what == "computer" and mark.computer is None:
        home_mark.write_mark(kept.link, replace(mark, computer="this one"))
    if what == "disk" and place.volume is None:
        home_mark.write_place(replace(place, volume="this one"))

    away = home_away.why_no_home()
    assert away is not None and away.usable and said in away.said, away
    unsure = CliRunner().invoke(app, ["move-home", "--to", str(kept.disk)])
    assert unsure.exit_code == 1 and "add --yes" in unsure.output
    assert home_away.why_no_home() is not None, "asked, not taken"

    sure = CliRunner().invoke(app, ["move-home", "--to", str(kept.disk), "--yes"])
    assert sure.exit_code == 0, sure.output
    assert home_away.why_no_home() is None


def test_a_link_somebody_took_away_is_made_again_when_asked(kept: Kept) -> None:
    kept.link.unlink()
    away = home_away.why_no_home()
    assert away is not None and away.kind == "unlinked" and "leads there again" in away.said
    assert CliRunner().invoke(app, ["status"]).exit_code == 1
    assert not os.path.lexists(kept.link), "no new home in its place"

    elsewhere = CliRunner().invoke(app, ["move-home", "--to", str(kept.person)])
    again = CliRunner().invoke(app, ["move-home", "--to", str(kept.disk)])

    assert elsewhere.exit_code == 1, "the home is there: a second one is not started"
    assert again.exit_code == 0, again.output
    assert home_away.why_no_home() is None and kept.link.resolve() == kept.folder.resolve()


def test_not_allowed_is_not_away(kept: Kept) -> None:
    """macOS asks before a program reads a removable disk. Told "connect the disk", a person
    would look for a fault that is not there."""
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    if os.geteuid() == 0:
        pytest.skip("root looks into any folder")
    kept.disk.chmod(0)
    try:
        away = home_away.why_no_home()
    finally:
        kept.disk.chmod(0o700)
    assert away is not None and away.kind == "closed", away
    assert "does not let rlx read them" in away.said and "not connected" not in away.said


def test_only_the_switch_of_a_move_that_runs_holds_commands_back(kept: Kept) -> None:
    """A long copy changes nothing for anybody, and a move that broke off holds nobody."""
    lock = kept.person / ".lock"
    steps = {"stage": "copying", "folder": "/new/rlx-home", "lock": str(lock)}

    def said(stage: str) -> home_away.Away | None:
        body = json.dumps({**steps, "stage": stage})
        paths.place_steps_path().write_text(body, encoding="utf-8")
        return home_away.why_no_home()

    fd = open_lock_file(lock)
    try:
        with held(fd, wait_s=0):
            assert said("copying") is None
            moving = said(home_away.SWITCHING)
            hook = CliRunner().invoke(app, ["hook", "session-start"], input="{}")
    finally:
        os.close(fd)

    assert moving is not None and moving.kind == "moving"
    assert "are moving to /new/rlx-home right now" in moving.said
    assert hook.exit_code == 0 and hook.output == ""
    assert said(home_away.SWITCHING) is None, "nobody holds the lock: it broke off"


def test_a_plain_home_and_a_link_of_the_person_s_own_are_as_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    assert home_away.why_no_home() is None, "no home yet"
    (tmp_path / "mine").mkdir()
    (tmp_path / ".rlx").symlink_to(tmp_path / "mine")
    assert home_away.why_no_home() is None, "a link with no file beside it"
    (tmp_path / ".rlx").unlink()
    (tmp_path / ".rlx").mkdir()
    assert home_away.why_no_home() is None
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(tmp_path / "gone" / "x"))
    assert home_away.why_no_home() is None, "a variable's home is that variable's to say"


# --- the home's one name ------------------------------------------------------------------------


def test_the_folder_it_is_in_is_read_as_the_home_by_its_one_name(
    kept: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spelled by the disk's folder, every login's Keychain item would have another name."""
    for spelling in (str(kept.folder), f"{kept.folder}/", str(kept.link)):
        for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
            monkeypatch.setenv(name, spelling)
        assert paths.home_of() == (kept.link, paths.NEW), spelling
    kept.pull()
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(kept.folder))
    assert paths.home_of() == (kept.link, paths.NEW), "with the disk away too"


def test_the_boards_of_rlx_s_own_folders_keep_their_ids_wherever_the_home_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The captain's board and *Your week*'s are found by an id made from their path."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    home, disk = tmp_path / ".rlx", tmp_path / "ssd" / "rlx-home"
    disk.mkdir(parents=True)
    home.mkdir()
    ids = [project_id_for(home.resolve()), project_id_for(paths.your_week_dir().resolve())]
    outside = project_id_for(disk)

    home.rmdir()
    home.symlink_to(disk)
    assert project_id_for(home.resolve()) != ids[0], "control: a bare link loses the board"
    known = os.path.realpath(tmp_path) + "/.rlx"
    home_mark.write_mark(disk, home_mark.Mark("one", 1, known_as=known))

    assert [
        project_id_for(home.resolve()),
        project_id_for(paths.your_week_dir().resolve()),
    ] == ids
    assert project_id_for(tmp_path / "ssd") != outside, "a folder beside it is as it is"


# --- account numbers ----------------------------------------------------------------------------


def test_the_highest_account_number_is_kept_beside_the_link(kept: Kept) -> None:
    """A home started anew goes on above it: the system keeps the old logins by number."""
    first = claude_accounts.create_account()
    second = claude_accounts.create_account("codex")
    place = home_mark.read_place()

    assert place is not None and place.highest == max(first.slot, second.slot)
    mark = home_mark.read_mark(kept.link)
    assert mark is not None
    home_mark.write_mark(kept.link, replace(mark, numbers_from=9))
    assert claude_accounts.next_free_slot() == 9
