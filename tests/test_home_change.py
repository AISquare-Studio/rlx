"""The home moved to a folder the person chose, and back (``services.home_change``, 0.10.8).

Each test has a user home of its own and folders that stand for disks. One agent, the service and
what else runs are stand-ins that write down when they are paused and brought back.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import (
    claude_accounts,
    claude_sharing,
    home_away,
    home_mark,
    locking,
    paths,
    swap,
)
from aisquare.core.store import store_session
from aisquare.core.workspace import project_id_for
from aisquare.models import CheckStatus, ProjectInfo
from aisquare.services import (
    diagnostics,
    home_change,
    home_copy,
    home_delete,
    home_forecast,
    home_migration,
    home_place,
    lifecycle,
    project_trust,
    tidy,
)
from aisquare.services.home_change import ChangeFailed, ChangeStopped
from aisquare.services.home_migration import PausedAgent, WhatPauses
from aisquare.services.home_place import PlaceRefused

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a link and POSIX modes")


@dataclass
class Fleet:
    """The person's home and folders, and one agent that runs on the home."""

    person: Path
    root: Path
    said: list[str] = field(default_factory=list)
    happened: list[str] = field(default_factory=list)
    runs: bool = True
    still: list[str] = field(default_factory=list)

    @property
    def home(self) -> Path:
        return self.person / ".rlx"

    def disk(self, name: str) -> Path:
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        return folder

    def older(self) -> list[Path]:
        return sorted(self.person.glob(".rlx-before-*"))

    def move(self, to: Path | str, **options: Any) -> home_change.Changed:
        return home_change.change_home(str(to), say=self.said.append, **options)

    def leftovers(self, *, free_lock_too: bool = False) -> list[str]:
        """What a move may never leave: the part of a copy, its steps, its listing, its lock. One
        that ended before its first step may leave the lock, which then means nothing."""
        return [
            str(found.relative_to(self.root))
            for found in self.root.rglob("*")
            if ".rlx-home-part-" in found.name
            or found.name.startswith((".rlx-move-", ".rlx-place-listing", ".rlx-new-"))
            or found.name == paths.PART_MARK
            or found.name.startswith((".rlx-try-", ".rlx-speed-"))
            or (found.name.startswith(".rlx-home-move-") and not free_lock_too)
        ]


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    person = tmp_path / "person"
    person.mkdir()
    monkeypatch.setenv("HOME", str(person))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    made = CliRunner().invoke(app, ["init", "--local", "--yes", "--no-project"])
    assert made.exit_code == 0, made.output
    here = Fleet(person, tmp_path)
    login = here.home / "accounts" / "claude" / "2" / ".credentials.json"
    login.parent.mkdir(parents=True)
    login.write_text('{"token": 1}', encoding="utf-8")
    login.chmod(0o600)
    (here.home / "cache" / "scratch").mkdir(parents=True, exist_ok=True)
    (here.home / "cache" / "scratch" / "big").write_bytes(b"x" * 100_000)
    note(here.home, "before")

    agent = PausedAgent(
        project_id="p", project="app", agent_id="a", label="coder-1", role="coder", task_id=None
    )

    def what() -> WhatPauses:
        return WhatPauses(agents=(agent.model_copy(),)) if here.runs else WhatPauses()

    def pause(pause: home_migration.Pause, root: Path, say: Callable[[str], None]) -> None:
        assert here.runs
        here.runs = False
        here.happened.append("paused")
        for one in pause.agents:
            one.state = "paused"
        home_migration._save_pause(root, pause)

    def resume(one: PausedAgent, line: str) -> str:
        here.runs = True
        here.happened.append(f"resumed on {os.path.realpath(here.home)}")
        return "a2"

    monkeypatch.setattr(home_migration, "what_pauses", what)
    monkeypatch.setattr(home_migration, "_pause_everything", pause)
    monkeypatch.setattr(home_migration, "_resume_agent", resume)
    monkeypatch.setattr(home_migration, "_stop_the_service", lambda: False)
    monkeypatch.setattr(home_migration, "_start_the_service_after_the_move", lambda *, ran: None)
    monkeypatch.setattr(
        home_migration,
        "running_on_home",
        lambda **_: list(here.still) + (["coder-1: stop it"] if here.runs else []),
    )
    monkeypatch.setattr(lifecycle, "refresh_recorded", lambda: ((), ()))
    return here


def note(home: Path, body: str) -> None:
    with closing(sqlite3.connect(home / "rlx.db")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS probe (body TEXT)")
        db.execute("INSERT INTO probe VALUES (?)", (body,))
        db.commit()


def notes(home: Path) -> list[str]:
    db = sqlite3.connect(home / "rlx.db")
    try:
        return [body for (body,) in db.execute("SELECT body FROM probe ORDER BY rowid")]
    finally:
        db.close()


def login(home: Path) -> str:
    text = (home / "accounts" / "claude" / "2" / ".credentials.json").read_text("utf-8")
    return str(json.loads(text)["token"])


def whole(home: Path) -> None:
    """The home is there, with everything in it, and commands run on it."""
    assert home_away.why_no_home() is None
    assert login(home) == "1" and notes(home)[0] == "before"
    assert (home / "cache" / "scratch" / "big").stat().st_size == 100_000
    status = CliRunner().invoke(app, ["status"])
    assert status.exit_code == 0, status.output
    with store_session() as store:
        store.list_projects(all=True)


# --- there, across and back -----------------------------------------------------------------------


def test_out_to_a_disk_on_to_another_and_back(fleet: Fleet) -> None:
    one, two = fleet.disk("one"), fleet.disk("two")
    boards = [project_id_for(p.resolve()) for p in (fleet.home, paths.your_week_dir())]
    first_ino = fleet.home.stat().st_ino

    out = fleet.move(one)

    assert os.readlink(fleet.home) == str((one / "rlx-home").resolve()) == str(out.folder)
    whole(fleet.home)
    assert fleet.happened == ["paused", f"resumed on {out.folder}"]
    assert out.before == fleet.older()[0] and out.before.stat().st_ino == first_ino
    assert notes(out.before) == ["before"] and login(out.before) == "1"
    assert fleet.leftovers() == []
    place, mark = home_mark.read_place(), home_mark.read_mark(fleet.home)
    assert place is not None and mark is not None
    assert (place.folder, place.id, place.count) == (out.folder, mark.id, 1)
    left = home_mark.read_mark(out.before)
    assert left is not None and left.left is not None and left.id == mark.id

    note(fleet.home, "on one")
    across = fleet.move(two)

    assert os.readlink(fleet.home) == str(two.resolve() / "rlx-home")
    whole(fleet.home)
    assert notes(fleet.home) == ["before", "on one"]
    assert across.before.parent == one.resolve() and across.before.name.startswith(
        "rlx-home-before-"
    )
    assert not (one / "rlx-home").exists(), "a later move may go there again"

    note(fleet.home, "on two")
    back = fleet.move("~/.rlx")

    assert not fleet.home.is_symlink() and fleet.home.is_dir()
    whole(fleet.home)
    assert notes(fleet.home) == ["before", "on one", "on two"]
    assert back.before.parent == two.resolve() and home_mark.read_place() is None
    assert [project_id_for(p.resolve()) for p in (fleet.home, paths.your_week_dir())] == boards
    assert fleet.leftovers() == []

    again = fleet.move(one)
    assert again.before in fleet.older() and len(fleet.older()) == 2, "a second move, a second one"
    whole(fleet.home)


def test_the_boards_keep_their_ids_on_every_disk(fleet: Fleet) -> None:
    def boards() -> list[str]:
        return [project_id_for(p.resolve()) for p in (fleet.home, paths.your_week_dir())]

    before = boards()
    fleet.move(fleet.disk("one"))
    assert boards() == before
    fleet.move(fleet.disk("two"))
    assert boards() == before


def test_what_claude_code_files_by_the_real_folder_is_found_from_every_disk(fleet: Fleet) -> None:
    """The captain's conversations and memory are kept by the real folder it works in."""
    projects = claude_accounts.list_accounts()[0].config_dir / "projects"
    assert fleet.root in projects.parents
    captain = paths.captain_dir()
    captain.mkdir(parents=True, exist_ok=True)
    first = projects / claude_sharing.memory_key(captain.resolve())
    (first / "memory").mkdir(parents=True)
    (first / "memory" / "MEMORY.md").write_text("known", encoding="utf-8")
    for place in (fleet.disk("one"), fleet.disk("two"), "~/.rlx"):
        fleet.move(place)
        now = projects / claude_sharing.memory_key(captain.resolve())
        assert (now / "memory" / "MEMORY.md").read_text("utf-8") == "known", place
    assert first.is_dir() and not first.is_symlink()


def test_a_folder_in_the_home_is_kept_by_the_home_s_one_name(fleet: Fleet) -> None:
    """One kept by a disk's own path would lead nowhere after the next move."""
    fleet.move(fleet.disk("one"))
    root = fleet.home.resolve() / "captain"
    with store_session() as store:
        store.ensure_project(ProjectInfo(id=project_id_for(root), root=root, name="captain"))
        kept = store.get_project(project_id_for(root))
    assert kept is not None and kept.root == fleet.person.resolve() / ".rlx" / "captain"


def test_a_link_the_person_made_moves_on_with_the_ids_it_had(fleet: Fleet, tmp_path: Path) -> None:
    mine = tmp_path / "mine"
    fleet.home.rename(mine)
    fleet.home.symlink_to(mine)
    before = project_id_for(fleet.home.resolve())

    changed = fleet.move(fleet.disk("one"))

    assert project_id_for(fleet.home.resolve()) == before
    whole(fleet.home)
    assert changed.before.parent == tmp_path and not mine.exists()


# --- nothing is paused for the long part, and a stop changes nothing ----------------------------


def test_everything_runs_while_the_copy_is_made(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, seen = home_copy.Copy.first_round, []

    def round_one(copy: home_copy.Copy) -> None:
        real(copy)
        seen.append((fleet.runs, home_away.why_no_home()))
        note(fleet.home, "written meanwhile")

    monkeypatch.setattr(home_copy.Copy, "first_round", round_one)
    fleet.move(fleet.disk("one"))
    assert seen == [(True, None)]
    assert notes(fleet.home) == ["before", "written meanwhile"]


def test_stopped_it_leaves_everything_as_it_was(fleet: Fleet) -> None:
    before = sorted(str(p) for p in fleet.root.rglob("*"))
    with pytest.raises(ChangeStopped):
        fleet.move(fleet.root / "one-new", stop=lambda: True)
    assert sorted(str(p) for p in fleet.root.rglob("*")) == before, "its folder too"
    assert fleet.happened == []
    whole(fleet.home)


def _a_copy_that_fails(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> str:
    def fails(copy: home_copy.Copy, **_: object) -> None:
        raise home_copy.CopyFailed("the disk is full")

    monkeypatch.setattr(home_copy.Copy, "second_round", fails)
    return "the disk is full"


def _an_exchange_that_fails(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> str:
    real = swap.exchange

    def fails(one: Path, other: Path) -> None:
        if one == fleet.home:
            raise OSError(5, "Input/output error", str(one))
        real(one, other)

    monkeypatch.setattr(swap, "exchange", fails)
    return "Input/output error"


def _something_that_still_runs(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> str:
    fleet.still.append("an older rlx (pid 7): quit it")
    return "an older rlx"


def _a_fault_nobody_thought_of(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> str:
    def fails(folder: Path) -> None:
        raise RuntimeError("odd")

    monkeypatch.setattr(home_copy, "flush", fails)
    return "odd"


@pytest.mark.parametrize(
    "fault",
    [
        _a_copy_that_fails,
        _an_exchange_that_fails,
        _something_that_still_runs,
        _a_fault_nobody_thought_of,
    ],
)
def test_a_switch_that_fails_resumes_everything_on_the_home_as_it_was(
    fleet: Fleet,
    monkeypatch: pytest.MonkeyPatch,
    fault: Callable[[Fleet, pytest.MonkeyPatch], str],
) -> None:
    disk, home = fleet.disk("one"), os.path.realpath(fleet.home)
    why = fault(fleet, monkeypatch)
    with pytest.raises(ChangeFailed, match=why) as failed:
        fleet.move(disk)
    assert fleet.happened == ["paused", f"resumed on {home}"]
    assert any("coder-1" in line for line in failed.value.resumed)
    assert list(disk.iterdir()) == [] and fleet.older() == [] and fleet.leftovers() == []
    note(fleet.home, "goes on")
    assert notes(fleet.home) == ["before", "goes on"], "the store takes writes again"
    whole(fleet.home)


def test_a_pass_of_tidy_never_holds_a_move_up(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One lock for the whole machine, held for up to an hour: by the home's own watcher, which
    the pause ends, or by another home's, which is no matter."""
    lock = tmp_path / "tidy.lock"
    monkeypatch.setattr(tidy, "pass_lock", lambda: lock)
    fd = locking.open_lock_file(lock)
    locking.acquire(fd, wait_s=0)
    pause, held = home_migration._pause_everything, []

    def and_its_watcher(*args: Any) -> None:
        pause(*args)
        os.close(fd)

    def round_two(copy: home_copy.Copy, **options: Any) -> None:
        held.append(locking.is_locked(lock))
        second(copy, **options)

    second = home_copy.Copy.second_round
    monkeypatch.setattr(home_migration, "_pause_everything", and_its_watcher)
    monkeypatch.setattr(home_copy.Copy, "second_round", round_two)
    fleet.move(fleet.disk("one"))
    assert held == [True], "no other pass begins while it switches"
    assert locking.is_locked(lock) is not True, "and it is let go"
    other = locking.open_lock_file(lock)
    locking.acquire(other, wait_s=0)
    monkeypatch.setattr(home_migration, "_pause_everything", pause)
    fleet.move("~/.rlx")
    os.close(other)
    whole(fleet.home)


def test_tidy_cannot_begin_while_the_home_moves(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    lock = tmp_path / "tidy.lock"
    monkeypatch.setattr(tidy, "pass_lock", lambda: lock)
    real, held = home_copy.Copy.first_round, []

    def round_one(copy: home_copy.Copy) -> None:
        held.append(locking.is_locked(lock))
        real(copy)

    monkeypatch.setattr(home_copy.Copy, "first_round", round_one)
    fleet.move(fleet.disk("one"))
    assert held == [True]


# --- what is written at the last moment -----------------------------------------------------------


WRITER = """
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1], timeout=60, isolation_level=None)
db.execute("SELECT count(*) FROM probe").fetchone()
print("open", flush=True)
sys.stdin.readline()
try:
    db.execute("INSERT INTO probe VALUES ('late')")
    print("went in", flush=True)
except sqlite3.Error as exc:
    print("refused:", exc, flush=True)
db.close()
"""


def test_a_program_that_writes_across_the_switch_is_refused_and_never_lost_unsaid(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It has the old store open by the home's one name from before, and writes while the copy is
    made. Before the lock and the triggers its write went into the folder nobody reads."""
    writer = subprocess.Popen(
        [sys.executable, "-c", WRITER, str(fleet.home / "rlx.db")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert writer.stdin is not None and writer.stdout is not None
    assert writer.stdout.readline() == "open\n"
    real = home_copy.copy_database

    def and_it_writes(here: Path, there: Path) -> None:
        real(here, there)
        if here.name == "rlx.db":
            assert writer.stdin is not None
            writer.stdin.write("now\n")
            writer.stdin.flush()
            time.sleep(0.5)
            assert writer.poll() is None, "it waits for the lock"

    monkeypatch.setattr(home_copy, "copy_database", and_it_writes)
    try:
        changed = fleet.move(fleet.disk("one"))
        said = writer.stdout.readline()
    finally:
        writer.stdin.close()
        writer.wait(30)
    assert said == "refused: rlx keeps its files in another folder now\n"
    assert notes(fleet.home) == ["before"] == notes(changed.before)
    assert home_delete.is_closed(changed.before / "rlx.db")
    assert not home_delete.is_closed(fleet.home / "rlx.db")
    note(fleet.home, "after")
    assert notes(fleet.home) == ["before", "after"]


def test_a_program_that_closes_the_old_store_after_takes_nothing_of_the_new_one(
    fleet: Fleet,
) -> None:
    """SQLite takes a log away by its name when the last one closes, and the name leads to the new
    store by then."""
    old = sqlite3.connect(fleet.home / "rlx.db", isolation_level=None)
    old.execute("SELECT count(*) FROM probe").fetchone()
    fleet.move(fleet.disk("one"))
    new = sqlite3.connect(fleet.home / "rlx.db", isolation_level=None)
    new.execute("PRAGMA wal_autocheckpoint=0")
    new.execute("INSERT INTO probe VALUES ('in the log')")
    assert (fleet.home / "rlx.db-wal").stat().st_size > 0, "control"
    old.close()
    assert (fleet.home / "rlx.db-wal").stat().st_size > 0
    assert notes(fleet.home) == ["before", "in the log"]
    new.close()


def test_a_login_renewed_in_the_gap_comes_along(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the last look and before the switch: by a program rlx does not know of."""
    real = home_change._close_for_good

    def and_a_login(store: sqlite3.Connection) -> None:
        real(store)
        path = fleet.home / "accounts" / "claude" / "2" / ".credentials.json"
        path.write_text('{"token": 2}', encoding="utf-8")

    monkeypatch.setattr(home_change, "_close_for_good", and_a_login)
    changed = fleet.move(fleet.disk("one"))
    assert login(fleet.home) == "2"
    assert changed.brought_over == ["accounts/claude/2/.credentials.json"]


def test_hooks_are_silent_only_while_it_switches(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    stages: dict[str, str | None] = {}

    def look(stage: str) -> None:
        away = home_away.why_no_home()
        stages[stage] = None if away is None else away.kind

    first, second = home_copy.Copy.first_round, home_copy.Copy.second_round

    def round_one(copy: home_copy.Copy) -> None:
        first(copy)
        look("copying")

    def round_two(copy: home_copy.Copy, **options: Any) -> None:
        second(copy, **options)
        look("switching")

    resume = home_migration._resume_agent

    def resumed(agent: PausedAgent, line: str) -> str:
        look("resuming")
        return resume(agent, line)

    monkeypatch.setattr(home_copy.Copy, "first_round", round_one)
    monkeypatch.setattr(home_copy.Copy, "second_round", round_two)
    monkeypatch.setattr(home_migration, "_resume_agent", resumed)
    fleet.move(fleet.disk("one"))
    assert stages == {"copying": None, "switching": "moving", "resuming": None}


def test_a_file_written_in_both_folders_keeps_the_home_s_own_and_is_named(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = home_change._settle_the_homes

    def and_both_write(steps: home_change.Steps) -> None:
        real(steps)
        for folder, token in ((Path(steps.before), 2), (fleet.home, 3)):
            path = folder / "accounts" / "claude" / "2" / ".credentials.json"
            path.write_text(json.dumps({"token": token}), encoding="utf-8")

    monkeypatch.setattr(home_change, "_settle_the_homes", and_both_write)
    changed = fleet.move(fleet.disk("one"))
    assert login(fleet.home) == "3" and login(changed.before) == "2"
    assert changed.brought_over == []
    assert [line for line in changed.notes if "accounts/claude/2/.credentials.json" in line]


# --- what is refused ----------------------------------------------------------------------------


def test_what_it_will_not_do_it_says_before_anything(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    one = fleet.disk("one")
    with pytest.raises(PlaceRefused, match="already"):
        home_change.look_before_moving("~/.rlx")
    with pytest.raises(PlaceRefused, match="not enough room"):
        home_change.look_before_moving(str(one), needs=10**18)
    fleet.move(one)
    with pytest.raises(PlaceRefused, match="already"):
        home_change.look_before_moving(str(one))
    with pytest.raises(PlaceRefused, match="not enough room"):
        home_change.look_before_moving("~/.rlx", needs=10**18)
    (fleet.disk("two") / "rlx-home").mkdir()
    (fleet.disk("two") / "rlx-home" / "rlx.db").write_text("x", encoding="utf-8")
    with pytest.raises(PlaceRefused, match="files of another rlx"):
        home_change.look_before_moving(str(fleet.disk("two")))
    monkeypatch.setattr(swap, "can_exchange", lambda folder: False)
    with pytest.raises(PlaceRefused, match="in one step"):
        home_change.look_before_moving(str(fleet.disk("three")))
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(fleet.disk("four")))
    with pytest.raises(PlaceRefused, match="RLX_HOME says where"):
        home_change.look_before_moving(str(fleet.disk("three")))


def test_a_second_move_at_once_is_refused(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    real, said = home_copy.Copy.first_round, []

    def another(copy: home_copy.Copy) -> None:
        def second() -> None:
            with pytest.raises(ChangeFailed) as refused:
                fleet.move(fleet.disk("two"))
            said.append(refused.value.reason)

        thread = threading.Thread(target=second)
        thread.start()
        thread.join(30)
        real(copy)

    monkeypatch.setattr(home_copy.Copy, "first_round", another)
    fleet.move(fleet.disk("one"))
    assert said == [home_migration.ANOTHER_MOVE]
    assert list(fleet.disk("two").iterdir()) == []
    whole(fleet.home)


# --- what may be deleted ------------------------------------------------------------------------


def _leave_steps(fleet: Fleet, **changed: Any) -> None:
    steps = home_change.Steps(
        stage="switching",
        way="out",
        source=str(fleet.home),
        folder=str(fleet.disk("one").resolve() / "rlx-home"),
        part=str(fleet.disk("one").resolve() / ".rlx-home-part-12345678"),
        before=str(fleet.home.with_name(".rlx-before-2026-01-01")),
        id="1" * 32,
        count=1,
        lock=str(home_migration.move_lock_path(str(fleet.home), named=False)),
    )
    for name, value in changed.items():
        setattr(steps, name, value)
    home_change._save_steps(steps)


def _everything(folder: Path) -> dict[str, bytes]:
    return {
        str(one.relative_to(folder)): one.read_bytes()
        for one in folder.rglob("*")
        if one.is_file() and not one.is_symlink() and not one.name.startswith("rlx.db")
    }


def test_the_old_home_is_untouched_by_the_run_after_a_crash_behind_the_switch(
    fleet: Fleet,
) -> None:
    """``~/.rlx`` does not lead to it any more, and that alone must never be why it goes."""
    was = _everything(fleet.home)
    _run_until(fleet, lambda: fleet.move(fleet.disk("one")), 1, after=True, at="_exchange")
    assert fleet.home.is_symlink(), "control: it ended behind the switch"
    older = fleet.older()[0] if fleet.older() else None
    assert older is not None and not older.is_symlink()

    fleet.runs = False
    home_migration.move_home(pause=True)

    now = _everything(older)
    assert {name: now.get(name) for name in was} == was and notes(older) == ["before"]
    whole(fleet.home)


@pytest.mark.parametrize("name", ["part", "folder"])
def test_a_folder_that_does_not_say_it_is_part_of_a_copy_is_never_deleted(
    fleet: Fleet, name: str
) -> None:
    """Whatever the steps file says of it: its name and its place say nothing."""
    theirs = fleet.disk("theirs") / "rlx-home"
    theirs.mkdir()
    (theirs / "photo").write_text("mine", encoding="utf-8")
    _leave_steps(fleet, **{name: str(theirs)})
    home_change.finish_what_broke_off()
    assert (theirs / "photo").read_text("utf-8") == "mine"
    assert home_change.read_steps() is None


@pytest.mark.parametrize("name", ["part", "folder"])
def test_the_home_in_use_is_never_deleted_even_if_it_says_it_is_part_of_a_copy(
    fleet: Fleet, name: str
) -> None:
    changed = fleet.move(fleet.disk("one"))
    steps = home_change.Steps("switching", "out", "", "", "", "", "other", 9, "")
    home_change._write_part_mark(changed.folder, steps)
    _leave_steps(fleet, way="between", **{name: str(changed.folder)})
    home_change.finish_what_broke_off()
    assert fleet.home.resolve() == changed.folder and changed.folder.is_dir()
    whole(fleet.home)


def test_a_part_left_on_a_disk_that_was_pulled_out_goes_with_the_next_try(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk, away = fleet.disk("one"), fleet.root / "unplugged"
    real = home_copy.Copy.first_round

    def pulled(copy: home_copy.Copy) -> None:
        real(copy)
        disk.rename(away)
        raise home_copy.CopyFailed("a disk is not connected any more")

    with monkeypatch.context() as patched:
        patched.setattr(home_copy.Copy, "first_round", pulled)
        with pytest.raises(ChangeFailed, match=r"Part of a copy is left in .*the next try"):
            fleet.move(disk)
    whole(fleet.home)
    away.rename(disk)
    assert list(disk.glob(".rlx-home-part-*")), "control"
    fleet.move(disk)
    assert [one.name for one in disk.iterdir()] == ["rlx-home"]
    whole(fleet.home)


def test_doctor_says_the_folder_the_files_are_kept_in(fleet: Fleet) -> None:
    def said() -> str:
        return diagnostics._check_home_filesystem().detail

    assert "kept in" not in said()
    moved = fleet.move(fleet.disk("one"))
    assert f"{fleet.home} (kept in {moved.folder})" in said()
    assert diagnostics._check_home_layout() is None, "a home on a disk is nothing to warn of"
    fleet.move("~/.rlx")
    assert "kept in" not in said()


def test_doctor_names_a_copy_that_broke_off_and_its_advice_takes_it_away(fleet: Fleet) -> None:
    disk = fleet.disk("one")
    assert _run_until(
        fleet, lambda: fleet.move(disk), 1, after=True, at=("first_round", home_copy.Copy)
    )
    row = diagnostics._check_home_layout()
    assert row is not None and row.status is CheckStatus.warn
    assert str(disk.resolve() / "rlx-home") in row.detail and "where they were" in row.detail
    assert row.fix is not None and "move-home" in row.fix
    assert list(disk.iterdir()), "control: part of a copy is there"

    fleet.runs = False
    result = CliRunner().invoke(app, ["move-home"])

    assert result.exit_code == 0, result.output
    assert list(disk.iterdir()) == [] and diagnostics._check_home_layout() is None
    whole(fleet.home)


def test_nothing_is_finished_or_undone_while_the_disk_is_away(fleet: Fleet) -> None:
    _run_until(fleet, lambda: fleet.move(fleet.disk("one")), 1, after=True, at="_exchange")
    fleet.disk("one").rename(fleet.root / "unplugged")
    steps = paths.place_steps_path().read_bytes()
    assert home_change.finish_what_broke_off() is False
    assert paths.place_steps_path().read_bytes() == steps
    (fleet.root / "unplugged").rename(fleet.root / "one")
    fleet.runs = False
    home_migration.move_home(pause=True)
    whole(fleet.home)
    assert fleet.leftovers() == [] and fleet.runs


# --- an older folder is the home again -----------------------------------------------------------


def test_with_the_disk_gone_for_good_the_folder_of_a_known_day_is_the_home_again(
    fleet: Fleet,
) -> None:
    disk = fleet.disk("one")
    before = fleet.move(disk).before
    highest = home_mark.read_place()
    assert highest is not None
    disk.rename(fleet.root / "broken")
    assert home_away.why_no_home() is not None

    home_change.use_older(before)

    assert not fleet.home.is_symlink() and not before.exists() and not before.is_symlink()
    whole(fleet.home)
    note(fleet.home, "goes on")
    assert notes(fleet.home) == ["before", "goes on"], "its store takes writes again"
    mark = home_mark.read_mark(fleet.home)
    assert mark is not None and mark.left is None and mark.count == highest.count + 1
    assert home_mark.put_back_at(fleet.home) is not None, "agents of the other home may run"
    assert mark.numbers_from > highest.highest - 1 and home_mark.read_place() is None
    with pytest.raises(PlaceRefused, match="there again"):
        home_change.use_older(before)


def test_an_older_folder_put_back_by_hand_is_opened_by_the_next_command(fleet: Fleet) -> None:
    before = fleet.move(fleet.disk("one")).before
    assert home_mark.put_back_at(fleet.home) is None, "a move alone puts nothing back"
    fleet.home.unlink()
    before.rename(fleet.home)
    assert home_delete.is_closed(fleet.home / "rlx.db"), "control"
    done = CliRunner().invoke(app, ["status"])
    assert done.exit_code == 0, done.output
    since = home_mark.put_back_at(fleet.home)
    assert since is not None and abs(datetime.now(UTC) - since) < timedelta(minutes=5)
    note(fleet.home, "goes on")
    whole(fleet.home)
    assert not home_away.needs_mending()


def test_a_home_closed_by_a_move_that_did_not_switch_is_opened_by_the_next_command(
    fleet: Fleet,
) -> None:
    """A power cut may keep the one and lose the other."""
    store = sqlite3.connect(fleet.home / "rlx.db", isolation_level=None)
    home_change._close_for_good(store)
    store.close()
    _leave_steps(fleet)
    with pytest.raises(sqlite3.IntegrityError, match="another folder now"):
        note(fleet.home, "no")
    assert CliRunner().invoke(app, ["status"]).exit_code == 0
    note(fleet.home, "yes")
    assert notes(fleet.home) == ["before", "yes"]


def test_an_uninstall_and_an_update_wait_for_a_move(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, said = home_copy.Copy.first_round, []

    def meanwhile(copy: home_copy.Copy) -> None:
        for command in (["uninstall", "--purge", "--yes"], ["upgrade", "--yes"]):
            done = CliRunner().invoke(app, command)
            said.append((done.exit_code, "being moved" in done.output))
        real(copy)

    monkeypatch.setattr(home_copy.Copy, "first_round", meanwhile)
    fleet.move(fleet.disk("one"))
    assert said == [(1, True), (1, True)]
    whole(fleet.home)


# --- a crash at every step ----------------------------------------------------------------------


@pytest.mark.parametrize("at", ["_exchange", "_after_the_switch"])
def test_the_same_move_given_again_after_a_crash_resumes_what_it_paused(
    fleet: Fleet, at: str
) -> None:
    """Behind the switch the folder is the home already, and ``--to`` it said so and no more: the
    agents, the watcher and the service stayed off, and nothing said that."""
    fleet.runs, disk = True, fleet.disk("one")
    assert _run_until(fleet, lambda: fleet.move(disk), 1, after=True, at=at)
    assert home_migration.pause_left() is not None, "the premise"
    fleet.happened.clear()
    done = CliRunner().invoke(app, ["move-home", "--to", str(disk), "--yes"])
    assert done.exit_code == 0, done.output
    assert f"resumed on {(disk / 'rlx-home').resolve()}" in fleet.happened
    assert "resuming what the move paused" in done.output
    assert home_migration.pause_left() is None and fleet.leftovers() == []
    fleet.happened.clear()
    again = CliRunner().invoke(app, ["move-home", "--to", str(disk), "--yes"])
    assert again.exit_code == 0 and "rlx keeps its files in" in again.output
    assert fleet.happened == [], "and once"


def test_an_older_folder_says_the_day_that_is_in_its_name(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person's day, also where it is another one than in Greenwich."""
    if sys.platform == "win32":
        pytest.skip("its clock is not set by a variable")
    behind = datetime.now(UTC).hour < 12
    with monkeypatch.context() as patched:
        patched.setenv("TZ", "XXX+12" if behind else "XXX-14")
        time.tzset()
        assert date.today() != datetime.now(UTC).date(), "the premise"
        fleet.move(fleet.disk("one"))
        [older] = home_forecast.older()
    time.tzset()
    assert older.folder.name == f".rlx-before-{older.left}"


def test_a_named_pipe_stays_behind_and_the_last_words_name_it(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    if sys.platform == "win32":
        pytest.skip("no named pipes in a folder")
    monkeypatch.setattr(project_trust, "run_by_an_agent", lambda: False)
    os.mkfifo(fleet.home / "my.pipe")
    assert fleet.move(fleet.disk("one")).left_out.pipes == ["my.pipe"]
    os.mkfifo(fleet.home / "my.pipe")
    done = CliRunner().invoke(app, ["move-home", "--to", str(fleet.disk("two")), "--yes"])
    assert done.exit_code == 0, done.output
    assert "Named pipes are not copied, and stay behind: my.pipe." in done.output


class Crash(BaseException):
    """The end of the process: nothing after it runs, a ``finally`` least of all."""


STEPS = [
    (home_change, "_save_steps"),
    (home_change, "write_mark"),
    (home_change, "write_place"),
    (home_change, "_write_part_mark"),
    (home_change, "_close_for_good"),
    (swap, "exchange"),
    (home_copy, "flush"),
    (home_copy, "copy_database"),
    (home_migration, "_save_pause"),
    (home_migration, "_pause_everything"),
    (home_migration, "_resume_agent"),
    (os, "rename"),
    (os, "replace"),
    (os, "symlink"),
    (os, "unlink"),
]
"""Everything a move does that changes something, by where it is called."""


def _run_until(
    fleet: Fleet,
    act: Callable[[], object],
    number: int,
    *,
    after: bool,
    at: str | tuple[str, type] | None = None,
) -> bool:
    """Run ``act`` in a process of its own that ends before (or right ``after``) its step
    ``number`` (of those ``at`` the one method, the move's own or the class given with it).
    Whether it got that far."""
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    only = (at, home_change._Move) if isinstance(at, str) else at
    pid = os.fork()
    if pid == 0:
        try:
            count = [0]

            def stepped(real: Callable[..., Any]) -> Callable[..., Any]:
                def step(*args: Any, **kwargs: Any) -> Any:
                    count[0] += 1
                    mine = count[0]
                    if mine == number and not after:
                        os._exit(9)
                    try:
                        return real(*args, **kwargs)
                    finally:  # one that fails, as a file that is gone already, is a step too
                        if mine == number:
                            os._exit(9)

                return step

            for where, name in STEPS if only is None else [(only[1], only[0])]:
                setattr(where, name, stepped(getattr(where, name)))
            act()
        except BaseException as exc:
            os.write(2, f"{type(exc).__name__}: {exc}\n".encode())
            os._exit(3)
        os._exit(0)
    _pid, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    assert code in (0, 9), code
    return code == 9


PARTS = 4


@pytest.mark.parametrize("part", range(PARTS))
@pytest.mark.parametrize("way", ["out", "between", "back"])
def test_ended_at_any_step_the_next_run_finishes_or_undoes_it(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, way: str, part: int
) -> None:
    """Before and after each thing a move does: the home is whole at once, what was paused is
    offered and comes back, nothing is left, and the move can be made again."""
    monkeypatch.setattr(home_place, "_refuse_by_trying", lambda folder, disk: None)
    monkeypatch.setattr(swap, "can_exchange", lambda folder: True)
    monkeypatch.setattr(home_copy, "flush", lambda folder: None)  # a program ends, no computer
    fleet.move(fleet.disk("start")) if way != "out" else None
    target = "~/.rlx" if way == "back" else str(fleet.disk("target"))
    number = part + 1 - PARTS
    ends: set[str] = set()
    while True:
        number += PARTS
        assert number < 200
        reached = [
            _one_crash(fleet, way, target, number, after=after, ends=ends)
            for after in (False, True)
        ]
        if not any(reached):
            break
    assert number > 15, "the steps were counted"
    assert ends == {"switched", "not switched"}


def _one_crash(
    fleet: Fleet, way: str, target: str, number: int, *, after: bool, ends: set[str]
) -> bool:
    at = f"{way}, step {number}, {'after' if after else 'before'}"
    fleet.runs, was = True, os.path.realpath(fleet.home)
    reached = _run_until(fleet, lambda: fleet.move(target), number, after=after)
    whole(fleet.home)
    switched = os.path.realpath(fleet.home) != was or (way == "out" and fleet.home.is_symlink())
    if reached:
        ends.add("switched" if switched else "not switched")
    paused = home_migration.pause_left()
    steps = home_change.read_steps()
    left, refusal = lifecycle.home_move_left()
    if paused is not None:
        fleet.runs = not any(agent.state == "paused" for agent in paused.agents)
        assert left is not None and refusal is None, at
    said: list[str] = []
    if steps is not None or paused is not None:
        home_migration.move_home(pause=True, say=said.append)
    assert home_migration.pause_left() is None, at
    _only_a_whole_copy_stays(fleet, said, at)
    assert fleet.leftovers(free_lock_too=steps is None) == [], at
    assert lifecycle.home_move_left() == (None, None), at
    assert fleet.runs, f"{at}: the agent came back"
    whole(fleet.home)
    place = home_mark.read_place()
    if fleet.home.is_symlink():
        assert place is not None and str(place.folder) == os.readlink(fleet.home), at
    else:
        assert place is None, at
    _put_back(fleet, way, switched)
    return reached


def _only_a_whole_copy_stays(fleet: Fleet, said: list[str], at: str) -> None:
    """A run that ended between the copy's own mark and the switch leaves one that is whole. The
    next run cannot know that it was never used: it keeps it and says so, and the person may take
    it away."""
    stores = [*fleet.root.glob("*/rlx-home/rlx.db"), *fleet.person.glob(".rlx-home-part-*/rlx.db")]
    for copy in [store.parent for store in stores]:
        if copy.resolve() == fleet.home.resolve():
            continue
        assert home_mark.read_mark(copy) is not None and notes(copy) == ["before"], at
        assert [line for line in said if str(copy) in line and "whole copy" in line], (at, said)
        assert copy not in [one.folder for one in home_forecast.older()], at
        shutil.rmtree(copy)


def _put_back(fleet: Fleet, way: str, switched: bool) -> None:
    """As it was before the crash, for the next one."""
    if switched:
        fleet.runs = True
        if way == "out":
            fleet.move("~/.rlx")
        else:
            fleet.move(fleet.disk("start"))
    for folder in (*fleet.older(), *fleet.root.glob("*/rlx-home-before-*")):
        shutil.rmtree(folder)
