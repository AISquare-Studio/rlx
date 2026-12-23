"""SH5: the project-marker walk tells rlx's own home by its path, before anything asks the disk.

``core.workspace.find_project_root`` walks up from a folder looking for a project's marker
(``.git``, ``.hg``, a hand-made ``.aisquare``). From any folder under the user's home with no
marker, it reached the home and ran ``stat`` on ``~/.aisquare`` (rlx's own home before the
move, a link to ``~/.rlx`` after it) and on files in it, and only then saw it was a home, not
a marker. Where a sandbox refused that read, the doctor's code-index row said "not evaluated
(EPERM ~/.aisquare)" (#6723, #6932). Now each ``.aisquare`` the walk meets is first compared,
by its path, with rlx's own homes (``core.paths.own_homes``: the homes ``$RLX_HOME`` and
``$AISQUARE_HOME`` name, ``~/.rlx`` and ``~/.aisquare``; and ``core.paths.account_home``'s,
when ``HOME`` is a scratch folder inside the real one), and one of them is skipped unasked.

Every test runs in a scratch user home of its own, asserted before anything is walked, and
spies on the calls that ask the disk of a path: ``os``'s ``stat``, ``lstat``, ``readlink``,
``scandir``, ``listdir``, ``access`` and ``open`` (``pathlib``'s ``exists``, ``is_dir`` and
``resolve`` go through them), and ``open`` itself (``builtins.open``, ``io.open``: ``pathlib``'s
``open`` and ``read_text``). CPython has no audit event for ``stat``, so a hook cannot see them.
"""

from __future__ import annotations

import builtins
import errno
import io
import ntpath
import os
import posixpath
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from aisquare.core import claude_sharing, paths, workspace
from aisquare.core.workspace import find_project_root, marks_project_root, real_project_root
from aisquare.services import home_migration, lifecycle
from tests.conftest import _DEVELOPERS_HOME

ASKS: tuple[tuple[Any, str], ...] = (
    *((os, name) for name in ("stat", "lstat", "readlink", "scandir", "listdir", "access", "open")),
    (builtins, "open"),
    (io, "open"),
)
"""The calls that ask the disk of a path, which the walk's own and ``pathlib``'s reach: ``os``'s,
and ``open`` (a mutant that opened the home's ``config.toml`` passed every test while the spy
saw ``os``'s alone: the review of #781)."""
OLD_HOME_LAYOUT = ("config.toml", "context.db", "agents.json")
"""What the old home (``~/.aisquare``) holds at its top, which the walk's structural check reads."""


def _scratch(home: Path, tmp_path: Path) -> None:
    """The SCRATCH-HOME ASSERT: ``~`` is this test's own folder, under its ``tmp_path`` and in
    no part of the developer's real home (a comparison of paths, never a read of that home)."""
    assert Path.home() == home, (Path.home(), home)
    assert home.is_relative_to(tmp_path), (home, tmp_path)
    resolved = home.resolve()
    assert _DEVELOPERS_HOME not in (resolved, *resolved.parents), resolved
    assert paths.account_home() not in (None, _DEVELOPERS_HOME), "the account's home is scratch"


def _lay_out(home: Path) -> Path:
    """A home of the old layout at ``home``, as rlx made it before 0.10.2."""
    home.mkdir(parents=True)
    for entry in OLD_HOME_LAYOUT:
        (home / entry).write_text("", encoding="utf-8")
    return home


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:  # Windows without the right to make one
        pytest.skip(f"no symlink here: {exc}")


JUNCTION_TAG = 0xA0000003
"""A junction's reparse tag, ``IO_REPARSE_TAG_MOUNT_POINT`` in ``winnt.h``: spelt here, not
taken from ``core.paths`` or from ``stat`` (which names it on Windows alone)."""
ON_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="only Windows makes a junction")
LINK_KINDS = ("a symbolic link", "a junction")


def _junction(link: Path, target: Path) -> None:
    """A junction at ``link`` to the folder ``target`` (``mklink /J``): what any Windows user
    makes without Developer Mode, and what the move leaves at ``~/.aisquare`` where Windows
    makes no symbolic link. A junction's target is absolute, a relative ``target`` read from
    ``link``'s folder."""
    import _winapi  # type: ignore[import-not-found,unused-ignore]

    create: Callable[[str, str], None] = getattr(_winapi, "CreateJunction")  # noqa: B009
    create(os.path.abspath(link.parent / target), os.fspath(link))


def _link_as(kind: str, link: Path, target: Path) -> None:
    """A link at ``link`` to the folder ``target``, of ``kind`` (:data:`LINK_KINDS`)."""
    if kind == "a junction":
        _junction(link, target)
    else:
        _link(link, target)


@contextmanager
def _told_as_windows_tells_a_junction(
    monkeypatch: pytest.MonkeyPatch, *links: Path
) -> Iterator[None]:
    """Each of ``links``, a symbolic link here, told as Windows tells a junction: its ``lstat``
    a folder's whose reparse tag is a mount point's (:data:`JUNCTION_TAG`), and the folder it
    is in lists it as no symbolic link (``DirEntry.is_symlink``), with that ``lstat`` its own.
    ``os.stat`` that follows no link is that ``lstat`` too, which ``Path.is_symlink`` asks on
    3.12 and 3.13 (a stand-in that missed it let ``is_symlink`` see the symbolic link, so a
    test of rc's ``planned_move`` passed). ``os.readlink`` still reads its text, as Windows'
    reads a junction's. Pins on every OS what only Windows' legs make for real
    (:func:`_junction`)."""
    told = {os.path.normpath(os.path.abspath(link)) for link in links}
    real_lstat, real_stat, real_scandir = os.lstat, os.stat, os.scandir

    def disguised(path: Any) -> bool:
        return not isinstance(path, int) and os.path.normpath(os.path.abspath(path)) in told

    def lstat(path: Any, *args: Any, **kwargs: Any) -> Any:
        found = real_lstat(path, *args, **kwargs)
        if kwargs.get("dir_fd") is None and disguised(path):
            own = {name: getattr(found, name) for name in dir(found) if name.startswith("st_")}
            # The link's own owner, size, times and volume, as a junction's lstat has its own
            # (JF2's walks size and date what they meet): only its kind is a junction's.
            own.update(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=JUNCTION_TAG)
            return SimpleNamespace(**own)
        return found

    def stat_of(path: Any, *args: Any, follow_symlinks: bool = True, **kwargs: Any) -> Any:
        if follow_symlinks:
            return real_stat(path, *args, **kwargs)
        return lstat(path, *args, **kwargs)

    class Listed:
        """A ``DirEntry`` for a junction, as Windows lists one: a folder, by its own ``lstat``
        too, that is no symbolic link (``is_junction``, 3.12 on, says what it is)."""

        def __init__(self, entry: os.DirEntry[str]) -> None:
            self.name, self.path = entry.name, entry.path

        def is_symlink(self) -> bool:
            return False

        def is_junction(self) -> bool:
            return True

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return os.path.isdir(self.path) if follow_symlinks else True

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def stat(self, *, follow_symlinks: bool = True) -> Any:
            return lstat(self.path) if not follow_symlinks else os.stat(self.path)

    class Listing:
        """``os.scandir``'s iterator, each of ``links`` in it a :class:`Listed`: used in a
        ``with`` block, or by ``next`` as ``os.walk`` uses it."""

        def __init__(self, path: Any) -> None:
            self._entries = real_scandir(path)

        def __enter__(self) -> Listing:
            return self

        def __exit__(self, *exc: object) -> None:
            self.close()

        def __iter__(self) -> Listing:
            return self

        def __next__(self) -> Any:
            entry = next(self._entries)
            return Listed(entry) if disguised(entry.path) else entry

        def close(self) -> None:
            self._entries.close()

    def scandir(path: Any = ".") -> Listing:
        return Listing(path)

    assert all(os.path.islink(link) for link in links), "the premise: symbolic links here"
    with monkeypatch.context() as patched:
        patched.setattr(os, "lstat", lstat)
        patched.setattr(os, "stat", stat_of)
        patched.setattr(os, "scandir", scandir)
        yield


@pytest.fixture
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A scratch user home, ``HOME`` (and ``USERPROFILE``) naming it and the account's home
    another scratch folder; no home named by a variable unless a test names one."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE") if os.name == "nt" else ("HOME",):
        monkeypatch.setenv(name, str(home))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, "account_home", lambda: tmp_path / "account", raising=False)
    _scratch(home, tmp_path)
    return home


@contextmanager
def _asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Path]]:
    """Every path the code in the block asks the disk of, as it asked (:data:`ASKS`)."""
    asked: list[Path] = []

    def spying(real: Callable[..., Any]) -> Callable[..., Any]:
        def spy(*args: Any, **kwargs: Any) -> Any:
            path = args[0] if args else kwargs.get("path", kwargs.get("file", "."))
            if not isinstance(path, int):
                asked.append(Path(os.fsdecode(path)))
            return real(*args, **kwargs)

        return spy

    with monkeypatch.context() as patched:
        for module, name in ASKS:
            patched.setattr(module, name, spying(getattr(module, name)))
        yield asked


def _plain(path: Path) -> Path:
    """``path`` without Windows' ``\\\\?\\`` before a drive: ``\\\\?\\C:\\x`` is ``C:\\x`` to the
    kernel, and ``os.path.realpath`` keeps the prefix it is given, so an ask spelt with it is
    seen here for the place it names. Spelt independently of ``paths._as_spelt``, which a
    test of it must not lean on."""
    text = os.fspath(path)
    if os.name == "nt" and text.startswith("\\\\?\\") and text[5:6] == ":":
        return Path(text[4:])
    return path


@contextmanager
def _refused(monkeypatch: pytest.MonkeyPatch, *roots: Path) -> Iterator[None]:
    """A sandbox's deny of everything at or under ``roots``: each ask is ``EPERM``."""
    denied = {*roots, *(root.resolve() for root in roots)}

    def refusing(real: Callable[..., Any]) -> Callable[..., Any]:
        def refuse(*args: Any, **kwargs: Any) -> Any:
            path = args[0] if args else kwargs.get("path", kwargs.get("file", "."))
            if not isinstance(path, int):
                asked = _plain(Path(os.fsdecode(path)))
                if any(root == asked or root in asked.parents for root in denied):
                    raise PermissionError(errno.EPERM, os.strerror(errno.EPERM), str(asked))
            return real(*args, **kwargs)

        return refuse

    with monkeypatch.context() as patched:
        for module, name in ASKS:
            patched.setattr(module, name, refusing(getattr(module, name)))
        yield


def _of(asked: list[Path], *roots: Path) -> list[Path]:
    """What of ``asked`` is one of ``roots`` or under it, as spelt or resolved."""
    within = {*roots, *(root.resolve() for root in roots)}
    return [
        path
        for path in asked
        if any(r == _plain(path) or r in _plain(path).parents for r in within)
    ]


def _walks(start: Path) -> dict[str, Any]:
    """Each way the walk is asked of ``start``: its root, its real root, and whether the home
    marks one (``serve --stdio``'s guard asks that of ``$HOME``)."""
    return {
        "find_project_root": find_project_root(start),
        "real_project_root": real_project_root(start),
        "marks_project_root(~)": marks_project_root(Path.home()),
    }


# --- the skip: rlx's own home, never asked ------------------------------------------------------


@pytest.mark.parametrize("move", ["before the move", "after the move"])
def test_from_a_folder_under_the_home_with_no_marker_the_walk_never_asks_of_rlx_s_home(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, move: str
) -> None:
    """From ``~/notes/2026``, with no marker on the way up, the walk passes ``~`` and never asks
    of ``~/.aisquare`` or anything in it: rlx's home before the move, and a link to ``~/.rlx``
    after it (#6723, #6932). It answers as before: no root but the start, and ``~`` is no
    project's."""
    if move == "before the move":
        _lay_out(user_home / ".aisquare")
    else:
        _lay_out(user_home / ".rlx")
        (user_home / ".rlx" / "rlx.db").write_text("", encoding="utf-8")
        _link(user_home / ".aisquare", user_home / ".rlx")
    start = user_home / "notes" / "2026"
    start.mkdir(parents=True)

    with _asked(monkeypatch) as asked:
        found = _walks(start)

    assert found == {
        "find_project_root": start.resolve(),
        "real_project_root": None,
        "marks_project_root(~)": False,
    }
    assert _of(asked, user_home / ".aisquare", user_home / ".rlx") == []
    assert _of(asked, start), "the spy saw the walk's own asks"


@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR])
@pytest.mark.parametrize("spelt", ["as it is", "through a link to its folder"])
def test_a_home_a_variable_names_elsewhere_is_skipped_by_its_path(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, spelt: str
) -> None:
    """``$RLX_HOME`` (or ``$AISQUARE_HOME``) naming a ``.aisquare`` outside the user's home: a
    walk from a folder beside it never asks of it, whether the variable spells it as the walk
    meets it or through a link to the folder it is in (compared once that folder is resolved,
    never the home)."""
    elsewhere = tmp_path / "srv"
    home = _lay_out(elsewhere / ".aisquare")
    named = home
    if spelt != "as it is":
        _link(tmp_path / "srv-link", elsewhere)
        named = tmp_path / "srv-link" / ".aisquare"
    monkeypatch.setenv(variable, str(named))
    start = elsewhere / "jobs"
    start.mkdir()

    with _asked(monkeypatch) as asked:
        found = find_project_root(start)
        real = real_project_root(start)

    assert (found, real) == (start.resolve(), None)
    assert _of(asked, home) == []


def test_the_account_s_own_home_is_skipped_when_home_is_a_scratch_folder_inside_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6932's sandbox: ``HOME`` is a scratch folder inside the account's real home
    (``~/rlx-try/scratch-home``), and the doctor ran from it. Its walk went up past ``HOME``
    to the account's own ``.aisquare``, which no ``HOME``-relative path names. The account's
    home, as the system names it (``core.paths.account_home``), is rlx's too: never asked."""
    account = tmp_path / "account"
    _lay_out(account / ".aisquare")
    home = account / "rlx-try" / "scratch-home"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    if os.name == "nt":
        monkeypatch.setenv("USERPROFILE", str(home))
    for name in (paths.RLX_HOME_ENV, paths.HOME_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, "account_home", lambda: account, raising=False)
    _scratch(home, tmp_path)

    with _asked(monkeypatch) as asked:
        found = find_project_root(home)

    assert found == home.resolve()
    assert _of(asked, account / ".aisquare") == []


@pytest.mark.parametrize(
    ("fold", "unasked"),
    [
        pytest.param(ntpath.normcase, True, id="windows-folds-case"),
        pytest.param(
            posixpath.normcase,
            None,
            id="posix-as-the-volume-folds",
            marks=pytest.mark.skipif(
                os.name == "nt", reason="Windows resolves a folder to its case on disk"
            ),
        ),
    ],
)
def test_the_home_s_spelling_is_compared_as_the_platform_compares_paths(
    user_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fold: Callable[[str], str],
    unasked: bool | None,
) -> None:
    """Acceptance 3: ``HOME`` spelt in another case than the folder the walk is in. Where the
    platform folds case (Windows' ``normcase``) that is the home, skipped unasked. Elsewhere
    it is the home where the VOLUME folds case (SH5b, NIT 4 of SH5's review: macOS's do by
    default, and ``normcase`` folds on Windows alone): ``~/FOLKS`` and ``~/Folks`` are one
    folder by a ``stat`` of each, never of the home, so it is skipped unasked as well. On a
    volume that keeps case (Linux's) ``~/FOLKS`` is another folder, and the home is told by
    what is in it, as before SH5. Either way the walk answers the same."""
    real = tmp_path / "Folks"
    _lay_out(real / ".aisquare")
    start = real / "notes"
    start.mkdir()
    if unasked is None:
        unasked = (tmp_path / "FOLKS").exists()  # the scratch folder by another case: it folds
    monkeypatch.setenv("HOME", str(tmp_path / "FOLKS"))
    if os.name == "nt":
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "FOLKS"))
    _scratch(tmp_path / "FOLKS", tmp_path)
    monkeypatch.setattr(
        workspace, "_case_as_compared", fold, raising=False
    )  # rc compares no spelling

    with _asked(monkeypatch) as asked:
        found = find_project_root(start)

    assert found == start.resolve()
    assert (_of(asked, real / ".aisquare") == []) is unasked


# --- the rest answers as before -----------------------------------------------------------------


def test_a_project_s_own_marker_under_the_home_is_still_found_with_rlx_s_home_unasked(
    user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hand-made ``~/code/app/.aisquare`` is a project's marker, found from ``app/src``. The
    walk stops there and asks nothing of rlx's home on the way: it no longer asks the home's
    path of the disk to tell a marker from it (``paths.aisquare_home``)."""
    _lay_out(user_home / ".aisquare")
    app = user_home / "code" / "app"
    (app / ".aisquare").mkdir(parents=True)
    (app / "src").mkdir()

    with _asked(monkeypatch) as asked:
        found = find_project_root(app / "src")
        real = real_project_root(app / "src")

    assert found == real == app.resolve()
    assert _of(asked, user_home / ".aisquare", user_home / ".rlx") == []


@pytest.mark.parametrize("above", [".aisquare", ".git"])
def test_a_marker_above_the_home_is_still_found_past_it(
    user_home: Path, tmp_path: Path, above: str
) -> None:
    """The walk goes on past rlx's home to a project's marker above ``~`` (a home inside a
    checkout, or a hand-made marker), as it did."""
    _lay_out(user_home / ".aisquare")
    (tmp_path / above).mkdir()
    start = user_home / "notes"
    start.mkdir()

    assert find_project_root(start) == tmp_path.resolve()


def test_a_folder_laid_out_as_a_home_elsewhere_is_still_no_project_s_marker(
    user_home: Path, tmp_path: Path
) -> None:
    """A ``.aisquare`` that is none of rlx's own by its path but laid out as a home (another
    rlx's, a copy) is asked of, as before, and is still no project's marker."""
    other = _lay_out(tmp_path / "copy" / ".aisquare")
    start = other.parent / "inside"
    start.mkdir()

    assert find_project_root(start) == start.resolve()
    assert marks_project_root(other.parent) is False


def test_with_no_home_and_no_account_entry_the_walk_answers_as_before(
    user_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No ``HOME`` and no entry for the account in the user database: ``Path.home`` raises, and
    the walk raised with it, where rc answered the start (the review of #781). The pair under
    ``HOME`` is left out of rlx's own homes, and the walk answers as it did."""
    start = user_home / "notes" / "2026"
    start.mkdir(parents=True)
    for name in ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"):
        monkeypatch.delenv(name, raising=False)
    if os.name != "nt":
        import pwd

        def no_entry(uid: int) -> Any:
            raise KeyError(f"getpwuid(): uid not found: {uid}")

        monkeypatch.setattr(pwd, "getpwuid", no_entry)
    monkeypatch.setattr(paths, "account_home", lambda: None, raising=False)
    with pytest.raises(RuntimeError):
        Path.home()  # the premise: no home to be found

    assert find_project_root(start) == start.resolve()
    assert real_project_root(start) is None
    assert marks_project_root(user_home) is False


# --- the doctor's code-index row ----------------------------------------------------------------


@pytest.mark.parametrize("whose", ["HOME's", "the account's"])
def test_the_doctor_s_code_index_row_from_under_the_home_never_reads_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, whose: str
) -> None:
    """Acceptance 2 (#6932): a sandbox refuses every read of the user's ``.aisquare``, and the
    doctor runs from a folder under the home with no marker. Its code-index row said "not
    evaluated (EPERM ~/.aisquare)": the walk asked of the home. Now it is the project's row
    (no index yet), whichever home holds the ``.aisquare``: ``HOME``'s own, or the account's,
    ``HOME`` a scratch folder inside it."""
    from aisquare.services import diagnostics

    account = tmp_path / "account"
    home = account if whose == "HOME's" else account / "rlx-try" / "scratch-home"
    old = _lay_out(account / ".aisquare")
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    if os.name == "nt":
        monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv(paths.RLX_HOME_ENV, raising=False)
    monkeypatch.setattr(paths, "account_home", lambda: account, raising=False)
    _scratch(home, tmp_path)
    assert paths.aisquare_home().is_relative_to(tmp_path) and old != paths.aisquare_home()
    paths.ensure_home()
    start = home / "notes"
    start.mkdir()

    with _refused(monkeypatch, old):
        row = diagnostics._check_code_index(start)

    assert row.status.value == "ok"
    assert not row.detail.startswith("not evaluated"), row.detail
    assert row.detail.startswith("none yet"), row.detail


# --- SH5b: a home reached through a link, spelt in another case, and the walks beside it ------

ENTRY_ONLY = frozenset({"lstat", "readlink"})
"""The asks that touch the entry they name alone, never what a link there leads to."""


@contextmanager
def _asked_how(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, Path]]]:
    """Every path the code in the block asks the disk of (:data:`ASKS`), with how: the call's
    name, ``lstat`` for a ``stat`` that follows no link (``pathlib``'s ``lstat``)."""
    asked: list[tuple[str, Path]] = []

    def spying(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def spy(*args: Any, **kwargs: Any) -> Any:
            path = args[0] if args else kwargs.get("path", kwargs.get("file", "."))
            if not isinstance(path, int):
                how = "lstat" if kwargs.get("follow_symlinks") is False else name
                asked.append((how, Path(os.fsdecode(path))))
            return real(*args, **kwargs)

        return spy

    with monkeypatch.context() as patched:
        for module, name in ASKS:
            patched.setattr(module, name, spying(name, getattr(module, name)))
        yield asked


def _reached(asked: list[tuple[str, Path]], *roots: Path) -> list[tuple[str, Path]]:
    """What of ``asked`` reached one of ``roots`` or a path under it, as the kernel would see
    it: for an ask that follows no link (:data:`ENTRY_ONLY`), the entry itself, its folder
    resolved; for any other, where the path leads once every link on it is followed (a
    ``stat`` of a link to the home is a read of the home). Each root as spelt, its folder
    resolved, and resolved."""
    within = set()
    for root in roots:
        within |= {root, Path(os.path.realpath(root.parent)) / root.name, root.resolve()}
    hits = []
    for how, path in asked:
        plain = _plain(path)
        if how in ENTRY_ONLY:
            reached = Path(os.path.realpath(plain.parent)) / plain.name
        else:
            reached = Path(os.path.realpath(plain))
        if any(root == reached or root in reached.parents for root in within):
            hits.append((how, path))
    return hits


@pytest.mark.parametrize(
    "spelt",
    [
        "relative, as a repository commits it",
        "absolute",
        pytest.param("a junction", marks=ON_WINDOWS),
        "a symbolic link told as Windows tells a junction",
    ],
)
def test_a_project_s_aisquare_that_links_to_rlx_s_home_is_told_by_its_text(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, spelt: str
) -> None:
    """NIT 3 of SH5's review (S7): a repository that commits its ``.aisquare`` as a link to
    ``../.aisquare``, rlx's home beside it, walked from inside. ``os.stat`` followed the link
    into the home and ``resolve`` read it again, where a sandbox's refusal of the home
    raises. The link's own text names the home: it is skipped with only the link asked
    (``lstat``, ``readlink``), and the walk answers as before. A Windows junction is such a
    link too, which ``S_ISLNK`` says is none (JF1): made for real on Windows, and told so on
    every OS (:func:`_told_as_windows_tells_a_junction`)."""
    home = _lay_out(user_home / ".aisquare")
    app = user_home / "app"
    (app / "src").mkdir(parents=True)
    if spelt == "a junction":
        _junction(app / ".aisquare", home)
    else:
        _link(app / ".aisquare", Path("..", ".aisquare") if spelt.startswith("relative") else home)
    told = (app / ".aisquare",) if spelt.endswith("tells a junction") else ()

    with _told_as_windows_tells_a_junction(monkeypatch, *told), _asked_how(monkeypatch) as asked:
        found = _walks(app / "src")

    assert found == {
        "find_project_root": (app / "src").resolve(),
        "real_project_root": None,
        "marks_project_root(~)": False,
    }
    assert _reached(asked, home) == []
    assert ("lstat", app.resolve() / ".aisquare") in asked, "the link itself is asked"


@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR])
@pytest.mark.parametrize("links", ["one link", "a link to a link"])
def test_a_home_a_variable_names_through_a_link_of_another_name_is_skipped_unasked(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, links: str
) -> None:
    """NIT 3 of SH5's review (S12): ``$RLX_HOME`` (or ``$AISQUARE_HOME``) names a link of
    another name, ``~/lh`` to ``/srv/.aisquare``. No spelling matched the ``.aisquare`` the
    walk meets from ``/srv/jobs``, and it asked that home four times. The variable's path is
    told a link by the folder it is in (its listing, never a ``stat`` of it), its text read,
    and so each link after it: the home it leads to is skipped unasked."""
    home = _lay_out(tmp_path / "srv" / ".aisquare")
    start = tmp_path / "srv" / "jobs"
    start.mkdir()
    named = user_home / "lh"
    if links == "one link":
        _link(named, Path("..", "srv", ".aisquare"))
    else:
        _link(user_home / "lh2", home)
        _link(named, Path("lh2"))
    monkeypatch.setenv(variable, str(named))

    with _asked_how(monkeypatch) as asked:
        found = find_project_root(start)
        real = real_project_root(start)

    assert (found, real) == (start.resolve(), None)
    assert _reached(asked, home) == []


def test_a_variable_naming_a_loop_of_links_ends_and_the_walk_answers_as_before(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``$RLX_HOME`` naming one of two links that lead to each other: the hops end (as many as
    the kernel follows), and the walk answers as it did."""
    _link(user_home / "a", user_home / "b")
    _link(user_home / "b", user_home / "a")
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(user_home / "a"))
    start = user_home / "notes"
    start.mkdir()

    assert find_project_root(start) == start.resolve()
    assert len(paths.LinkReader().where_it_links(user_home / "a")) == paths._LINK_HOPS


@pytest.mark.parametrize(
    ("platform", "text", "spelt"),
    [
        pytest.param("win32", "\\\\?\\C:\\srv\\.aisquare", "C:\\srv\\.aisquare", id="a drive"),
        pytest.param(
            "win32",
            "\\\\?\\UNC\\host\\share\\.aisquare",
            "\\\\host\\share\\.aisquare",
            id="a share",
        ),
        pytest.param("win32", "..\\srv\\.aisquare", "..\\srv\\.aisquare", id="relative"),
        pytest.param("win32", "C:\\srv\\.aisquare", "C:\\srv\\.aisquare", id="no prefix"),
        pytest.param(
            "win32",
            "\\\\?\\Volume{0b1c2d3e-0000-0000-0000-100000000000}\\srv",
            "\\\\?\\Volume{0b1c2d3e-0000-0000-0000-100000000000}\\srv",
            id="a volume, no drive",
        ),
        pytest.param("darwin", "\\\\?\\C:\\srv", "\\\\?\\C:\\srv", id="a POSIX link's own text"),
        pytest.param(
            "win32",
            "\\\\?\\C:\\Users\\me.name\\.aisquare",
            "C:\\Users\\me.name\\.aisquare",
            id="a dotted name",
        ),
        pytest.param(
            "win32",
            "\\\\?\\C:\\Users\\me\\.aisquare\\",
            "C:\\Users\\me\\.aisquare\\",
            id="a trailing separator",
        ),
        pytest.param(
            "win32",
            "\\\\?\\UNC\\host\\share\\me.name\\.aisquare",
            "\\\\host\\share\\me.name\\.aisquare",
            id="a share's dotted name",
        ),
    ],
)
def test_a_link_s_text_is_spelt_as_the_path_it_names_is_elsewhere(
    monkeypatch: pytest.MonkeyPatch, platform: str, text: str, spelt: str
) -> None:
    """Windows' ``os.readlink`` reads an absolute link's substitute name, ``\\\\?\\C:\\srv``
    for ``C:\\srv``. Spelt so, the home a link led to was no home by its spelling: on
    integration-5's Windows shards the walk asked ``/srv/.aisquare`` through a link to a link
    and through a project's absolute ``.aisquare`` link, and the old-default check missed a
    link to ``~/.aisquare``. The prefix goes where it stands before a drive or a share, and
    nowhere else."""
    monkeypatch.setattr(sys, "platform", platform)

    assert paths._as_spelt(text) == spelt


def _as_windows_reads(text: str) -> str:
    r"""``text`` as Windows compares it with a home (``workspace._spelling``: ``abspath``, then
    ``normpath`` and ``normcase``). There ``abspath`` is Win32's ``GetFullPathNameW``, by
    Microsoft's "File path formats on Windows systems" (its normalization): ``/`` is a
    separator, a doubled one is one, ``.`` and ``..`` are walked, a segment ending in a single
    dot loses it, and, where the path does not end in a separator, the last segment loses its
    trailing dots and spaces. A ``\\?\`` text it leaves as spelt, and Python's ``normpath``
    keeps its prefix."""
    if not text.startswith("\\\\?\\"):
        in_a_separator = text.endswith(("\\", "/"))
        drive, rest = ntpath.splitdrive(ntpath.normpath(text))
        segments = [
            s[:-1] if s.endswith(".") and not s.endswith("..") else s for s in rest.split("\\")
        ]
        if not in_a_separator:
            segments[-1] = segments[-1].rstrip(". ")
        text = drive + "\\".join(segments)
    return ntpath.normcase(ntpath.normpath(text))


@pytest.mark.parametrize(
    ("text", "read"),
    [
        pytest.param("C:\\Users\\me.\\x", "c:\\users\\me\\x", id="a segment's one dot"),
        pytest.param("C:\\Users\\me..\\x", "c:\\users\\me..\\x", id="a middle segment's two dots"),
        pytest.param("C:\\Users\\me \\x", "c:\\users\\me \\x", id="a middle segment's space"),
        pytest.param("C:\\x\\y. . ", "c:\\x\\y", id="the last's dots and spaces"),
        pytest.param("C:\\x\\y \\", "c:\\x\\y ", id="a space before a trailing separator"),
        pytest.param("C:\\x\\y..\\", "c:\\x\\y..", id="two dots before a trailing separator"),
        pytest.param("C:/x//y/./z/../w", "c:\\x\\y\\w", id="slashes, doubles, . and .."),
        pytest.param("\\\\?\\C:\\x\\y.", "\\\\?\\c:\\x\\y.", id="a long path as spelt"),
    ],
)
def test_the_windows_reading_the_tests_compare_by_is_microsoft_s(text: str, read: str) -> None:
    r"""The tests' model of how Windows reads a path (:func:`_as_windows_reads`) holds to
    Microsoft's rules: it once trimmed the last segment's dots and spaces where the path ends
    in a separator, which Win32 keeps (#837's tester, seq 8431, NIT 1)."""
    assert _as_windows_reads(text) == read


DRIVE_HOME = "C:\\Users\\me\\.aisquare"
SHARE_HOME = "\\\\host\\share\\.aisquare"


@pytest.mark.parametrize(
    ("text", "home"),
    [
        pytest.param("\\\\?\\C:\\x\\..\\Users\\me\\.aisquare", DRIVE_HOME, id="a .. segment"),
        pytest.param("\\\\?\\C:\\Users\\.\\me\\.aisquare", DRIVE_HOME, id="a . segment"),
        pytest.param("\\\\?\\C:\\Users\\me.\\.aisquare", DRIVE_HOME, id="a folder ending in a dot"),
        pytest.param("\\\\?\\C:\\Users\\me\\.aisquare.", DRIVE_HOME, id="the name ending in a dot"),
        pytest.param(
            "\\\\?\\C:\\Users\\me\\.aisquare ", DRIVE_HOME, id="the name ending in a space"
        ),
        pytest.param("\\\\?\\C:\\Users\\\\me\\.aisquare", DRIVE_HOME, id="a doubled separator"),
        pytest.param("\\\\?\\C:/Users/me/.aisquare", DRIVE_HOME, id="slashes"),
        pytest.param(
            "\\\\?\\UNC\\host\\share\\x\\..\\.aisquare", SHARE_HOME, id="a share's .. segment"
        ),
        pytest.param(
            "\\\\?\\UNC\\host\\share\\.aisquare.", SHARE_HOME, id="a share's name ending in a dot"
        ),
    ],
)
def test_a_long_path_win32_would_read_otherwise_is_never_spelt_as_the_home(
    monkeypatch: pytest.MonkeyPatch, text: str, home: str
) -> None:
    r"""Under ``\\?\`` a path's segments are taken as spelt: ``\\?\C:\x\..\Users\me\.aisquare``
    names a folder ``..`` under ``C:\x``, which no file system holds, and
    ``\\?\C:\Users\me.\.aisquare`` a folder ``me.``. Without the prefix Win32 reads each as
    the home (``..`` walked, the dot dropped), so SH5b's strip spelt a link to nowhere as rlx's
    home: a hop left unread, or the doctor's old-default check saying True (#818's Windows
    review, n1). Such a text keeps its prefix, and never reads as the home, compared as
    Windows compares paths."""
    monkeypatch.setattr(sys, "platform", "win32")
    unc = "\\\\?\\UNC\\"
    stripped = "\\\\" + text[len(unc) :] if text.startswith(unc) else text[len("\\\\?\\") :]
    assert _as_windows_reads(stripped) == _as_windows_reads(home), "the premise: stripped, the home"

    spelt = paths._as_spelt(text)

    assert spelt == text
    assert _as_windows_reads(spelt) != _as_windows_reads(home)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("\\\\?\\C:\\x\\..\\Users\\me\\.aisquare", id="a .. segment"),
        pytest.param("\\\\?\\C:\\Users\\.\\me\\.aisquare", id="a . segment"),
        pytest.param("\\\\?\\C:\\Users\\\\me\\.aisquare", id="a doubled separator"),
        pytest.param("\\\\?\\C:/Users/me/.aisquare", id="slashes"),
        pytest.param("\\\\?\\UNC\\host\\share\\x\\..\\.aisquare", id="a share's .. segment"),
    ],
)
def test_a_long_path_link_that_names_no_place_leads_nowhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    r"""No NTFS name is ``.``, ``..`` or empty or holds a ``/``, and ``\\?\`` takes each as
    spelt, so such a link names no place: :meth:`paths.LinkReader.leads_to` says so
    (``None``), as for a text ending in no name, and the walk ends at the link. Followed,
    ``pathlib`` and ``os.path.realpath`` folded what ``\\?\`` keeps and spelt the hop as the
    home's own path with ``\\?\`` before it, which no home's spelling is, so the walk and the
    doctor's old-default check read on past it, into the account's ``.aisquare`` (#837's
    tester, seq 8431, MINOR 1: ``_as_spelt`` kept the text, and its caller undid it)."""
    _link(tmp_path / "lh", tmp_path / "elsewhere")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "readlink", lambda path: text)
    reader = paths.LinkReader()
    assert reader.is_a_link(tmp_path / "lh"), "the premise: a link, listed so"

    assert reader.leads_to(tmp_path / "lh") is None
    assert reader.where_it_links(tmp_path / "lh") == ()


@pytest.mark.parametrize(
    ("platform", "text"),
    [
        pytest.param("win32", "\\\\?\\C:\\Users\\me.\\.aisquare", id="a folder ending in a dot"),
        pytest.param("win32", "\\\\?\\C:\\Users\\me\\.aisquare.", id="the name ending in a dot"),
        pytest.param("win32", "\\\\?\\C:\\Users\\me\\.aisquare ", id="the name ending in a space"),
        pytest.param(
            "win32", "\\\\?\\UNC\\host\\share\\.aisquare.", id="a share's name ending in a dot"
        ),
        pytest.param("win32", "\\\\?\\C:\\Users\\me\\.aisquare", id="a drive"),
        pytest.param("darwin", "\\\\?\\C:\\x\\..\\Users", id="a POSIX link's own text"),
    ],
)
def test_a_link_to_a_name_win32_spells_otherwise_is_still_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str, text: str
) -> None:
    r"""An NTFS name may end in a dot or a space (one made through ``\\?\``), so a link to such
    a name may lead somewhere: it is followed, one hop, and its name is kept as spelt
    (``normpath`` and ``realpath`` trim neither), so it never reads as the home (the test
    above :func:`test_a_long_path_link_that_names_no_place_leads_nowhere` reads them so by
    ``_as_windows_reads``). Only what names no place leads nowhere. On any other platform a
    link's text is its own, ``\\?\`` and ``..`` and all. Nothing is resolved here
    (``LinkReader.resolved`` stands in), so no disk is asked."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os, "readlink", lambda path: text)
    monkeypatch.setattr(paths.LinkReader, "resolved", lambda self, folder: folder)

    assert paths.LinkReader().leads_to(tmp_path / "lh") is not None


def test_a_link_is_followed_by_its_text_as_spelt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """:meth:`paths.LinkReader.leads_to` reads every link's text through
    :func:`paths._as_spelt`, so a Windows link's absolute text names the place as its path is
    spelt anywhere else (the test above has what it takes off)."""
    (tmp_path / "srv").mkdir()
    _link(tmp_path / "lh", tmp_path / "elsewhere")
    seen: list[str] = []

    def spelt(text: str) -> str:
        seen.append(text)
        return os.fspath(tmp_path / "srv" / ".aisquare")

    monkeypatch.setattr(paths, "_as_spelt", spelt)

    hop = paths.LinkReader().leads_to(tmp_path / "lh")

    assert seen == [os.readlink(tmp_path / "lh")]
    assert hop == (tmp_path / "srv").resolve() / ".aisquare"


def test_a_project_s_aisquare_that_links_elsewhere_is_its_marker_as_before(
    user_home: Path, tmp_path: Path
) -> None:
    """A ``.aisquare`` link to a folder that is no home (a shared rules folder) still marks the
    project, and one that leads nowhere does not: told as before, by asking it."""
    rules = tmp_path / "shared" / "rules"
    rules.mkdir(parents=True)
    app, gone = user_home / "app", user_home / "gone"
    for project, target in ((app, rules), (gone, tmp_path / "nowhere")):
        (project / "src").mkdir(parents=True)
        _link(project / ".aisquare", target)

    assert find_project_root(app / "src") == app.resolve()
    assert find_project_root(gone / "src") == (gone / "src").resolve()


@pytest.mark.parametrize("volume", ["folds case", "keeps case"])
def test_a_home_a_variable_names_in_another_case_is_skipped_where_the_volume_folds_it(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, volume: str
) -> None:
    """NIT 4 of SH5's review: case is folded where the VOLUME folds it, never by the platform's
    name. ``$RLX_HOME`` spelt ``/srv/.AISQUARE`` is the ``.aisquare`` the walk meets in
    ``/srv`` where that folder's volume folds case (macOS's ``pathconf``, asked of ``/srv``),
    skipped unasked; where it keeps case it is another entry, and the walk asks the
    ``.aisquare`` it meets, as before. On Windows the two spellings are compared by
    ``os.path.normcase`` (``workspace._case_as_compared``), which folds case before any volume
    is asked, as rc did: there it is skipped unasked whatever the volume says."""
    home = _lay_out(tmp_path / "srv" / ".aisquare")
    start = tmp_path / "srv" / "jobs"
    start.mkdir()
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(tmp_path / "srv" / ".AISQUARE"))
    monkeypatch.setattr(
        paths, "folds_case", lambda folder: volume == "folds case", raising=False
    )  # rc asks no volume

    with _asked(monkeypatch) as asked:
        found = find_project_root(start)

    assert found == start.resolve()
    assert (_of(asked, home) == []) is (volume == "folds case" or os.name == "nt")


@pytest.mark.parametrize("volume", ["as it is", "a case-sensitive macOS volume"])
def test_whether_a_volume_folds_case_is_asked_of_the_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, volume: str
) -> None:
    """:func:`paths.folds_case` says what the volume does: ``Folks`` found as ``FOLKS`` there
    (macOS's volumes by default, Windows'), or not (Linux's); and on macOS it is the volume's
    answer, not the platform's: one formatted case-sensitive (its ``pathconf`` says so) does
    not fold."""
    (tmp_path / "Folks").mkdir()
    folds = (tmp_path / "FOLKS").exists()
    if volume != "as it is":
        if sys.platform != "darwin":
            pytest.skip("macOS's pathconf alone is asked")
        real = os.pathconf
        monkeypatch.setattr(
            os, "pathconf", lambda path, name: 1 if name == 11 else real(path, name)
        )
        folds = False

    assert paths.folds_case(tmp_path) is folds


@pytest.mark.parametrize("named", ["~/.aisquare itself", "a link to ~/.aisquare"])
def test_a_variable_naming_rlx_s_default_home_after_the_move_leaves_its_link_unread(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    """A shell that keeps ``AISQUARE_HOME=~/.aisquare`` after the move, or names a link to it:
    ``~/.aisquare`` is a link to ``~/.rlx``. The walk follows the links a variable names
    (SH5b) but never reads the one at ``HOME``'s ``.aisquare`` or ``.rlx`` (a sandbox that
    refuses rlx's home refuses it too), and answers as before with neither asked."""
    _lay_out(user_home / ".rlx")
    _link(user_home / ".aisquare", user_home / ".rlx")
    value = user_home / ".aisquare"
    if named != "~/.aisquare itself":
        _link(user_home / "lh", value)
        value = user_home / "lh"
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(value))
    start = user_home / "notes"
    start.mkdir()

    with _asked_how(monkeypatch) as asked:
        found = _walks(start)

    assert found == {
        "find_project_root": start.resolve(),
        "real_project_root": None,
        "marks_project_root(~)": False,
    }
    assert _reached(asked, user_home / ".aisquare", user_home / ".rlx") == []


@pytest.mark.parametrize("move", ["before the move", "after the move"])
@pytest.mark.parametrize("walk", ["checkout_of", "source_root_for"])
def test_the_source_walks_from_under_the_home_never_take_rlx_s_home_for_a_marker(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: str, walk: str
) -> None:
    """NOTE A of SH5's review: ``core.source_revision``'s two walks checked each folder's
    ``.aisquare`` with ``exists`` and no rule for rlx's home. From a folder under the home
    with no marker and no git, ``checkout_of`` took ``~/.aisquare`` for one and gave the home
    itself, and where a sandbox refused the home it raised ``EPERM``. Now they walk as the
    project walk does (``workspace.marked_ancestor``): the start, with the home unasked."""
    from aisquare.core import orchestrator, source_revision

    if move == "before the move":
        _lay_out(user_home / ".aisquare")
    else:
        _lay_out(user_home / ".rlx")
        _link(user_home / ".aisquare", user_home / ".rlx")
    homes = (user_home / ".aisquare", user_home / ".rlx")
    start = user_home / "notes" / "2026"
    start.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr(orchestrator, "team_project", lambda where: SimpleNamespace(root=project))

    def walked() -> Path:
        if walk == "checkout_of":
            return source_revision.checkout_of(start)
        return source_revision.source_root_for(project, start)

    with _asked_how(monkeypatch) as asked:
        found = walked()
    assert found == start.resolve()
    assert _reached(asked, *homes) == []

    with _refused(monkeypatch, *homes):
        assert walked() == start.resolve()


def test_the_doctor_s_home_row_never_asks_the_old_home_of_a_home_a_variable_names_elsewhere(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """NOTE B of SH5's review: with ``$AISQUARE_HOME`` naming a home elsewhere, the doctor's
    home row (``paths.home_of``) ran ``stat`` on ``~/.aisquare`` to tell whether the variable
    named it (``paths._names_the_old_default``). Told now by the two spellings, and by the
    variable's link when it is one: ``~/.aisquare``, a folder, is not asked."""
    from aisquare.services import diagnostics

    old = _lay_out(user_home / ".aisquare")
    active = tmp_path / "active"
    active.mkdir()
    monkeypatch.setenv(paths.HOME_ENV_VAR, str(active))

    with _asked_how(monkeypatch) as asked:
        where = paths.home_of()
        row = diagnostics._check_home()

    assert where[0] == active
    assert row.status.value == "ok", row.detail
    assert _reached(asked, old) == []
    with _refused(monkeypatch, old):
        assert paths.home_of()[0] == active


SPELLINGS = (
    "as given",
    "a trailing slash",
    "its folder through a link",
    "a link to it",
    "another case",
    "~/.rlx once ~/.aisquare links to it",
    "~/.rlx with ~/.aisquare a folder",
)
LINKED_SPELLINGS = (
    "its folder through a link",
    "a link to it",
    "~/.rlx once ~/.aisquare links to it",
)


@pytest.mark.parametrize(
    ("spelling", "kind"),
    [
        *(pytest.param(spelling, LINK_KINDS[0], id=spelling) for spelling in SPELLINGS),
        *(
            pytest.param(spelling, LINK_KINDS[1], id=f"{spelling}, a junction", marks=ON_WINDOWS)
            for spelling in LINKED_SPELLINGS
        ),
    ],
)
def test_a_variable_naming_the_old_home_by_another_spelling_is_it_as_before(
    user_home: Path, tmp_path: Path, spelling: str, kind: str
) -> None:
    """What ``_names_the_old_default`` answered with two ``stat``-s it answers by spellings
    and links' text: ``~/.aisquare`` as given, with a trailing slash, through a link to the
    folder it is in, or through a link to it, is the old home, and so is ``~/.rlx`` once the
    move left ``~/.aisquare`` a link to it (not before); in another case it is where the
    volume folds case, as one ``stat`` of each found. Each link once a symbolic link, and on
    Windows once a junction, which two ``stat``-s followed as they followed a link (JF1)."""
    if spelling.startswith("~/.rlx once"):
        _lay_out(user_home / ".rlx")
        _link_as(kind, user_home / ".aisquare", Path(".rlx"))
        old = user_home / ".aisquare"
    else:
        old = _lay_out(user_home / ".aisquare")
    if spelling == "its folder through a link":
        _link_as(kind, tmp_path / "home-link", user_home)
    if spelling == "a link to it":
        _link_as(kind, tmp_path / "alias", old)
    named = {
        "as given": str(old),
        "a trailing slash": f"{old}/",
        "its folder through a link": str(tmp_path / "home-link" / ".aisquare"),
        "a link to it": str(tmp_path / "alias"),
        "another case": str(user_home / ".AISQUARE"),
        "~/.rlx once ~/.aisquare links to it": str(user_home / ".rlx"),
        "~/.rlx with ~/.aisquare a folder": str(user_home / ".rlx"),
    }[spelling]
    expected = {
        "another case": (user_home / ".AISQUARE").exists(),
        "~/.rlx with ~/.aisquare a folder": False,
    }.get(spelling, True)

    assert paths._names_the_old_default(Path(named), user_home) is expected


# --- JF1: a Windows junction is a link to the home rule ------------------------------------------


@pytest.mark.parametrize(
    ("info", "a_link"),
    [
        pytest.param({"st_mode": stat.S_IFLNK | 0o777}, True, id="a symbolic link, no tag (POSIX)"),
        pytest.param({"st_mode": stat.S_IFDIR | 0o755}, False, id="a folder, no tag (POSIX)"),
        pytest.param(
            {"st_mode": stat.S_IFDIR | 0o777, "st_reparse_tag": JUNCTION_TAG}, True, id="a junction"
        ),
        pytest.param(
            {"st_mode": stat.S_IFDIR | 0o777, "st_reparse_tag": JUNCTION_TAG},
            True,
            id="a junction whose target is missing",
        ),
        pytest.param(
            {"st_mode": stat.S_IFLNK | 0o777, "st_reparse_tag": 0xA000000C},
            True,
            id="a Windows symbolic link",
        ),
        pytest.param(
            {"st_mode": stat.S_IFDIR | 0o777, "st_reparse_tag": 0}, False, id="a Windows folder"
        ),
        pytest.param(
            {"st_mode": stat.S_IFDIR | 0o777, "st_reparse_tag": 0x9000601A},
            False,
            id="a cloud file's folder, another reparse point",
        ),
        pytest.param(
            {"st_mode": stat.S_IFREG | 0o777, "st_reparse_tag": 0x8000001B},
            False,
            id="an app execution alias",
        ),
    ],
)
def test_a_junction_s_lstat_is_a_link_and_no_other_reparse_point_is(
    info: dict[str, int], a_link: bool
) -> None:
    """JF1: :func:`paths.is_link_or_junction`, the one test of a link the home rule's call
    sites ask (the variable's own ``lstat``, and the listing of the folder a link is in), says
    a junction is a link by its reparse tag alone, as ``os.path.isjunction`` does on 3.12 and
    as 3.11's ``lstat`` lets it: ``S_ISLNK`` is ``False`` for one, its mode a folder's. A
    junction whose target is missing is one too: its ``lstat`` is the junction's own, the same
    whatever its target, so nothing of the target is asked. No other reparse point is a link
    (``os.readlink`` reads none of them), and off Windows, where a ``stat`` has no tag, it is
    ``S_ISLNK`` alone."""
    assert paths.is_link_or_junction(cast(os.stat_result, SimpleNamespace(**info))) is a_link


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_a_listed_entry_s_lstat_is_asked_on_windows_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """SH5b with JF1 (the tester's NIT 2 on #920): off Windows, :class:`paths.LinkReader`
    tells a link by the type its folder's listing gives (``DirEntry.is_symlink``) and never
    asks an entry's ``lstat``, which on a POSIX listing is a read of the entry, rlx's home
    among them. ``DirEntry.stat`` is C code, which the ask-spy of ``os`` (:func:`_asked`)
    cannot see, so here the listing's entry is a stand-in that writes down each ``stat`` asked
    of it. It is no symbolic link, and its ``lstat`` would say a junction. On Windows that
    ``lstat`` is the listing's own (its find data, no read), and it is asked once, so a
    junction is told; off Windows it is never asked, and the entry is no link."""
    folder = tmp_path / "user"
    folder.mkdir()
    asked: list[bool] = []

    class Entry:
        name, path = ".aisquare", os.path.join(folder, ".aisquare")

        def is_symlink(self) -> bool:
            return False

        def stat(self, *, follow_symlinks: bool = True) -> Any:
            asked.append(follow_symlinks)
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=JUNCTION_TAG)

    real_scandir = os.scandir

    @contextmanager
    def scandir(path: Any = ".") -> Iterator[Any]:
        if os.fspath(path) != os.fspath(folder):
            with real_scandir(path) as entries:
                yield entries
            return
        yield iter([Entry()])

    monkeypatch.setattr(os, "scandir", scandir)
    with monkeypatch.context() as patched:
        patched.setattr(sys, "platform", platform)
        told = paths.LinkReader().is_a_link(folder / ".aisquare")

    if platform == "win32":
        assert (told, asked) == (True, [False]), "Windows: the listing's own lstat, once"
    else:
        assert asked == [], "off Windows an entry's lstat is never asked"
        assert told is False


@pytest.mark.parametrize(
    "case",
    [
        "a variable naming a junction to ~/.aisquare",
        "a variable naming a junction to ~/.aisquare while it is not there",
        "~/.rlx once the move left ~/.aisquare a junction to it",
        "a variable naming a junction to that junction",
    ],
)
def test_a_junction_is_a_link_to_the_home_rule_on_every_os(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """JF1, a 0.10.3 regression: ``RLX_HOME`` naming a Windows junction to ``~/.aisquare`` was
    a home of its own, as ``~/.rlx`` was where the move left ``~/.aisquare`` a junction to it
    (Windows makes no symbolic link without Developer Mode): SH5b told a link by ``S_ISLNK``
    and ``DirEntry.is_symlink``, both ``False`` for a junction, where two ``stat``-s followed
    it before. Each link here is told as Windows tells a junction
    (:func:`_told_as_windows_tells_a_junction`), so both call sites are pinned on every OS:
    the variable's own ``lstat`` (the first, second and fourth cases) and the listing of the
    folder ``~/.aisquare`` is in (the third). A junction to a ``~/.aisquare`` that is not
    there names it all the same, by its text: the default home, ``~/.rlx`` with neither
    there (JF1's addendum)."""
    old = user_home / ".aisquare"
    if case.endswith("while it is not there"):
        expected = (user_home / ".rlx", paths.NEW)
    elif case.startswith("a variable naming a junction to ~/"):
        _lay_out(old)
        expected = (old, paths.OLD)
    else:
        (user_home / ".rlx").mkdir()
        (user_home / ".rlx" / "rlx.db").write_text("", encoding="utf-8")
        _link(old, user_home / ".rlx")
        expected = (user_home / ".rlx", paths.NEW)
    named = tmp_path / "alias" if case.startswith("a variable") else user_home / ".rlx"
    if named.name == "alias":
        _link(named, old)
    told = tuple(link for link in (named, old) if link.is_symlink())
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(named))

    with _told_as_windows_tells_a_junction(monkeypatch, *told), monkeypatch.context() as patched:
        patched.setattr(sys, "platform", "win32")
        names_it = paths._names_the_old_default(named, user_home)
        where = paths.home_of()

    assert names_it is True
    assert where == expected


@ON_WINDOWS
@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR])
@pytest.mark.parametrize("move", ["before the move", "after the move"])
def test_a_variable_naming_a_real_junction_to_the_old_home_is_the_default_home(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, move: str
) -> None:
    """JF1 on Windows, with a real junction (``mklink /J``, what a Windows user makes without
    Developer Mode): a variable naming one to ``~/.aisquare`` is the default home, as it was
    before 0.10.3: ``~/.aisquare`` before the move, and ``~/.rlx`` once the move left
    ``~/.aisquare`` a junction to it. ``os.readlink`` reads a junction's target as it reads a
    link's, so the hop needs nothing more. Since 0.10.3 ``home_of`` gave the junction itself."""
    old = user_home / ".aisquare"
    if move == "before the move":
        _lay_out(old)
        expected = (old, paths.OLD)
    else:
        (user_home / ".rlx").mkdir()
        _junction(old, user_home / ".rlx")
        expected = (user_home / ".rlx", paths.NEW)
    alias = tmp_path / "alias"
    _junction(alias, old)
    monkeypatch.setenv(variable, str(alias))
    assert getattr(os.lstat(alias), "st_reparse_tag", None) == JUNCTION_TAG, "the premise"
    assert not os.path.islink(alias), "the premise: no symbolic link, as S_ISLNK reads it"

    assert paths.LinkReader().is_a_link(alias)
    assert paths.LinkReader().leads_to(alias) == Path(os.path.realpath(user_home)) / ".aisquare"
    assert paths.home_of() == expected
    assert paths.home_of() == paths.home_of(
        {name: value for name, value in os.environ.items() if name != variable}
    )


@ON_WINDOWS
@pytest.mark.parametrize("variable", [paths.RLX_HOME_ENV, paths.HOME_ENV_VAR])
def test_a_variable_naming_a_real_junction_to_an_old_home_that_is_not_there_is_the_default(
    user_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """JF1's addendum on Windows: a variable naming a real junction to ``~/.aisquare`` while
    ``~/.aisquare`` is not there (made, linked, then removed: a dangling junction) is the
    default home, ``~/.rlx`` with neither home there, as a dangling symbolic link to it is.
    The junction's own ``lstat`` and text name ``~/.aisquare``; nothing of the target is
    asked. Since 0.10.3 ``home_of`` gave the junction itself."""
    old = user_home / ".aisquare"
    old.mkdir()
    alias = tmp_path / "alias"
    _junction(alias, old)
    old.rmdir()
    monkeypatch.setenv(variable, str(alias))
    assert getattr(os.lstat(alias), "st_reparse_tag", None) == JUNCTION_TAG, "the premise"
    assert not os.path.exists(alias), "the premise: a junction to nothing"
    assert not os.path.lexists(old), "the premise: no ~/.aisquare"

    assert paths.LinkReader().is_a_link(alias)
    assert paths.LinkReader().leads_to(alias) == Path(os.path.realpath(user_home)) / ".aisquare"
    assert paths.home_of() == (user_home / ".rlx", paths.NEW)
    assert paths.home_of() == paths.home_of(
        {name: value for name, value in os.environ.items() if name != variable}
    )


@pytest.mark.parametrize(
    ("module", "name"),
    [
        pytest.param(lifecycle, "_is_link", id="lifecycle._is_link"),
        pytest.param(claude_sharing, "_is_link", id="claude_sharing._is_link"),
        pytest.param(home_migration, "_a_link", id="home_migration._a_link"),
    ],
)
def test_every_link_check_sees_a_junction_as_python_3_11_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, module: Any, name: str
) -> None:
    """JF1's sweep: rlx's other link checks (a delete's guard, a shared part's link, the
    move's link at ``~/.aisquare``) asked ``os.path.isjunction``, which Python 3.11 has not,
    so on Windows 3.11 saw no junction. Each asks :func:`paths.is_link_or_junction` of the
    entry's own ``lstat`` now. Here a junction as 3.11 sees one, on every OS: a folder whose
    ``lstat`` carries the mount-point reparse tag, and no ``os.path.isjunction`` to ask. It
    is a link, as a symbolic link is; a folder, a file and nothing are not."""
    check: Callable[[Path], bool] = getattr(module, name)
    junction, folder, file = tmp_path / "junction", tmp_path / "folder", tmp_path / "file"
    junction.mkdir()
    folder.mkdir()
    file.write_text("", encoding="utf-8")
    _link(tmp_path / "link", folder)
    real_lstat = os.lstat

    def as_windows(path: Any, *args: Any, **kwargs: Any) -> Any:
        found = real_lstat(path, *args, **kwargs)
        if isinstance(path, int) or Path(os.fspath(path)) != junction:
            return found
        return SimpleNamespace(st_mode=found.st_mode, st_reparse_tag=JUNCTION_TAG)

    with monkeypatch.context() as patched:
        patched.delattr(os.path, "isjunction", raising=False)
        patched.setattr(os, "lstat", as_windows)
        seen = {
            place: check(tmp_path / place)
            for place in ("junction", "link", "folder", "file", "nothing")
        }

    assert seen == {
        "junction": True,
        "link": True,
        "folder": False,
        "file": False,
        "nothing": False,
    }


@pytest.mark.parametrize(
    "old",
    [
        "a folder",
        "a symbolic link",
        pytest.param("a junction", marks=ON_WINDOWS),
        "a symbolic link told as Windows tells a junction",
    ],
)
def test_a_home_the_move_left_linked_by_a_junction_is_no_second_home(
    user_home: Path, monkeypatch: pytest.MonkeyPatch, old: str
) -> None:
    """JF1's sweep, finding 1: once the move made ``~/.rlx``, ``planned_move`` refuses a
    ``~/.aisquare`` that is a folder of its own ("both ... are here"), never the link the move
    left there. On Windows without Developer Mode that link is a junction
    (``_link_old_home``), which ``is_symlink`` says is none, so a home rlx had moved itself was
    refused. A junction made for real on Windows, and told so on every OS
    (:func:`_told_as_windows_tells_a_junction`); a folder is still refused."""
    new = user_home / ".rlx"
    new.mkdir()
    (new / "rlx.db").write_text("", encoding="utf-8")
    aisquare = user_home / ".aisquare"
    if old == "a folder":
        _lay_out(aisquare)
    else:
        _link_as("a junction" if old == "a junction" else "a symbolic link", aisquare, new)
    told = (aisquare,) if old.endswith("tells a junction") else ()

    with _told_as_windows_tells_a_junction(monkeypatch, *told):
        try:
            found: object = home_migration.planned_move()
        except home_migration.MigrationRefused as refused:
            found = refused.reason

    assert paths.home_of() == (new, paths.NEW)
    if old == "a folder":
        assert isinstance(found, str) and "are here" in found, found
    else:
        assert found is None


def test_spellings_alike_but_for_case_are_one_entry_only_in_one_folder(tmp_path: Path) -> None:
    """:func:`paths.one_entry_but_for_case` asks the two folders: spellings of a folder that is
    not there are not one entry (nor, on a volume that keeps case, ``FOLKS`` and ``Folks``)."""
    (tmp_path / "Folks").mkdir()
    one_entry = paths.one_entry_but_for_case

    assert not one_entry(tmp_path / "gone" / ".aisquare", tmp_path / "GONE" / ".aisquare")
    assert one_entry(tmp_path / "Folks" / ".aisquare", tmp_path / "Folks" / ".aisquare")
    folds = (tmp_path / "FOLKS").exists()
    assert one_entry(tmp_path / "Folks" / ".aisquare", tmp_path / "FOLKS" / ".aisquare") is folds
