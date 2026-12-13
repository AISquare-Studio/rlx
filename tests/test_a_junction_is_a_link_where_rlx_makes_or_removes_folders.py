"""JF2: on Windows, rlx treats a junction like a link everywhere it makes or removes folders.

A junction's own ``lstat`` is a directory's (``S_ISDIR``) and its listing's
``DirEntry.is_dir(follow_symlinks=False)`` says it is one, so a check of either alone, which a
grep for ``is_symlink``, ``islink`` or ``S_ISLNK`` cannot see, took a junction for a folder of
its own: the walks that judge what a delete takes and keeps went where it leads, judged what
lies there, sized it, and walked a cycle of junctions without end, and the deletes' own gates
let one through. ``paths.is_folder_of_its_own`` and ``paths.lists_a_folder_of_its_own`` are the
checks now.

Every test runs on every platform: a real junction on Windows' legs (``_junction``), and
elsewhere a symbolic link told as Windows tells a junction (its ``lstat`` a folder's with a
mount point's reparse tag, and its listing no symbolic link). This module is not POSIX-only,
so the move's own junction (``home_migration._make_junction``) is rolled back here on Windows.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core import cachedir, paths
from aisquare.services import home_migration, tidy
from tests.test_the_marker_walk_never_asks_the_disk_of_rlx_s_own_home import (
    JUNCTION_TAG,
    ON_WINDOWS,
    _junction,
    _told_as_windows_tells_a_junction,
)

KINDS = [
    pytest.param("a junction", marks=ON_WINDOWS),
    pytest.param(
        "a symbolic link told as Windows tells a junction",
        marks=pytest.mark.skipif(
            sys.platform == "win32",
            reason="a real junction is made there instead; Windows' islink is C code no "
            "stand-in reaches",
        ),
    ),
]
TAG = cachedir.SIGNATURE + b"\n"
MIB = 1 << 20


@pytest.fixture(params=KINDS)
def kind(request: pytest.FixtureRequest) -> str:
    made: str = request.param
    return made


@contextlib.contextmanager
def _a_junction(
    kind: str, link: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """A junction at ``link`` to the folder ``target`` for the ``with`` block: a real one on
    Windows, else a symbolic link told as Windows tells a junction."""
    if kind == "a junction":
        _junction(link, target)
        assert getattr(os.lstat(link), "st_reparse_tag", None) == JUNCTION_TAG, "a junction"
        yield
        return
    link.symlink_to(target, target_is_directory=True)
    with _told_as_windows_tells_a_junction(monkeypatch, link):
        assert os.path.isdir(link) and not os.path.islink(link), "the premise: a junction"
        yield


def test_a_tree_holds_no_repository_a_junction_in_it_leads_to(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cachedir.holds_repository`` (which keeps an ended agent's temp folder and reap's tree)
    and tidy's ``_repositories`` (a session's repositories, each an item to free) walked into a
    junction and found the repository where it leads, as the tree's. A repository a junction
    leads to is none the tree holds, as one a symbolic link leads to is none: removing the
    tree unlinks the junction (``shutil.rmtree``, git) and never goes through it."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    (top / "own").mkdir(parents=True)
    (outside / ".git").mkdir(parents=True)

    with _a_junction(kind, top / "linked", outside, monkeypatch):
        assert not cachedir.holds_repository(top)
        assert tidy._repositories(top) == []


def test_a_junction_to_a_cache_is_no_cache_and_is_never_removed(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A junction to a tagged folder was a cache by ``is_cache_dir`` (its ``lstat`` a folder's),
    a tree holding only it held only caches (``only_caches``: reap's ask), ``cache_dirs``
    walked through it to the caches where it leads, and ``remove_within``, the caches' one
    delete, let it through its gate (``S_ISLNK``). None of them takes it now, and nothing
    where it leads is removed."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    top.mkdir()
    (outside / "sub").mkdir(parents=True)
    for tagged in (outside, outside / "sub"):
        (tagged / cachedir.TAG).write_bytes(TAG)
        (tagged / "built.o").write_text("x", encoding="utf-8")
    link = top / "linked"

    with _a_junction(kind, link, outside, monkeypatch):
        assert not cachedir.is_cache_dir(link) and not cachedir.is_cache(link)
        assert not cachedir.only_caches(top), "a junction is something other than a cache"
        assert cachedir.cache_dirs(top) == []
        with pytest.raises(ValueError, match="is a link"):
            cachedir.remove_within(link, top)

    for tagged in (outside, outside / "sub"):
        assert (tagged / cachedir.TAG).read_bytes() == TAG
        assert (tagged / "built.o").read_text(encoding="utf-8") == "x"


def test_a_tree_holds_no_environment_a_junction_in_it_leads_to(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``holds_environment`` (a live coder's venv, kept from tidy) listed a junction among a
    folder's own and found the environment where it leads."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    (top / "own").mkdir(parents=True)
    outside.mkdir()
    (outside / cachedir.ENVIRONMENT_MARKER).write_text("home = x\n", encoding="utf-8")

    with _a_junction(kind, top / "linked", outside, monkeypatch):
        assert not cachedir.holds_environment(top)


def test_what_a_junction_leads_to_is_neither_sized_nor_dated(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``allocated_bytes`` (the size tidy's limit reads, of a folder and of a junction given it
    whole), tidy's walk of the sessions' folders, and ``newest_mtime`` (how long a folder has
    been quiet before it may go) counted and dated what a junction leads to as the folder's own:
    a junction to a big or busy folder kept one, and a cycle of junctions was walked without
    end. A junction counts as its own entry now, as a symbolic link does."""
    slot, outside = tmp_path / "slot", tmp_path / "outside"
    user = slot / "claude-501"
    (user / "own").mkdir(parents=True)
    outside.mkdir()
    big = outside / "big"
    big.write_bytes(b"x" * (2 * MIB))
    later = time.time() + 10 * 86400
    os.utime(big, (later, later))
    link = user / "linked"

    with _a_junction(kind, link, outside, monkeypatch):
        assert cachedir.allocated_bytes(slot) < MIB
        assert cachedir.allocated_bytes(link) < MIB
        newest = cachedir.newest_mtime(slot)
        assert newest is not None and newest < later
        found, _through = tidy._session_folders([slot])

    assert found == [link], "the junction is an entry of its own, never walked into"


def test_tidys_one_delete_refuses_a_junction_and_its_listing_has_none(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``tidy._remove``, the one delete, refused a link by ``S_ISLNK`` alone, so a junction in
    rlx's folders passed its gate (on Windows straight to ``rmtree``); and ``_subdirs``, whose
    folders are the sessions tidy frees, listed one. Refused as a link now, and not listed."""
    top, outside = tmp_path / "top", tmp_path / "outside"
    (top / "own").mkdir(parents=True)
    outside.mkdir()
    (outside / "keep").write_text("mine", encoding="utf-8")
    link = top / "linked"
    roots = tidy.Roots(temp=frozenset({top.resolve()}))

    with _a_junction(kind, link, outside, monkeypatch):
        assert tidy._subdirs(top) == [top / "own"]
        with pytest.raises(tidy.Refused, match="is a link"):
            tidy._remove(link, roots)

    assert os.path.lexists(link) and (outside / "keep").read_text(encoding="utf-8") == "mine"


def test_a_listing_without_is_junction_tells_one_by_its_reparse_tag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Python 3.11's ``DirEntry`` has no ``is_junction``: on Windows the listing's own
    ``lstat`` carries the reparse tag, which tells one; elsewhere no ``stat`` is asked, as no
    junction is made there. Entries as 3.11 lists them, stand-ins."""

    def listed(*, folder: bool, tag: int) -> Any:
        asked: list[bool] = []

        def stat(*, follow_symlinks: bool = True) -> SimpleNamespace:
            asked.append(follow_symlinks)
            return SimpleNamespace(st_mode=0o040755, st_reparse_tag=tag)

        def is_dir(*, follow_symlinks: bool = True) -> bool:
            return folder

        return SimpleNamespace(is_dir=is_dir, stat=stat, asked=asked)

    junction, folder, file = (
        listed(folder=True, tag=JUNCTION_TAG),
        listed(folder=True, tag=0),
        listed(folder=False, tag=0),
    )
    with monkeypatch.context() as patched:
        patched.setattr(sys, "platform", "win32")
        told = [paths.lists_a_folder_of_its_own(each) for each in (junction, folder, file)]
    assert told == [False, True, False]
    assert junction.asked == [False], "the listing's own lstat, never one that follows"

    with monkeypatch.context() as patched:
        patched.setattr(sys, "platform", "linux")
        assert paths.lists_a_folder_of_its_own(listed(folder=True, tag=JUNCTION_TAG))
        assert not paths.lists_a_folder_of_its_own(listed(folder=False, tag=0))


def test_the_roll_back_removes_the_junction_the_move_left_before_it_said_so(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """JF1's ``_undo_link`` fix, on a real junction (JF2: test_home_migration's "junction"
    param ran on no leg, its module POSIX's). The move's own link step makes the junction at
    ``~/.aisquare`` where Windows makes no symbolic link (``os.symlink`` refused, as without
    Developer Mode: ``_make_junction``); a crash before the journal said so leaves it unsaid,
    and the roll-back tells it by looking. ``is_symlink`` says a junction is none, and left
    it. The whole move is rolled back over a stand-in in test_home_migration."""
    old, new = tmp_path / ".aisquare", tmp_path / ".rlx"
    new.mkdir()
    (new / "kept").write_text("mine", encoding="utf-8")
    journal = home_migration.Journal(
        old_root=str(old),
        new_root=str(new),
        named=False,
        spellings=[str(old)],
        started_at=datetime.now(UTC),
        flipped=True,
    )

    def no_symlink(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.EPERM, "A required privilege is not held by the client")

    with monkeypatch.context() as patched:
        if kind == "a junction":
            patched.setattr(os, "symlink", no_symlink)
        home_migration._link_old_home(journal)
    assert journal.linked, "the premise: the move made its link"
    journal.linked = False  # the crash: made, and not yet written down
    if kind == "a junction":
        assert getattr(os.lstat(old), "st_reparse_tag", None) == JUNCTION_TAG, "the move's own"
        told: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
    else:
        told = _told_as_windows_tells_a_junction(monkeypatch, old)

    with told:
        assert not old.is_symlink(), "the premise: is_symlink says a junction is none"
        home_migration._undo_link(journal)

    assert not os.path.lexists(old), "the move's junction is gone"
    assert (new / "kept").read_text(encoding="utf-8") == "mine", "and what it led to stays"
