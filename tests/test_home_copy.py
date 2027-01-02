"""A folder copied to another disk in two rounds, while it is in use (``services.home_copy``)."""

from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from aisquare.services import home_copy
from aisquare.services.home_copy import Copy, CopyFailed, CopyStopped, Progress

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and links")


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A folder with one of everything a home holds."""
    top = tmp_path / "from"
    (top / "accounts" / "2").mkdir(parents=True)
    (top / "accounts" / "2" / "login.json").write_text('{"token": 1}', encoding="utf-8")
    (top / "accounts" / "2" / "login.json").chmod(0o600)
    (top / "cache" / "scratch").mkdir(parents=True)
    (top / "cache" / "scratch" / "big").write_bytes(os.urandom(1 << 16))
    (top / "config.toml").write_text("[ui]\n", encoding="utf-8")
    (top / "config.toml").chmod(0o640)
    (top / "twin-a").write_text("twin", encoding="utf-8")
    os.link(top / "twin-a", top / "twin-b")
    (top / "way").symlink_to("accounts/2")
    (top / "nowhere").symlink_to("/nothing/here")
    (top / "shut").mkdir()
    (top / "shut" / "in").write_text("in", encoding="utf-8")
    (top / "shut").chmod(0o500)
    db = sqlite3.connect(top / "rlx.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE notes (body TEXT)")
    db.execute("INSERT INTO notes VALUES ('one')")
    db.commit()
    db.close()
    os.utime(top / "config.toml", ns=(10**18, 10**18 + 7))
    return top


@pytest.fixture
def start(source: Path, tmp_path: Path) -> Iterator[Callable[..., Copy]]:
    made: list[Copy] = []

    def begin(**options: object) -> Copy:
        target = tmp_path / "to"
        target.mkdir()
        copy = Copy(source, target, tmp_path / "listing", **options)  # type: ignore[arg-type]
        made.append(copy)
        return copy

    yield begin
    for copy in made:
        copy.close()
    for folder in tmp_path.rglob("shut"):
        folder.chmod(0o700)


def tree(top: Path) -> dict[str, tuple[object, ...]]:
    """What is in ``top``, and how: a database by what it holds."""
    found: dict[str, tuple[object, ...]] = {}
    for path in sorted(top.rglob("*")):
        name = str(path.relative_to(top))
        if name.endswith(("-wal", "-shm")):
            continue
        info = path.lstat()
        if path.is_symlink():
            found[name] = ("link", os.readlink(path))
        elif path.is_dir():
            found[name] = ("folder", info.st_mode)
        elif path.read_bytes().startswith(home_copy.MAGIC):
            found[name] = ("database", tuple(notes(path)), info.st_mode)
        else:
            found[name] = (path.read_bytes(), info.st_mode, info.st_mtime_ns)
    return found


def notes(path: Path) -> list[str]:
    db = sqlite3.connect(path)
    try:
        return [body for (body,) in db.execute("SELECT body FROM notes ORDER BY rowid")]
    finally:
        db.close()


def test_the_copy_is_the_folder(source: Path, start: Callable[..., Copy]) -> None:
    told: list[Progress] = []
    copy = start(progress=told.append)
    copy.first_round()
    assert not (copy.target / "rlx.db").exists(), "a database in use waits"
    copy.second_round()
    copy.finish()

    assert tree(copy.target) == tree(source)
    twins = [(copy.target / name).stat().st_ino for name in ("twin-a", "twin-b")]
    assert twins[0] == twins[1]
    assert copy.left.count == 0 and copy.changed_since() == []
    assert told[-1].files >= 5 and told[-1].bytes >= 1 << 16


def test_the_second_round_brings_what_changed_and_takes_what_went(
    source: Path, start: Callable[..., Copy]
) -> None:
    copy = start()
    copy.first_round()
    login, config = source / "accounts" / "2" / "login.json", source / "config.toml"
    login.write_text('{"token": 2}', encoding="utf-8")
    was = config.stat()
    config.write_text("[aa]\n", encoding="utf-8")  # as long as before, and its old time
    os.utime(config, ns=(was.st_atime_ns, was.st_mtime_ns))
    shutil.rmtree(source / "cache" / "scratch")
    (source / "way").unlink()
    (source / "way").mkdir()
    (source / "way" / "new").write_text("new", encoding="utf-8")
    (source / "nowhere").unlink()
    (source / "twin-a").write_text("other", encoding="utf-8")
    (source / "accounts" / "2").rename(source / "accounts" / "3")
    (source / "twin-b").chmod(0o600)
    db = sqlite3.connect(source / "rlx.db")
    db.execute("INSERT INTO notes VALUES ('two')")
    db.commit()
    copy.second_round()
    copy.finish()

    assert tree(copy.target) == tree(source)
    assert notes(copy.target / "rlx.db") == ["one", "two"]
    assert not (copy.target / "accounts" / "2").exists()
    db.close()


def test_a_file_written_while_it_is_copied_is_copied_again(
    source: Path, start: Callable[..., Copy], monkeypatch: pytest.MonkeyPatch
) -> None:
    real, login = home_copy.copy_bytes, source / "accounts" / "2" / "login.json"

    def and_then_it_changes(here: bytes, *args: object, **kwargs: object) -> None:
        real(here, *args, **kwargs)  # type: ignore[arg-type]
        if here.endswith(b"login.json"):
            monkeypatch.setattr(home_copy, "copy_bytes", real)
            login.write_text('{"token": "renewed"}', encoding="utf-8")

    monkeypatch.setattr(home_copy, "copy_bytes", and_then_it_changes)
    copy = start()
    copy.first_round()
    copy.second_round()
    assert (copy.target / "accounts" / "2" / "login.json").read_text("utf-8") == (
        '{"token": "renewed"}'
    )


def test_a_file_that_does_not_come_out_the_same_ends_the_copy(
    source: Path, start: Callable[..., Copy], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = home_copy.copy_bytes

    def one_wrong(here: bytes, there: bytes, *args: object, **kwargs: object) -> None:
        real(here, there, *args, **kwargs)  # type: ignore[arg-type]
        if here.endswith(b"login.json"):
            Path(os.fsdecode(there)).write_text("garbled", encoding="utf-8")

    monkeypatch.setattr(home_copy, "copy_bytes", one_wrong)
    with pytest.raises(CopyFailed, match=r"login\.json is not the same on that disk"):
        start().first_round()


def test_what_cannot_be_read_is_left_in_the_cache_and_ends_it_elsewhere(
    source: Path, start: Callable[..., Copy]
) -> None:
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    if os.geteuid() == 0:
        pytest.skip("root reads everything")
    (source / "cache" / "theirs").write_text("x", encoding="utf-8")
    (source / "cache" / "theirs").chmod(0)
    copy = start()
    copy.first_round()
    assert (copy.left.count, copy.left.names) == (1, ["cache/theirs"])
    assert not (copy.target / "cache" / "theirs").exists()

    (source / "config.toml").write_text("changed", encoding="utf-8")
    (source / "config.toml").chmod(0)
    with pytest.raises(CopyFailed, match=r"config\.toml could not be copied \(Permission denied"):
        copy.second_round()


def test_a_socket_is_left_out(source: Path, start: Callable[..., Copy]) -> None:
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    at = os.open(".", os.O_RDONLY)
    os.chdir(source)  # a socket's own name is short
    try:
        with socket.socket(socket.AF_UNIX) as made:
            made.bind("sock")
    finally:
        os.fchdir(at)
        os.close(at)
    copy = start()
    copy.first_round()
    copy.second_round()
    assert (source / "sock").is_socket() and not os.path.lexists(copy.target / "sock")
    assert copy.changed_since() == []


def test_it_stops_when_asked(source: Path, start: Callable[..., Copy]) -> None:
    asked = [False]

    def told(progress: Progress) -> None:
        asked[0] = True

    with pytest.raises(CopyStopped):
        start(stop=lambda: asked[0], progress=told).first_round()


@pytest.mark.parametrize("which", ["source", "target"])
def test_a_disk_pulled_out_is_never_an_empty_folder(
    source: Path, start: Callable[..., Copy], which: str
) -> None:
    """Read as empty, the second round would delete the whole copy, and the home would be
    switched to it."""
    copy = start()
    copy.first_round()
    before = len(tree(copy.target))
    gone = source if which == "source" else copy.target
    gone.rename(gone.with_name("drawer"))
    with pytest.raises(CopyFailed, match="not connected any more"):
        copy.second_round()
    gone.with_name("drawer").rename(gone)
    assert len(tree(copy.target)) == before
    if which == "source":
        gone.rename(gone.with_name("drawer"))
        gone.mkdir()  # a folder of that name, as a system makes for the next disk
        with pytest.raises(CopyFailed, match="another folder now"):
            copy.second_round()
        assert len(tree(copy.target)) == before
        gone.rmdir()
        gone.with_name("drawer").rename(gone)


def test_a_database_sqlite_cannot_read_is_copied_as_it_is(
    source: Path, start: Callable[..., Copy]
) -> None:
    odd = source / "accounts" / "odd.sqlite"
    odd.write_bytes(home_copy.MAGIC + os.urandom(500))
    (source / "accounts" / "odd.sqlite-wal").write_bytes(b"its log")
    copy = start()
    copy.first_round()
    copy.second_round()
    assert (copy.target / "accounts" / "odd.sqlite").read_bytes() == odd.read_bytes()
    for top in (copy.target, source):
        assert (top / "accounts" / "odd.sqlite-wal").read_bytes() == b"its log", top


def test_a_database_s_writes_in_its_log_come_along(
    source: Path, start: Callable[..., Copy]
) -> None:
    """Held open by a program, a database's newest writes are in its log alone, and its own file
    has neither another size nor another time."""
    writer = sqlite3.connect(source / "rlx.db", isolation_level=None)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    copy = start()
    copy.first_round()
    was = (source / "rlx.db").stat()
    writer.execute("INSERT INTO notes VALUES ('in the log')")
    now = (source / "rlx.db").stat()
    assert (now.st_size, now.st_mtime_ns) == (was.st_size, was.st_mtime_ns), "control"
    copy.second_round()
    assert notes(copy.target / "rlx.db") == ["one", "in the log"]
    assert copy.changed_since() == []

    writer.execute("INSERT INTO notes VALUES ('after')")
    assert copy.changed_since() == [b"rlx.db"]
    assert copy.changed_since(but=frozenset({b"rlx.db"})) == []
    assert copy.bring_over([b"rlx.db"]) == ["rlx.db"]
    assert notes(copy.target / "rlx.db") == ["one", "in the log", "after"]
    writer.close()


def test_a_database_that_stays_locked_is_waited_for_and_not_for_ever(
    source: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(home_copy, "LOCKED_SECONDS", 0.3)
    db = sqlite3.connect(source / "rlx.db", isolation_level=None)
    db.execute("BEGIN IMMEDIATE")
    home_copy.copy_database(source / "rlx.db", tmp_path / "while-held")
    assert notes(tmp_path / "while-held") == ["one"], "the write lock lets a reader in"
    db.execute("ROLLBACK")
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("BEGIN EXCLUSIVE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        home_copy.copy_database(source / "rlx.db", tmp_path / "never")
    db.close()


def test_what_was_written_after_the_last_look_is_found_logins_first(
    source: Path, start: Callable[..., Copy]
) -> None:
    copy = start()
    copy.first_round()
    copy.second_round()
    (source / "a-note").write_text("new", encoding="utf-8")
    (source / "accounts" / "2" / "login.json").write_text('{"token": 9}', encoding="utf-8")
    (source / "cache" / "scratch" / "big").write_bytes(b"small")
    moved = source.with_name("from-before")
    source.rename(moved)
    copy.now_at(moved, copy.target)

    changed = copy.changed_since()
    assert changed == [b"accounts/2/login.json", b"a-note"], "nothing of the cache"
    assert copy.bring_over(changed) == ["accounts/2/login.json", "a-note"]
    login = copy.target / "accounts" / "2" / "login.json"
    assert login.read_text("utf-8") == '{"token": 9}' and login.stat().st_mode & 0o777 == 0o600

    login.write_text('{"token": "newer still"}', encoding="utf-8")
    assert copy.bring_over(changed[:1]) == [], "the home that is used now has the newer one"
    moved.rename(source)


def test_a_hollow_file_stays_hollow(source: Path, start: Callable[..., Copy]) -> None:
    if sys.platform == "win32":
        pytest.skip("a link and POSIX modes")
    with open(source / "cache" / "image", "wb") as image:
        image.truncate(64 << 20)
        image.seek(32 << 20)
        image.write(b"x" * 4096)
    here = (source / "cache" / "image").stat()
    if here.st_blocks * 512 >= here.st_size:
        pytest.skip("this disk keeps no hollow files")
    copy = start()
    copy.first_round()
    there = (copy.target / "cache" / "image").stat()
    assert there.st_size == here.st_size and there.st_blocks * 512 <= 16 << 20
    assert (copy.target / "cache" / "image").read_bytes() == (
        source / "cache" / "image"
    ).read_bytes()


def test_a_link_s_text_is_written_as_the_caller_says(
    source: Path, start: Callable[..., Copy]
) -> None:
    (source / "own").symlink_to(source / "config.toml")
    copy = start(rewrite=lambda text: text.replace(str(source), "/home/me/.rlx"))
    copy.first_round()
    assert os.readlink(copy.target / "own") == "/home/me/.rlx/config.toml"
    assert os.readlink(copy.target / "way") == "accounts/2"


def test_the_speed_of_a_disk_is_tried_and_leaves_nothing(tmp_path: Path) -> None:
    speed = home_copy.speed_of(tmp_path, size=1 << 20, files=10)
    assert speed.bytes_a_second > 0 and speed.files_a_second > 0
    assert home_copy.Speed(100.0, 10.0).seconds_for(1000, 20) == 12.0
    assert list(tmp_path.iterdir()) == []
