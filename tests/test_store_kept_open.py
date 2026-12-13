"""FS1: the watcher holds one idle connection to the store, so a look costs no file events.

SQLite deletes the store's ``-wal`` and ``-shm`` files when the last connection closes and the
next open makes them again, so each of rlx's short looks, some four a second, was a batch of
changes for macOS's file-event service, which stops freeing memory after some 8 million
(``core.file_events``). ``core.store.KeptOpen`` keeps the files in place. What it must never do
is cost the store anything: not a write, not a checkpoint made to wait, and nothing of a store
that was put in the old one's place.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from aisquare.core import paths
from aisquare.core.store import KeptOpen, store_session
from aisquare.models import ProjectInfo
from aisquare.services import watch as watch_service

held_here = pytest.mark.skipif(sys.platform == "win32", reason="none is held on Windows")


def wal() -> Path:
    return Path(f"{paths.db_path()}-wal")


def add(project: str, root: Path) -> None:
    (root / project).mkdir(exist_ok=True)
    with store_session() as store:
        store.onboard_project(ProjectInfo(id=project, root=root / project))


def projects() -> set[str]:
    with store_session() as store:
        return {each.id for each in store.list_projects()}


def rows_of(database: Path) -> set[str]:
    """The projects in a copy of the store, read as any SQLite reader would."""
    with contextlib.closing(sqlite3.connect(database)) as copy:
        return {name for (name,) in copy.execute("SELECT id FROM project")}


def in_a_child(sql: str) -> str:
    """``sql`` run by another process, as every look of rlx's own is."""
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); "
            "print(c.execute(sys.argv[2]).fetchone()); c.commit(); c.close()",
            str(paths.db_path()),
            sql,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture
def kept() -> Iterator[KeptOpen]:
    found = KeptOpen()
    yield found
    found.close()


@held_here
def test_a_look_leaves_the_log_in_place_while_one_is_held(kept: KeptOpen, tmp_path: Path) -> None:
    """The same file before and after, by inode: nothing deleted, nothing made, no event."""
    add("prj_one", tmp_path)
    assert not wal().exists(), "without one, the last close deletes it: each look makes it again"
    assert kept.keep() and kept.keep()
    before = wal().stat().st_ino
    for _ in range(3):
        assert projects() == {"prj_one"}
        assert in_a_child("SELECT count(*) FROM project") == "(1,)"
    assert wal().stat().st_ino == before


@held_here
def test_writes_and_checkpoints_go_on_as_if_it_were_not_there(
    kept: KeptOpen, tmp_path: Path
) -> None:
    add("prj_one", tmp_path)
    assert kept.keep()
    add("prj_two", tmp_path)
    assert projects() == {"prj_one", "prj_two"}
    busy, *_ = in_a_child("PRAGMA wal_checkpoint(TRUNCATE)").strip("()").split(", ")
    assert busy == "0" and wal().stat().st_size == 0, "a whole checkpoint never waits for it"
    assert in_a_child("PRAGMA integrity_check") == "('ok',)"


@held_here
def test_closed_last_it_leaves_every_write_in_the_stores_own_file(
    kept: KeptOpen, tmp_path: Path
) -> None:
    """A copy of ``rlx.db`` alone has them all then, and no log is left for an older copy put
    back in its place to be read with."""
    add("prj_one", tmp_path)
    assert kept.keep()
    for n in range(20):
        add(f"prj_{n:03}", tmp_path)
    alone = tmp_path / "held.db"
    shutil.copyfile(paths.db_path(), alone)
    assert len(rows_of(alone)) < 21, "held, the newest are in the log: the files are one set"
    for suffix in ("-wal", "-shm"):
        shutil.copyfile(f"{paths.db_path()}{suffix}", f"{alone}{suffix}")
    assert len(rows_of(alone)) == 21, "and copied as one, they are whole"

    kept.close()

    assert not wal().exists() and not Path(f"{paths.db_path()}-shm").exists()
    copy = tmp_path / "copy.db"
    shutil.copyfile(paths.db_path(), copy)
    assert rows_of(copy) == projects() and len(projects()) == 21


@held_here
def test_closed_while_another_has_the_store_it_leaves_the_log_to_it(
    kept: KeptOpen, tmp_path: Path
) -> None:
    add("prj_one", tmp_path)
    assert kept.keep()
    with store_session() as other:
        other.list_projects()
        before = wal().stat().st_ino
        kept.close()
        assert wal().stat().st_ino == before
    assert not wal().exists()


@held_here
def test_a_store_put_in_the_old_ones_place_keeps_its_own_log(
    kept: KeptOpen, tmp_path: Path
) -> None:
    """Letting go of the old store touches nothing of the new one's, which is held from then
    on. (SQLite sees the file was replaced and would leave the log too; this pins it.)"""
    add("prj_old", tmp_path)
    assert kept.keep()
    for suffix in ("", "-wal", "-shm"):
        os.replace(f"{paths.db_path()}{suffix}", tmp_path / f"old.db{suffix}")
    add("prj_new", tmp_path)
    with contextlib.closing(sqlite3.connect(paths.db_path())) as writer:
        writer.execute("CREATE TABLE last_word (said TEXT)")
        writer.execute("INSERT INTO last_word VALUES ('kept')")
        writer.commit()
        assert wal().stat().st_size > 0
        new = wal().stat().st_ino
        assert kept.keep(), "the new store is held in the old one's stead"
        assert wal().stat().st_ino == new, "its log is the same file"
        assert in_a_child("SELECT said FROM last_word") == "('kept',)"
    assert projects() == {"prj_new"}
    assert wal().stat().st_ino == new, "held: the last of the others left, and it is still there"


@held_here
def test_it_never_writes(kept: KeptOpen, tmp_path: Path) -> None:
    add("prj_one", tmp_path)
    assert kept.keep() and kept._connection is not None
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        kept._connection.execute("DELETE FROM project")


def test_with_no_store_or_an_empty_one_none_is_held_or_made(kept: KeptOpen) -> None:
    """A store that was truncated is the next open's to say and rebuild."""
    database = paths.db_path()
    assert not database.exists() and not kept.keep() and not database.exists()
    database.parent.mkdir(parents=True, exist_ok=True)
    database.touch()
    assert not kept.keep() and database.stat().st_size == 0


def test_a_damaged_store_is_not_held_and_raises_nothing(kept: KeptOpen) -> None:
    database = paths.db_path()
    database.parent.mkdir(parents=True, exist_ok=True)
    database.write_bytes(b"not a database, and long enough to be read as one" * 100)
    assert not kept.keep()


def test_on_windows_none_is_held(
    kept: KeptOpen, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add("prj_one", tmp_path)
    monkeypatch.setattr(sys, "platform", "win32")
    assert not kept.keep() and not wal().exists()


@held_here
def test_the_watcher_holds_one_while_it_runs_and_lets_go_as_it_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add("prj_one", tmp_path)
    seen: list[bool] = []

    class Ticks:
        settings = watch_service.Watcher(stale=False, tidy=False).settings

        def tick(self) -> object:
            projects()
            seen.append(wal().exists())
            raise KeyboardInterrupt  # ends the loop at its first tick, through its finally

    monkeypatch.setattr(watch_service, "Watcher", Ticks)
    with pytest.raises(KeyboardInterrupt):
        watch_service.run(interval=0.01, on_tick=lambda report: None)
    assert seen == [True]
    projects()
    assert not wal().exists(), "no one holds it any more"
