"""``rlx uninstall --purge`` of a home in a folder the person chose (0.10.8): it takes the folder
rlx made there and ``~/.rlx``, and nothing beside them. With the disk away, or the link changed
by hand, it takes the link alone and says what stays."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import home_mark, paths
from aisquare.services import home_place, lifecycle
from tests.installer_seams import no_real_installer  # noqa: F401 — autouse, applied by import
from tests.test_home_away import Kept, kept
from tests.test_lifecycle_uninstall import World, tool, world

kept, tool, world = kept, tool, world  # fixtures

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


@pytest.fixture
def full(kept: Kept, world: World) -> Kept:
    """The home with something in it, and the person's own files beside it on their disk."""
    (kept.disk / "photos").mkdir()
    (kept.disk / "photos" / "one.jpg").write_text("mine", encoding="utf-8")
    (kept.folder / "projects").mkdir(exist_ok=True)
    (kept.folder / "projects" / "note").write_text("x", encoding="utf-8")
    (kept.folder / "to-photos").symlink_to(kept.disk / "photos")
    return kept


def _purge(*more: str) -> str:
    result = CliRunner().invoke(app, ["uninstall", "--purge", "--yes", *more])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_a_purge_takes_the_folder_and_the_link_and_nothing_beside_them(full: Kept) -> None:
    plan = CliRunner().invoke(app, ["uninstall", "--purge", "--dry-run"])
    assert f"DELETE {full.folder} and {full.link}, which leads there" in " ".join(
        plan.output.split()
    )
    assert full.folder.is_dir(), "a dry run"

    said = _purge()

    assert f"deleted {full.folder} and {full.link}" in said
    assert sorted(p.name for p in full.disk.iterdir()) == ["photos"]
    assert (full.disk / "photos" / "one.jpg").read_text("utf-8") == "mine"
    assert not any(name.name.startswith(".rlx") for name in full.person.iterdir())


def test_with_the_disk_away_only_the_link_goes_and_it_says_so(full: Kept) -> None:
    full.pull()
    drawer = full.disk.with_name("drawer")
    before = sorted(str(p) for p in drawer.rglob("*"))

    said = _purge()

    assert f"deleted {full.link}, the link alone" in said
    assert f"{full.folder} stays, with your files and logins in it: that disk is not" in said
    assert not any(name.name.startswith(".rlx") for name in full.person.iterdir())
    assert sorted(str(p) for p in drawer.rglob("*")) == before


@pytest.mark.parametrize("how", ["changed by hand", "an older copy", "another home"])
def test_a_link_to_anything_but_this_home_never_leads_a_delete(
    full: Kept, tmp_path: Path, how: str
) -> None:
    """Each of these folders has the marks of an rlx home: a name proves nothing."""
    place = home_mark.read_place()
    mark = home_mark.read_mark(full.link)
    assert place is not None and mark is not None
    target = full.folder
    if how == "changed by hand":
        target = tmp_path / "work" / "rlx-home"
        shutil.copytree(full.folder, target, symlinks=True)
        full.link.unlink()
        full.link.symlink_to(target)
    elif how == "an older copy":
        home_mark.write_place(home_mark.Place(place.folder, place.id, place.count + 1))
    else:
        home_mark.write_mark(full.folder, home_mark.Mark("another", mark.count))
    before = sorted(str(p) for p in target.rglob("*"))

    said = _purge()

    assert "the link alone" in said and f"{full.folder} stays" in said
    assert sorted(str(p) for p in target.rglob("*")) == before
    assert full.folder.is_dir() and not full.link.is_symlink()


def test_a_link_the_person_made_is_refused_as_ever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "config.toml").write_text("", encoding="utf-8")
    (tmp_path / ".rlx").symlink_to(tmp_path / "mine")

    reason = lifecycle.purge_refusal(tmp_path / ".rlx", custom=False)

    assert reason is not None and "is a link" in reason


def test_a_purge_that_stops_partway_can_be_run_again(
    full: Kept, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = shutil.rmtree

    def stuck(path: Path, *args: object, **kwargs: object) -> None:
        if Path(path).name == "projects":
            raise OSError(16, "Resource busy")
        real(path)

    monkeypatch.setattr(shutil, "rmtree", stuck)
    first = CliRunner().invoke(app, ["uninstall", "--purge", "--yes"])
    assert first.exit_code == 1 and "only partly deleted" in first.output
    assert full.link.is_symlink() and (full.folder / paths.MARK).is_file()

    monkeypatch.setattr(shutil, "rmtree", real)
    _purge()
    assert not full.folder.exists() and not full.link.is_symlink()


def test_an_older_folder_of_a_move_is_named_and_left(full: Kept) -> None:
    """It holds logins. Settings deletes it while the home is there; an uninstall says it is."""
    older = full.person / ".rlx-before-2027-01-01"
    older.mkdir()
    (older / "rlx.db").write_text("x", encoding="utf-8")

    as_json = json.loads(
        CliRunner().invoke(app, ["--json", "uninstall", "--purge", "--dry-run"]).stdout
    )
    said = _purge()

    assert as_json["home"]["older_folders"] == [str(older)]
    assert as_json["home"]["folder"] == str(full.folder.resolve())
    assert f"{older} stays" in said and (older / "rlx.db").is_file()


def test_a_plain_uninstall_keeps_the_home_and_names_the_folder(full: Kept) -> None:
    result = CliRunner().invoke(app, ["uninstall", "--yes"])
    assert result.exit_code == 0, result.output
    assert f"kept {full.folder}" in " ".join(result.output.split())
    assert full.folder.is_dir() and full.link.is_symlink()
    assert home_place.to_delete(full.link) == home_place.Leads(full.folder.resolve())
