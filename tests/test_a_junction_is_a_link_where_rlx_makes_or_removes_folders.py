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
import itertools
import os
import stat
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aisquare.core import cachedir, code_index, ignore, paths, source_revision
from aisquare.core import claude_sharing as sharing
from aisquare.services import home_migration, personas, remote_server, tidy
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
    with _junctions(kind, monkeypatch, (link, target)):
        yield


@contextlib.contextmanager
def _junctions(
    kind: str, monkeypatch: pytest.MonkeyPatch, *made: tuple[Path, Path]
) -> Iterator[None]:
    """A junction at each ``(link, target)`` of ``made``, as :func:`_a_junction` makes one."""
    links = [link for link, _target in made]
    if kind == "a junction":
        for link, target in made:
            _junction(link, target)
            assert getattr(os.lstat(link), "st_reparse_tag", None) == JUNCTION_TAG, "a junction"
        yield
        return
    for link, target in made:
        link.symlink_to(target, target_is_directory=True)
    with _told_as_windows_tells_a_junction(monkeypatch, *links):
        for link in links:
            assert os.path.isdir(link) and not os.path.islink(link), "the premise: a junction"
        yield


def _modes(*paths_: Path) -> dict[Path, int]:
    return {path: stat.S_IMODE(os.stat(path).st_mode) for path in paths_}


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


# --- the persona copy, its staging folder's removal, and the other copies and removals ------


def test_a_persona_copy_never_goes_through_a_junction_nor_counts_one(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_copy_without_links`` leaves every link out and says so (review of #240, finding 15),
    but asked ``is_symlink``, which says a junction is none, and ``copytree`` goes into one on
    purpose: a junction in a persona's folder had what it leads to copied in, a folder that is
    not the persona's. Its budget (``_Budget.of``) counted the same. Each is a link now: left
    out, named, and not counted."""
    origin, outside, staged = tmp_path / "origin", tmp_path / "outside", tmp_path / "staged"
    origin.mkdir()
    (origin / "SKILL.md").write_text("mine", encoding="utf-8")
    outside.mkdir()
    for name in ("secret.txt", "b.txt", "c.txt"):
        (outside / name).write_text("not the persona's", encoding="utf-8")
    monkeypatch.setattr(personas, "COPY_MAX_FILES", 2)

    with _a_junction(kind, origin / "linked", outside, monkeypatch):
        personas._Budget.of(origin)  # SKILL.md alone is counted: under the cap
        skipped = personas._copy_without_links(origin, staged)

    assert skipped == ["linked"]
    assert sorted(entry.name for entry in staged.iterdir()) == ["SKILL.md"]


def test_the_staging_folders_removal_takes_a_junction_and_leaves_where_it_leads(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal of a persona's staging folder on Windows (``_clear_by_path``, run here on
    every OS) walked it with ``os.walk``, which goes into a junction (``islink`` says it is
    none): it made the files where the junction leads writable and deleted them. The junction
    is removed itself now, never gone into, and nothing where it leads is changed; a link to a
    file is removed without its target made writable (off Windows, where one is made here)."""
    top, outside = tmp_path / "staged", tmp_path / "outside"
    (top / "sub").mkdir(parents=True)
    (top / "sub" / "own.txt").write_text("the copy's", encoding="utf-8")
    (outside / "inner").mkdir(parents=True)
    keep = outside / "keep.txt"
    keep.write_text("mine", encoding="utf-8")
    keep.chmod(stat.S_IREAD)
    if sys.platform != "win32":
        (top / "note").symlink_to(keep)
    before = _modes(outside, outside / "inner", keep)
    monkeypatch.setattr(personas, "_BY_DESCRIPTOR", False)  # Windows' way, on every OS
    try:
        with _a_junction(kind, top / "linked", outside, monkeypatch):
            left = personas._clear_away(top)

        assert left == [] and not os.path.lexists(top), "the staging folder is gone"
        assert keep.read_text(encoding="utf-8") == "mine" and (outside / "inner").is_dir()
        assert _modes(outside, outside / "inner", keep) == before, "nothing it led to changed"
    finally:
        keep.chmod(stat.S_IREAD | stat.S_IWRITE)


class _Listed:
    """``os.scandir``'s answer, read whole: used in a ``with`` block, or by ``next``, as
    ``os.walk`` uses it."""

    def __init__(self, entries: list[os.DirEntry[str]]) -> None:
        self._entries = iter(entries)

    def __enter__(self) -> _Listed:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __iter__(self) -> _Listed:
        return self

    def __next__(self) -> os.DirEntry[str]:
        return next(self._entries)

    def close(self) -> None:
        pass


@pytest.mark.parametrize("swapped", ["the folder itself", "the folder it is in", "the copy whole"])
@pytest.mark.parametrize(
    "when", ["before its names are read", "once they are read", "with one of its files gone"]
)
def test_a_folder_swapped_for_a_junction_mid_removal_is_never_gone_through(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str, swapped: str
) -> None:
    """JF3: a folder of the staging copy, looked at and found to be one, then swapped for a
    junction while the removal is at it. Its names are another folder's by then, or name
    another folder's files: the walk deleted what they named where the junction leads. Each
    entry's folder is asked again before the entry goes, so nothing there is touched, and the
    junction itself is removed."""
    top, outside, aside = tmp_path / "staged", tmp_path / "outside", tmp_path / "aside"
    victim = {
        "the folder itself": top / "sub" / "deep",
        "the folder it is in": top / "sub",
        "the copy whole": top,
    }[swapped]
    at = top / "sub" / "deep"  # the folder the removal is at
    theirs = outside / at.relative_to(victim)
    for folder, text in ((at, "the copy's"), (theirs, "mine")):
        folder.mkdir(parents=True)
        for name in ("a.txt", "b.txt", "c.txt"):
            (folder / name).write_text(text, encoding="utf-8")
    (theirs / "theirs.txt").write_text("mine", encoding="utf-8")
    real_scandir, real_listdir, real_unlink = os.scandir, os.listdir, os.unlink
    ends = contextlib.ExitStack()

    def swap() -> None:
        if not aside.exists():
            victim.rename(aside)
            ends.enter_context(_a_junction(kind, victim, outside, monkeypatch))

    def read(real: Callable[[Any], Any]) -> Callable[..., Any]:
        def listing(path: Any = ".") -> Any:
            here = isinstance(path, (str, Path)) and Path(path).name == at.name
            if here and when == "before its names are read":
                swap()
            found = list(real(path))
            if here and when == "once they are read":
                swap()
            return found if real is real_listdir else _Listed(found)

        return listing

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        real_unlink(path, *args, **kwargs)
        if when == "with one of its files gone" and Path(path).parent.name == at.name:
            swap()

    monkeypatch.setattr(personas, "_BY_DESCRIPTOR", False)  # Windows' way, on every OS
    with ends, monkeypatch.context() as patch:
        patch.setattr(os, "scandir", read(real_scandir))
        patch.setattr(os, "listdir", read(real_listdir))
        patch.setattr(os, "unlink", unlink)
        left = personas._clear_away(top)

    assert aside.is_dir(), "the premise: it was swapped"
    kept = {each.name: each.read_text(encoding="utf-8") for each in theirs.iterdir()}
    assert kept == dict.fromkeys(("a.txt", "b.txt", "c.txt", "theirs.txt"), "mine")
    assert left == [] and not os.path.lexists(top), "the junction went, and the copy with it"


def test_a_swap_at_any_point_of_a_removal_costs_one_entry_at_most(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before each call the removal makes in turn, the folder it is in or above is swapped for a
    junction to one with folders of the same names. A call by path cannot be taken back, so the
    one entry it names may go there; swapped before a folder in it was first looked at, that
    folder was taken for the copy's and all it held went."""
    monkeypatch.setattr(personas, "_BY_DESCRIPTOR", False)  # Windows' way, on every OS
    names = ("lstat", "listdir", "chmod", "unlink", "rmdir")
    worst: dict[int, set[str]] = {}
    for at in itertools.count():
        top, outside = tmp_path / str(at) / "staged", tmp_path / str(at) / "outside"
        for folder in (top / "a", outside):
            for inner in (folder / "b" / "c", folder / "d"):
                inner.mkdir(parents=True)
                for where in (inner, inner.parent):
                    (where / "one.txt").write_text("mine", encoding="utf-8")
                    (where / "two.txt").write_text("mine", encoding="utf-8")
        before = {str(found.relative_to(outside)) for found in outside.rglob("*")}
        calls = itertools.count()
        ends = contextlib.ExitStack()

        def counted(
            name: str,
            real: Callable[..., Any],
            *,
            at: int = at,
            top: Path = top,
            outside: Path = outside,
            calls: Iterator[int] = calls,
            ends: contextlib.ExitStack[bool | None] = ends,
        ) -> Callable[..., Any]:
            def call(*args: Any, **kwargs: Any) -> Any:
                if next(calls) != at or not (top / "a").is_dir():
                    return real(*args, **kwargs)
                (top / "a").rename(top.parent / "aside")
                ends.enter_context(_a_junction(kind, top / "a", outside, monkeypatch))
                return getattr(os, name)(*args, **kwargs)

            return call

        with monkeypatch.context() as patch, ends:
            for name in names:
                patch.setattr(os, name, counted(name, getattr(os, name)))
            personas._clear_away(top)
        if next(calls) <= at:
            break
        lost = before - {str(found.relative_to(outside)) for found in outside.rglob("*")}
        if len(lost) > 1:
            worst[at] = lost
    assert at > 40, "the premise: there was a call to swap it before"
    assert worst == {}


@pytest.mark.parametrize("walk", ["index", "ignore", "source", "cache"])
def test_a_walk_that_only_reads_goes_into_no_junction(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, walk: str
) -> None:
    """A workspace links its packages with junctions on Windows, often in a circle: the walks
    that list a checkout, look for repositories in one, fingerprint one and size the cache went
    round it until the path was too long (JF3). A symbolic link was never gone into."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "packages" / "one").mkdir(parents=True)
    (root / "packages" / "one" / "own.txt").write_text("12345", encoding="utf-8")
    (outside / "inner" / ".git").mkdir(parents=True)
    (outside / "theirs.txt").write_text("not counted", encoding="utf-8")
    around, away = root / "packages" / "one" / "all", root / "packages" / "away"

    with _junctions(kind, monkeypatch, (around, root / "packages"), (away, outside)):
        if walk == "index":
            assert code_index._walk_files(root) == ["packages/one/own.txt"]
        elif walk == "ignore":
            assert ignore.nested_repos(root) == []
        elif walk == "source":
            assert sorted(source_revision._walk(root)) == sorted(
                [around, away, root / "packages" / "one" / "own.txt"]
            ), "each junction itself, as a link is, and nothing where it leads"
        else:
            monkeypatch.setattr(paths, "cache_dir", lambda: root)
            assert home_migration.cache_size() == 5


def test_what_is_left_of_a_staging_folder_names_a_junction_never_what_it_leads_to(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the staging folder could not be removed, ``_clear_away`` names what is left. Its
    walk went into a junction left there and named the files where it leads as the copy's.
    The junction is named itself now."""
    top, outside = tmp_path / "staged", tmp_path / "outside"
    top.mkdir()
    outside.mkdir()
    (outside / "theirs.txt").write_text("not the copy's", encoding="utf-8")
    monkeypatch.setattr(personas, "_BY_DESCRIPTOR", False)
    monkeypatch.setattr(personas, "_clear_by_path", lambda _top: None)  # removes nothing

    with _a_junction(kind, top / "linked", outside, monkeypatch):
        left = personas._clear_away(top)

    assert left == [top / "linked"]


def test_a_replaced_persona_that_is_a_junction_goes_as_a_link(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``_discard`` removes the persona a publish replaced: ``unlink`` for a link, ``rmtree``
    else. It asked ``is_symlink``, so a junction went to ``rmtree``, which refuses one: the
    publish failed after its rename and left the junction. It is unlinked now, and what it led
    to stays."""
    retired, outside = tmp_path / ".persona.old-x", tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("theirs", encoding="utf-8")

    with _a_junction(kind, retired, outside, monkeypatch):
        personas._discard(retired)

    assert not os.path.lexists(retired)
    assert (outside / "SKILL.md").read_text(encoding="utf-8") == "theirs"


@pytest.mark.parametrize("where", ["in place of the copy", "inside the copy"])
def test_the_remote_pages_old_copy_goes_never_through_a_junction(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """``_page_copy_removed`` gives the copy's read-only folders write, then ``rmtree``-s it,
    and removes a link as a link (review of #243, round 9, 4/6). It asked ``is_symlink`` and
    walked with ``os.walk``, which see no junction: a junction in place of the copy, or in
    it, had the build it leads to given write, and one in its place was left. Removed as a
    link now, with nothing where it leads changed."""
    outside = tmp_path / "build"
    (outside / "assets").mkdir(parents=True)
    (outside / "index.html").write_text("<html>", encoding="utf-8")
    for folder in (outside / "assets", outside):
        folder.chmod(0o555)
    before = _modes(outside, outside / "assets")
    root = tmp_path / "remote-dist.previous"
    if where == "inside the copy":
        root.mkdir()
        (root / "page.js").write_text("x", encoding="utf-8")
    link = root if where == "in place of the copy" else root / "linked"
    try:
        with _a_junction(kind, link, outside, monkeypatch):
            remote_server._page_copy_removed(root)

        assert not os.path.lexists(root), "the copy, or the link in its place, is gone"
        assert _modes(outside, outside / "assets") == before, "the build is not given write"
        assert (outside / "index.html").read_text(encoding="utf-8") == "<html>"
    finally:
        for folder in (outside, outside / "assets"):
            folder.chmod(0o755)


def test_seeding_the_plain_home_links_a_junction_again_and_copies_none(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A share seeds the plain home with what a slot's own part held (``_seed``), a link as a
    link (``copytree``'s ``symlinks``). ``is_symlink`` says a junction is none and ``copytree``
    goes into one on purpose, so a junction, there or in a folder there, gave the plain home a
    copy of what it leads to. Each is linked again to where it leads now."""
    own, shared = tmp_path / "slot" / "skills", tmp_path / "plain" / "skills"
    (own / "pkg").mkdir(parents=True)
    (own / "pkg" / "SKILL.md").write_text("the slot's", encoding="utf-8")
    shared.mkdir(parents=True)
    first, second = tmp_path / "elsewhere-a", tmp_path / "elsewhere-b"
    for folder in (first, second):
        folder.mkdir()
        (folder / "SKILL.md").write_text("elsewhere", encoding="utf-8")

    with _junctions(kind, monkeypatch, (own / "linked", first), (own / "pkg" / "inner", second)):
        sharing._seed(own, shared)

    for made, leads_to in ((shared / "linked", first), (shared / "pkg" / "inner", second)):
        assert paths.is_link_or_junction(os.lstat(made)), f"{made.name} is a link again"
        assert os.path.samefile(made, leads_to)
    assert (shared / "pkg" / "SKILL.md").read_text(encoding="utf-8") == "the slot's"
