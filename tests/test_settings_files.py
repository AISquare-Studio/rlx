"""App settings' *Where rlx's files are* (0.10.8): what it says, the dialog that moves them, the
older copy's deletion, and the command both hand over to.

On ``test_home_change``'s ``fleet``: a user home of its own, and folders that stand for disks.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button, Checkbox, Input, Static
from typer.testing import CliRunner

from aisquare.cli import home as home_cli
from aisquare.cli.app import app as rlx
from aisquare.cli.ui import home_gone
from aisquare.cli.ui.home_gone import HomeGoneApp, UseOlder
from aisquare.cli.ui.move_files import DeleteOlder, MoveFiles
from aisquare.cli.ui.views.doctor import DoctorView
from aisquare.cli.ui.views.settings_files import FilesPlace
from aisquare.core import home_away, paths
from aisquare.services import (
    home_change,
    home_copy,
    home_forecast,
    home_migration,
    project_trust,
    tidy,
)
from aisquare.services.home_migration import WhatPauses
from aisquare.services.home_place import (
    EVERY_USER_CAN_READ,
    WHO_CAN_READ,
    PlaceRefused,
    Target,
)
from tests.test_home_change import Fleet, fleet, login, note, notes, whole
from tests.ui_workers import settle_until

__all__ = ["fleet"]  # a fixture

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


class Page(App[None]):
    """The row on a page of its own, with the app's answer to a hand-over written down."""

    def __init__(self) -> None:
        super().__init__()
        self.handed: list[tuple[str, ...]] = []

    def compose(self) -> ComposeResult:
        yield FilesPlace()

    def on_doctor_view_hand_off(self, event: DoctorView.HandOff) -> None:
        self.handed.append(event.args)


def text(app: App[Any], query: str) -> str:
    return str(app.screen.query_one(query, Static).render())


def button(app: App[Any], query: str) -> Button:
    return app.screen.query_one(query, Button)


@pytest.mark.parametrize("size", [(80, 24), (120, 40)])
def test_the_dialog_says_what_the_move_takes_and_hands_it_to_the_command(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setattr("aisquare.services.home_place._on_another_disk", lambda folder: True)
        monkeypatch.setattr(Target, "for_every_user", True)
        monkeypatch.setattr(home_forecast, "freed_first", lambda plan: 3_000_000_000)
        disk, app = fleet.disk("one"), Page()
        async with app.run_test(size=size) as pilot:
            await settle_until(app, lambda: not button(app, "#files-change").disabled)
            assert text(app, "#files-where").startswith("~/.rlx, with ")
            assert not app.query_one("#files-older-row").display
            button(app, "#files-change").press()
            await settle_until(app, lambda: isinstance(app.screen, MoveFiles))
            assert "They are in ~/.rlx now." in text(app, "#move-here")

            app.screen.query_one("#move-to", Input).value = "disk"
            button(app, "#move-next").press()
            await settle_until(app, lambda: "start it with / or ~" in text(app, "#move-said"))
            app.screen.query_one("#move-to", Input).value = str(fleet.root / "no" / "such" / "disk")
            await pilot.press("enter")
            await settle_until(app, lambda: "disk may not be connected" in text(app, "#move-said"))
            assert text(app, "#move-said").rstrip().endswith("may not be connected.")

            app.screen.query_one("#move-to", Input).value = str(disk)
            await pilot.press("enter")
            await settle_until(
                app, lambda: str(button(app, "#move-next").label) == "Close rlx and move"
            )
            lines = text(app, "#move-lines")
            assert str(disk.resolve() / "rlx-home") in lines and WHO_CAN_READ in lines
            assert EVERY_USER_CAN_READ in lines
            assert "you can stop it" in lines and "coder-1" in lines and "~/.rlx-before-" in lines
            assert "3.0 GB" in str(app.screen.query_one("#move-tidy", Checkbox).label)
            ok = button(app, "#move-next")
            assert ok.region.bottom <= size[1] and ok.region.right <= size[0] and ok.region.height
            ok.press()
            await settle_until(app, lambda: bool(app.handed))
        assert app.handed == [
            ("move-home", "--to", str(disk), "--yes", "--reopen", "--tidy"),
        ]
        assert not fleet.home.is_symlink() and fleet.leftovers() == [], "nothing moved yet"

    asyncio.run(on_the_page())


def test_another_folder_typed_takes_the_answer_back(fleet: Fleet) -> None:
    async def on_the_page() -> None:
        app = Page()
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(app, lambda: not button(app, "#files-change").disabled)
            button(app, "#files-change").press()
            await settle_until(app, lambda: isinstance(app.screen, MoveFiles))
            app.screen.query_one("#move-to", Input).value = str(fleet.disk("one"))
            await pilot.press("enter")
            await settle_until(app, lambda: app.screen.query_one("#move-takes").display)
            app.screen.query_one("#move-to", Input).value = str(fleet.disk("two"))
            await settle_until(app, lambda: str(button(app, "#move-next").label) == "Next")
            assert not app.screen.query_one("#move-takes").display
            await pilot.press("escape")
            await settle_until(app, lambda: not isinstance(app.screen, MoveFiles))
        assert app.handed == []

    asyncio.run(on_the_page())


def test_a_home_a_variable_names_is_said_so_and_has_no_change(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setenv(paths.RLX_HOME_ENV, str(fleet.disk("mine")))
        app = Page()
        async with app.run_test(size=(80, 24)):
            await settle_until(app, lambda: "RLX_HOME says so" in text(app, "#files-where"))
            assert button(app, "#files-change").disabled

    asyncio.run(on_the_page())


def test_the_older_copy_is_deleted_by_its_own_button_and_question(fleet: Fleet) -> None:
    async def on_the_page() -> None:
        before = fleet.move(fleet.disk("one")).before
        app = Page()
        async with app.run_test(size=(80, 24)) as pilot:
            await settle_until(app, lambda: bool(app.query_one("#files-older-row").display))
            assert before.name in text(app, "#files-older")
            button(app, "#files-delete-older").press()
            await settle_until(app, lambda: isinstance(app.screen, DeleteOlder))
            await pilot.press("escape")
            await settle_until(app, lambda: not isinstance(app.screen, DeleteOlder))
            assert before.is_dir(), "a no keeps it"
            button(app, "#files-delete-older").press()
            await settle_until(app, lambda: isinstance(app.screen, DeleteOlder))
            button(app, "#older-delete").press()
            await settle_until(app, lambda: not before.exists())
            await settle_until(app, lambda: not app.query_one("#files-older-row").display)
        whole(fleet.home)

    asyncio.run(on_the_page())


def test_an_older_copy_is_deleted_only_while_the_home_itself_is_right(fleet: Fleet) -> None:
    disk = fleet.disk("one")
    before = fleet.move(disk).before
    theirs = fleet.person / ".rlx-before-mine"
    theirs.mkdir()
    (theirs / "photo").write_text("mine", encoding="utf-8")
    assert [one.folder for one in home_forecast.older()] == [before]
    with pytest.raises(PlaceRefused, match="not an older copy"):
        home_forecast.delete_older(theirs)
    with pytest.raises(PlaceRefused):
        home_forecast.delete_older(fleet.home)
    with pytest.raises(PlaceRefused):
        home_forecast.delete_older(disk / "rlx-home")
    disk.rename(fleet.root / "unplugged")
    with pytest.raises(PlaceRefused, match="not connected"):
        home_forecast.delete_older(before)
    assert login(before) == "1"
    (fleet.root / "unplugged").rename(disk)

    home_forecast.delete_older(before, stop=lambda: True)
    assert home_forecast.older(), "one that is stopped is offered again"
    (before / "accounts" / "shut").mkdir(mode=0o500)
    home_forecast.delete_older(before)
    assert not before.exists() and (theirs / "photo").exists()
    whole(fleet.home)


def test_with_the_disk_away_the_files_of_a_known_day_are_offered(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def on_the_page() -> None:
        monkeypatch.setattr(home_gone, "LOOK_SECONDS", 0.05)
        disk = fleet.disk("one")
        before = fleet.move(disk).before
        day = home_forecast.older()[0].left
        disk.rename(fleet.root / "broken")
        away = home_away.why_no_home()
        assert away is not None
        app = HomeGoneApp(away)
        async with app.run_test(size=(80, 24)):
            await settle_until(app, lambda: bool(app.screen.query("#home-older")))
            older = button(app, "#home-older")
            assert str(older.label) == f"Use those of {day}…"
            assert older.region.x < button(app, "#home-empty").region.x
            assert button(app, "#home-quit").region.right <= 80
            older.press()
            await settle_until(app, lambda: isinstance(app.screen, UseOlder))
            button(app, "#older-go").press()
            await settle_until(app, lambda: app.return_value is not None or not app.is_running)
        assert app.return_value == "back" and not before.exists()
        whole(fleet.home)

    asyncio.run(on_the_page())


# --- the command ------------------------------------------------------------------------------


@pytest.fixture
def person(monkeypatch: pytest.MonkeyPatch) -> None:
    """Somebody at a terminal, and not an agent of theirs."""
    monkeypatch.setattr(project_trust, "run_by_an_agent", lambda above=None: False)
    monkeypatch.setattr(home_cli, "_stdin_is_a_terminal", lambda: True)


def run(*words: str, typed: str | None = None) -> tuple[int, str]:
    done = CliRunner().invoke(rlx, list(words), input=typed)
    return done.exit_code, done.output


@pytest.mark.usefixtures("person")
def test_the_command_says_what_it_takes_asks_and_moves(fleet: Fleet) -> None:
    disk = fleet.disk("one")
    code, said = run("move-home", "--to", str(disk), typed="n\n")
    assert code == 0 and "nothing changed" in said and "coder-1" in said
    assert not fleet.home.is_symlink() and fleet.runs
    code, said = run("move-home", "--to", str(disk), typed="y\n")
    assert code == 0 and "✓ rlx keeps its files in" in said, said
    assert fleet.home.is_symlink()
    whole(fleet.home)
    code, said = run("move-home", "--to", str(disk))
    assert code == 0 and "rlx keeps its files in" in said, "there already is no fault"
    note(fleet.home, "there")
    code, said = run("--json", "move-home", "--to", "~/.rlx", "--yes")
    answer = json.loads(said.strip().splitlines()[-1])
    assert code == 0 and answer["moved"] and answer["folder"] == str(fleet.home.resolve())
    assert notes(fleet.home) == ["before", "there"]


@pytest.mark.usefixtures("person")
def test_a_dry_run_changes_nothing_and_says_as_much_under_json(fleet: Fleet) -> None:
    before = sorted(str(p) for p in fleet.root.rglob("*") if "rlx.db" not in p.name)
    (fleet.root / "one").mkdir()
    code, said = run("--json", "move-home", "--to", str(fleet.root / "one"), "--dry-run")
    answer = json.loads(said)
    assert code == 0 and answer["dry_run"] and answer["bytes"] > 100_000
    (fleet.root / "one").rmdir()
    after = sorted(str(p) for p in fleet.root.rglob("*") if "rlx.db" not in p.name)
    assert after == before


@pytest.mark.usefixtures("person")
def test_it_refuses_in_a_sentence_and_leaves_everything(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = run("move-home", "--to", str(fleet.root / "no" / "such" / "disk"), "--yes")
    assert code == 1 and "Its disk may not be connected" in said
    monkeypatch.setattr(
        home_migration, "what_pauses", lambda: WhatPauses(blocked=("an old rlx runs: quit it",))
    )
    code, said = run("move-home", "--to", str(fleet.disk("one")), "--yes")
    assert code == 1 and "an old rlx runs" in said
    monkeypatch.setattr(project_trust, "run_by_an_agent", lambda above=None: True)
    code, said = run("move-home", "--to", str(fleet.disk("one")), "--yes")
    assert code == 1 and "by you, not by an agent" in said
    whole(fleet.home)
    assert not fleet.home.is_symlink() and fleet.leftovers() == []


@pytest.mark.usefixtures("person")
def test_stopped_while_it_copies_it_says_that_nothing_changed(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    def pressed(copy: home_copy.Copy) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(home_copy.Copy, "first_round", pressed)
    code, said = run("move-home", "--to", str(fleet.disk("one")), "--yes")
    assert code == 1 and "stopped: nothing changed" in said
    assert fleet.leftovers() == [] and fleet.happened == []
    whole(fleet.home)


@pytest.mark.usefixtures("person")
def test_what_a_broken_off_move_left_is_taken_up_by_the_next(fleet: Fleet) -> None:
    from tests.test_home_change import _run_until

    disk = fleet.disk("one")
    _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at="_exchange")
    assert home_change.switched_by_a_crash()
    fleet.runs = False
    code, said = run("move-home")
    assert code == 0 and fleet.runs, said
    assert fleet.leftovers() == []
    whole(fleet.home)


def test_how_long_it_takes_is_said_as_a_person_says_it() -> None:
    said = [home_forecast.how_long(seconds) for seconds in (1, 61, 600, 9000)]
    assert said == ["less than a minute", "about 1 minute", "about 10 minutes", "about 2 hours"]


def test_what_tidy_frees_counts_only_what_lies_in_the_home(fleet: Fleet, tmp_path: Path) -> None:
    from types import SimpleNamespace

    items = [
        SimpleNamespace(path=fleet.home / "cache" / "scratch", bytes=5),
        SimpleNamespace(path=tmp_path / "elsewhere", bytes=7),
    ]
    assert home_forecast.freed_first(SimpleNamespace(items=items)) == 5  # type: ignore[arg-type]


def test_tidy_goes_first_and_only_when_the_move_is_real(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What nobody uses is never copied, and looking at what a move takes frees nothing."""
    done: list[str] = []
    count = home_forecast.count_files

    def counted(*args: Any, **options: Any) -> home_forecast.Size:
        done.append("count")
        return count(*args, **options)

    def freed(plan: object) -> object:
        done.append("free")
        return SimpleNamespace(bytes=3 * 10**9)

    monkeypatch.setattr(project_trust, "run_by_an_agent", lambda above=None: False)
    monkeypatch.setattr(home_forecast, "count_files", counted)
    monkeypatch.setattr(tidy, "plan", lambda **_: None)
    monkeypatch.setattr(tidy, "apply", freed)
    words = ["move-home", "--to", str(fleet.disk("one")), "--yes", "--tidy"]

    looked = CliRunner().invoke(rlx, [*words, "--dry-run"])
    assert looked.exit_code == 0 and done == ["count"], looked.output
    done.clear()
    moved = CliRunner().invoke(rlx, words)

    assert moved.exit_code == 0 and done == ["free", "count"], moved.output
    assert "freed 3.0 GB first" in moved.output and fleet.home.is_symlink()
