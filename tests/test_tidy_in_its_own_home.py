"""Tidy in a home that is a project itself, and on the largest scratch folders.

The captain and a Bossman work on a board of their own: a project whose root is rlx's home. The
accounts' cache lies in the home, so Tidy took every ended session's folder for a part of that
project and refused it, though its dry run and its first list promised it. Two more things kept
the largest folders: copies of a source tree with an empty ``.git``, read as somebody's
repository, and a look that gave up after 200,000 files and called the folder in use.

It makes rlx delete more on everyone's machine, so most of this is what stays.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.tidy import report_json
from aisquare.core import cachedir, claude_accounts, paths
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo, TeamEvent
from aisquare.services import agent_tmp, tidy
from aisquare.services import fleet as fleet_service
from tests import test_tidy as by_id
from tests.test_fleet_service import _git
from tests.test_tidy import BOARD, BY_ID, HOUR, TAG, aged, numbered, planned, rules, tag

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="as test_tidy: rlx tidy deletes nothing on native Windows"
)

tmux = by_id.tmux
claude_on_path = by_id.claude_on_path
repo = by_id.repo
project = by_id.project
board = by_id.board
sandboxed = by_id.sandboxed
no_background_git = by_id.no_background_git

DAY = timedelta(days=1)
OLD = 10 * DAY
PERIODIC_PASS = tidy.periodic_pass
COMMAND_LINES = tidy._command_lines
"""The real reader of the process list, kept before the suite's fixture gives it a made-up one."""
LAYOUTS = pytest.mark.parametrize("make", [BY_ID, numbered], ids=["by id", "by number"])


def _home_row(name: str = "prj_ownhome0001", root: Path | None = None) -> ProjectInfo:
    """The home as the project the captain's or a Bossman's board is."""
    home = paths.aisquare_home()
    home.mkdir(parents=True, exist_ok=True)
    with store_session() as store:
        return store.onboard_project(ProjectInfo(id=name, root=root or home))


def _a_project_at(root: Path, name: str = "prj_deeper0001") -> ProjectInfo:
    with store_session() as store:
        return store.onboard_project(ProjectInfo(id=name, root=root))


def _second_row(root: Path) -> None:
    """A second row of the same root, as the owner's store has of the home."""
    with sqlite3.connect(paths.db_path()) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(project)")]
        rest = ", ".join(column for column in columns if column != "id")
        try:
            db.execute(
                f"INSERT INTO project (id, {rest}) SELECT 'prj_ownhome0002', {rest} "
                "FROM project WHERE id = 'prj_ownhome0001'"
            )
        except sqlite3.IntegrityError:  # one row a root, spelled the same: through a link, then
            link = root.parent / "the-same-home"
            link.symlink_to(root, target_is_directory=True)
            _home_row("prj_ownhome0002", link)


def _copy(where: Path) -> Path:
    """A plain copy of a source tree, as a session that reviews a pull request makes one."""
    (where / "node_modules" / "left-pad").mkdir(parents=True)
    (where / "node_modules" / "left-pad" / "index.js").write_text("pad\n", encoding="utf-8")
    (where / "main.py").write_text("print(1)\n", encoding="utf-8")
    (where / ".git").touch()
    return where


def _why(made: tidy.Plan, path: Path) -> str:
    [why] = [kept.why for kept in made.kept if kept.path == path]
    return why


def _goes(tmp_path: Path, folder: Path) -> None:
    made = planned(tmp_path)
    assert rules(made) == {folder: tidy.SESSION_DIR}, made.kept
    report = tidy.apply(made)
    assert [item.path for item in report.freed] == [folder] and report.not_freed == []
    assert not folder.exists() and list(folder.parent.iterdir()) == []


def _stays(tmp_path: Path, folder: Path) -> tidy.Plan:
    """Nothing of ``folder`` is promised, and nothing of it goes."""
    before = by_id.every_path(folder)
    made = planned(tmp_path)
    assert not [path for path in rules(made) if path.is_relative_to(folder)]
    tidy.apply(made)
    assert by_id.every_path(folder) == before
    return made


# --- the home is a project --------------------------------------------------------------------


@LAYOUTS
@pytest.mark.parametrize("rows", ["one row", "two rows", "a forgotten row"])
def test_an_ended_sessions_folder_goes_in_a_home_that_is_a_project(
    tmp_path: Path, make: Any, rows: str
) -> None:
    home = _home_row()
    if rows == "two rows":
        _second_row(home.root)
    if rows == "a forgotten row":
        with store_session() as store:
            store.forget_project(home.id)
    folder = make(ended=OLD)
    aged(folder, OLD)
    _goes(tmp_path, folder)
    assert not folder.exists()


@LAYOUTS
def test_it_goes_in_a_home_behind_a_link(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The home is moved, and a link left where it was (HM1)."""
    real = tmp_path / "moved-home"
    home = paths.aisquare_home()
    home.mkdir(parents=True, exist_ok=True)
    shutil.move(home, real)
    home.symlink_to(real, target_is_directory=True)
    _home_row()
    folder = make(ended=OLD)
    aged(folder, OLD)
    _goes(tmp_path, folder)
    assert not folder.exists()


@pytest.mark.parametrize("kind", ["persona staging", "message folder", "agent tmpdir"])
def test_rlxs_other_folders_in_the_home_go_too(tmp_path: Path, kind: str) -> None:
    """Rules 5, 7 and 8 were promised and refused as well."""
    _home_row()
    if kind == "persona staging":
        path = paths.personas_dir() / ".writer.new-0123456789ab"
        path.mkdir(parents=True)
        aged(path, DAY)
    elif kind == "message folder":
        path = next(iter(tidy._disk_roots().doors)) / f"ses_{uuid.uuid4()}"
        path.mkdir(parents=True)
        aged(path, DAY)
    else:
        path = ended_agents_temp()
    made = planned(tmp_path)
    assert rules(made)[path] == kind
    report = tidy.apply(made)
    assert path in [item.path for item in report.freed] and report.not_freed == []
    assert not path.exists()


def ended_agents_temp() -> Path:
    key = "a" * agent_tmp.KEY_LENGTH
    temp = paths.agent_tmp_dir(key)
    (temp / "left").mkdir(parents=True)
    when = datetime.now(UTC) - OLD
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{key}",
                project_id=BOARD,
                label="coder-1",
                role="coder",
                pane_id="%7",
                session_id="",
                cwd=temp,
                created_at=when,
                ended_at=when,
                ended_by="stopped",
                launch_spec=LaunchSpec(binary="/x/claude", tmp_key=key),
            )
        )
    aged(temp, OLD)
    return temp


@LAYOUTS
@pytest.mark.parametrize("mark", ["folder", "file", "empty file", "link", "bare", ".hg"])
def test_a_home_that_is_a_persons_repository_keeps_all_that_lies_in_it(
    tmp_path: Path, make: Any, mark: str
) -> None:
    home = _home_row().root
    if mark == "folder":
        (home / ".git").mkdir()
    elif mark == "file":
        (home / ".git").write_text("gitdir: /somewhere\n", encoding="utf-8")
    elif mark == "empty file":
        (home / ".git").touch()
    elif mark == "link":
        (home / ".git").symlink_to(tmp_path / "not-there")
    elif mark == "bare":
        for name in ("HEAD", "objects", "refs"):
            (home / name).mkdir()
    else:
        (home / ".hg").mkdir()
    folder = make(ended=OLD)
    aged(folder, OLD)
    assert _why(_stays(tmp_path, folder), folder) == tidy.A_PROJECTS


@LAYOUTS
def test_a_home_that_becomes_a_repository_after_the_plan_keeps_it(
    tmp_path: Path, make: Any
) -> None:
    home = _home_row().root
    folder = make(ended=OLD)
    aged(folder, OLD)
    made = planned(tmp_path)
    assert rules(made) == {folder: tidy.SESSION_DIR}
    (home / ".git").mkdir()
    report = tidy.apply(made)
    assert folder.is_dir() and report.freed == [] and len(report.not_freed) == 1


@LAYOUTS
@pytest.mark.parametrize("row", ["listed", "forgotten", "through a link"])
@pytest.mark.parametrize(
    "where", ["scratchpad/mine", "scratchpad/target/mine", "scratchpad", "", "..", "../.."]
)
def test_a_project_in_or_around_a_scratch_folder_still_keeps_it(
    tmp_path: Path, make: Any, where: str, row: str
) -> None:
    """A project that lies deeper than the home protects itself and what holds it, as before."""
    _home_row()
    folder = make(ended=OLD)
    tag(folder / "scratchpad" / "target")
    root = Path(os.path.normpath(folder / where))
    root.mkdir(parents=True, exist_ok=True)
    (root / "work.txt").write_text("mine\n", encoding="utf-8")
    if row == "through a link":
        link = tmp_path / "a-link"
        link.symlink_to(root, target_is_directory=True)
        _a_project_at(link)
    else:
        mine = _a_project_at(root)
        if row == "forgotten":
            with store_session() as store:
                store.forget_project(mine.id)
    aged(folder, OLD)
    assert _why(_stays(tmp_path, folder), folder) == tidy.A_PROJECTS


@LAYOUTS
def test_a_persons_project_around_the_home_keeps_all_that_lies_in_it(
    tmp_path: Path, make: Any
) -> None:
    """Their home folder as a project: only the one at rlx's home itself keeps nothing."""
    _home_row()
    _a_project_at(paths.aisquare_home().parent)
    folder = make(ended=OLD)
    aged(folder, OLD)
    assert _why(_stays(tmp_path, folder), folder) == tidy.A_PROJECTS


def test_a_cache_on_a_disk_that_is_a_project_keeps_all_that_lies_in_it(tmp_path: Path) -> None:
    _home_row()
    disk = tmp_path / "other-disk"
    cache = claude_accounts.tmp_root().parent
    (disk / cache.name).mkdir(parents=True)
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists():
        shutil.rmtree(cache)
    cache.symlink_to(disk / cache.name, target_is_directory=True)
    _a_project_at(disk)
    folder = numbered(ended=OLD)
    aged(folder, OLD)
    _stays(tmp_path, folder)
    assert folder.is_dir()


def test_what_no_rule_names_in_the_home_is_as_safe_as_before(tmp_path: Path) -> None:
    home = _home_row().root
    temp = claude_accounts.tmp_root()
    temp.mkdir(parents=True, exist_ok=True)
    roots = tidy._disk_roots()
    assert roots.home == home.resolve()
    for name in ("", "accounts/claude/2", "projects/prj_1", "context.db", "tmp", "personas/writer"):
        path = home / name
        if name and not path.exists():
            path.mkdir(parents=True)
        assert not roots.allows(path), name
    for holds in (home.parent, temp, temp.parent):
        assert not roots.allows(holds), holds
    runs = (home / "pytest-of-me").resolve()
    (runs / "pytest-1").mkdir(parents=True)
    assert not replace(roots, runs=frozenset({runs})).allows(runs / "pytest-1")


@LAYOUTS
def test_every_item_of_a_plan_is_one_the_delete_takes(tmp_path: Path, make: Any) -> None:
    """One question for the dry run, the list and the delete: what it refuses is kept, and why."""
    _home_row()
    goes, stays = make(ended=OLD), make(ended=OLD)
    _a_project_at(stays / "scratchpad")
    for folder in (goes, stays):
        aged(folder, OLD)
    made = planned(tmp_path)
    assert all(made.roots.allows(item.path) for item in made.items)
    shown = CliRunner().invoke(app, ["--json", "tidy", "--dry-run"])
    told = json.loads(shown.stdout)
    assert [Path(item["path"]) for item in told["paths"]] == [Path(str(goes))]
    assert {"path": str(stays), "why": tidy.A_PROJECTS}.items() <= told["kept"][0].items()
    assert tidy.apply(made).not_freed == []


# --- a day's notice, where none could go ------------------------------------------------------


@pytest.fixture
def passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tidy, "periodic_pass", PERIODIC_PASS)
    monkeypatch.setattr(tidy, "_numbered", tidy._Numbered("list"))


def _said() -> list[TeamEvent]:
    with store_session() as store:
        return [e for e in store.events_since(BOARD, 0, limit=100) if "scratch fold" in str(e.text)]


@pytest.mark.usefixtures("passes")
@pytest.mark.parametrize("home", ["a project", "no project"])
@pytest.mark.parametrize("stamp", ["none", "a candidate's"])
def test_folders_by_id_get_the_same_list_and_the_same_day(
    tmp_path: Path, home: str, stamp: str
) -> None:
    """The largest of either kind had stayed in every home, and in one that is a project all of
    them: a pass says first what goes, in one list."""
    if home == "a project":
        _home_row()
    old, new = BY_ID(ended=OLD), numbered(ended=OLD)
    _copy(new / "scratchpad" / "pr-7")
    for folder in (old, new):
        aged(folder, OLD)
    now = datetime.now(UTC)
    if stamp != "none":  # its list had none by id, no copy and nothing large
        tidy._write_stamp({"numbered_from": (now - 3 * DAY).isoformat()})
    first = tidy.periodic_pass(now)
    assert first is not None and first.freed == {} and old.is_dir() and new.is_dir()
    said = tidy.first_list_path().read_text(encoding="utf-8")
    assert old.name in said and new.parts[-1] in said
    assert said.count(", over since ") == 2, "each by whose it is"
    for hours in (1, 23):
        assert tidy.periodic_pass(now + hours * HOUR) is not None
        assert old.is_dir() and new.is_dir()
    assert tidy.disk_use(budget_s=30, now=now + 23.5 * HOUR).would_free > 0, "said until it goes"
    assert len(_said()) == 1
    assert tidy.periodic_pass(now + 24 * HOUR) is not None
    assert not old.exists() and not new.exists()


@pytest.mark.usefixtures("passes")
def test_a_home_that_becomes_a_project_later_gives_no_second_notice(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    first, second = BY_ID(ended=OLD), BY_ID(ended=OLD)
    aged(first, OLD)
    assert tidy.periodic_pass(now) is not None and first.is_dir()
    assert tidy.periodic_pass(now + 24 * HOUR) is not None and not first.exists()
    _home_row()
    aged(second, OLD)
    assert tidy.periodic_pass(now + 26 * HOUR) is not None
    assert not second.exists() and len(_said()) == 1


@pytest.mark.usefixtures("passes")
def test_a_list_that_cannot_be_written_frees_none_by_id(monkeypatch: pytest.MonkeyPatch) -> None:
    _home_row()
    old = BY_ID(ended=OLD)
    aged(old, OLD)
    now = datetime.now(UTC)
    tidy._write_stamp({})
    with monkeypatch.context() as full:
        full.setattr(tidy, "first_list_path", lambda: tidy.stamp_path() / "under" / "a-file")
        for hours in (0, 30):
            assert tidy.periodic_pass(now + hours * HOUR) is not None and old.is_dir()
            assert tidy.LISTED_FROM not in tidy.read_stamp()


# --- what happens during the last looks ------------------------------------------------------


@contextlib.contextmanager
def _meanwhile(
    patched: pytest.MonkeyPatch, where: Any, name: str, happens: Callable[[], object]
) -> Iterator[None]:
    """``happens`` once, as the first ``where.name`` ends: in a large folder that takes minutes."""
    real = getattr(where, name)
    done: list[str] = []

    def looks(*args: Any, **how: Any) -> Any:
        found = real(*args, **how)
        if not done:
            done.append(name)
            happens()
        return found

    with patched.context() as patch:
        patch.setattr(where, name, looks)
        yield
    assert done == [name], "it was asked"


@contextlib.contextmanager
def _back(
    how: str, folder: Path, board: ProjectInfo, patched: pytest.MonkeyPatch
) -> Iterator[Callable[[], object]]:
    """A session's agent comes back: what does it, and ends it after. The process is a real one,
    and the real process list is read for it."""
    started: list[subprocess.Popen[bytes]] = []
    if how == "a process that names it":
        patched.setattr(tidy, "_command_lines", COMMAND_LINES)

    def starts() -> None:
        sleeps = [sys.executable, "-c", "import time; time.sleep(60)", "--resume", folder.name]
        started.append(subprocess.Popen(sleeps))

    does: dict[str, Callable[[], object]] = {
        "a live row": lambda: by_id.row(board, folder.name, created_at=datetime.now(UTC)),
        "a live row that works in it": lambda: by_id.row(board, str(uuid.uuid4()), cwd=folder),
        "a process that names it": starts,
    }
    try:
        yield does[how]
    finally:
        for process in started:
            process.kill()
            process.wait(30)


BACK = pytest.mark.parametrize(
    "back", ["a live row", "a live row that works in it", "a process that names it"]
)


def _skipped(made: tidy.Plan, path: Path) -> str:
    """Why the delete left ``path``, which the plan had promised: a choice, and no failure."""
    assert path in rules(made), made.kept
    report = tidy.apply(made)
    [why] = [why for item, why in report.not_freed if item.path == path]
    assert why.startswith("skipped: ") and not report.failed
    return why


@LAYOUTS
@BACK
@pytest.mark.parametrize(
    "look", [(cachedir, "holds_repository"), (tidy, "_unsettled")], ids=["bundles", "quiet week"]
)
def test_a_session_that_comes_back_during_the_last_looks_keeps_its_folder(
    tmp_path: Path,
    board: ProjectInfo,
    make: Any,
    back: str,
    look: tuple[Any, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Coming back writes nothing into its folder, so no look at the folder sees it (review of
    the largest folders' delete)."""
    folder = make(ended=OLD)
    _copy(folder / "scratchpad" / "pr-7")
    aged(folder, OLD)
    before = by_id.every_path(folder)
    made = planned(tmp_path)
    with _back(back, folder, board, monkeypatch) as comes, _meanwhile(monkeypatch, *look, comes):
        assert "no longer ended" in _skipped(made, folder)
    assert [path.parts[-1] for path in folder.parent.iterdir()] == [folder.parts[-1]]
    assert by_id.every_path(folder) == before


@LAYOUTS
@BACK
@pytest.mark.parametrize("part", ["cache", "worktree", "worktree, its caches gone"])
def test_a_session_that_comes_back_during_the_last_look_keeps_each_part_of_it(
    tmp_path: Path,
    repo: Path,
    board: ProjectInfo,
    make: Any,
    back: str,
    part: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = make(ended=3 * DAY)
    where = folder / "scratchpad" / "part"
    if part == "cache":
        tag(where)
        look: tuple[Any, str] = (tidy, "_session_cache")
    else:
        by_id._scratch_worktree(repo, where)
        tag(where / "target")
        look = (tidy, "_why_linked_kept")
        if part != "worktree":
            look = (fleet_service, "_remove_untracked_caches")
    aged(folder, 3 * DAY)
    made = planned(tmp_path)
    with _back(back, folder, board, monkeypatch) as comes, _meanwhile(monkeypatch, *look, comes):
        assert "no longer ended" in _skipped(made, where)
    assert where.is_dir() and (part != "worktree" or (where / "target").is_dir())


@pytest.mark.parametrize("by", ["tidy", "the sweep at an agent's end"])
def test_an_agent_that_comes_back_during_the_last_look_keeps_its_own_temp(
    tmp_path: Path, by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart takes the same folder up again."""
    temp = ended_agents_temp()
    with store_session() as store:
        [old] = [row for row in store.fleet_agents(BOARD) if row.cwd == temp]
    now = datetime.now(UTC)

    def comes() -> None:
        again = {"id": "agt_again", "created_at": now, "ended_at": None, "ended_by": None}
        with store_session() as store:
            store.upsert_fleet_agent(old.model_copy(update=again))

    made = planned(tmp_path)
    with _meanwhile(monkeypatch, cachedir, "holds_repository", comes):
        if by == "tidy":
            assert _skipped(made, temp) == tidy.AGENT_BACK
        else:
            assert agent_tmp.sweep_ended() == []
    assert (temp / "left").is_dir()


@pytest.mark.parametrize("make", [BY_ID, numbered, None], ids=["by id", "by number", "its temp"])
def test_a_project_that_comes_during_the_last_look_keeps_its_folder(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass can take hours, and somebody start an agent of their own in an old copy."""
    folder = make(ended=OLD) if make is not None else ended_agents_temp()
    (folder / "pr-7").mkdir()
    aged(folder, OLD)
    made = planned(tmp_path)
    with _meanwhile(
        monkeypatch, cachedir, "holds_repository", lambda: _a_project_at(folder / "pr-7")
    ):
        assert tidy.A_PROJECTS in _skipped(made, folder)
    assert (folder / "pr-7").is_dir()


@LAYOUTS
def test_a_captain_who_starts_after_the_plan_keeps_nothing(tmp_path: Path, make: Any) -> None:
    """The home becomes a project: still none that keeps rlx's own folders in it."""
    folder = make(ended=OLD)
    aged(folder, OLD)
    made = planned(tmp_path)
    _home_row()
    assert [item.path for item in tidy.apply(made).freed] == [folder]


@LAYOUTS
def test_a_worktree_whose_main_is_known_only_by_the_last_look_keeps_its_folder(
    tmp_path: Path, repo: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its ``.git`` was emptied, and the repository that lists it became a project meanwhile."""
    folder = make(ended=OLD)
    tree = by_id._scratch_worktree(repo, folder / "scratchpad" / "tree")
    (tree / ".git").write_text("", encoding="utf-8")
    aged(folder, OLD)
    made = planned(tmp_path)
    with _meanwhile(monkeypatch, tidy, "_unsettled", lambda: _a_project_at(repo)):
        assert _skipped(made, folder) == tidy.A_REPOSITORY_NOW
    assert (tree / ".git").is_file()


# --- a copy with an empty .git ----------------------------------------------------------------


@LAYOUTS
def test_a_plain_copy_goes_with_its_sessions_folder_and_not_before(
    tmp_path: Path, make: Any
) -> None:
    old, recent = make(ended=OLD), make(ended=3 * DAY)
    for folder, ago in ((old, OLD), (recent, 3 * DAY)):
        _copy(_copy(folder / "scratchpad" / "pr-7") / "node_modules" / "inner")
        aged(folder, ago)
    made = planned(tmp_path)
    assert rules(made) == {old: tidy.SESSION_DIR}
    said = made.of(old)
    assert said is not None and "1 plain copy of a source tree in it" in said
    assert _why(made, recent / "scratchpad" / "pr-7") == tidy.PLAIN_COPY, "the outermost alone"
    tidy.apply(made)
    assert not old.exists() and (recent / "scratchpad" / "pr-7" / "main.py").is_file()


@LAYOUTS
@pytest.mark.parametrize(
    "dot", ["a byte", "a line break", "text", "a link", "a folder", "unreadable", "beside .hg"]
)
def test_any_other_git_file_keeps_its_folder(tmp_path: Path, make: Any, dot: str) -> None:
    folder = make(ended=OLD)
    copy = _copy(folder / "scratchpad" / "pr-7")
    mark = copy / ".git"
    if dot in ("a byte", "a line break", "text"):
        mark.write_text({"a byte": "x", "a line break": "\n"}.get(dot, "gitdir: gone\n"))
    elif dot == "beside .hg":
        (copy / ".hg").mkdir()
    elif dot == "unreadable":
        mark.write_text("gitdir: gone\n")
        mark.chmod(0)
    else:
        mark.unlink()
        if dot == "a folder":
            mark.mkdir()
        else:
            (tmp_path / "empty").touch()
            mark.symlink_to(tmp_path / "empty")
    aged(folder, OLD)
    made = _stays(tmp_path, folder)
    assert _why(made, copy) in (tidy.NOT_A_WORKTREE, tidy.NEVER_A_REPOSITORY)


@LAYOUTS
@pytest.mark.parametrize("mark", [".hg", ".jj", ".svn"])
@pytest.mark.parametrize("when", ["planned", "after the plan"])
def test_a_clone_of_another_system_is_kept_like_one_of_git(
    tmp_path: Path, make: Any, mark: str, when: str
) -> None:
    folder = make(ended=OLD)
    clone = folder / "scratchpad" / "clone"
    clone.mkdir()
    if when == "planned":
        (clone / mark).mkdir()
        aged(folder, OLD)
        assert _why(_stays(tmp_path, folder), clone) == tidy.NEVER_A_REPOSITORY
        return
    aged(folder, OLD)
    made = planned(tmp_path)
    (clone / mark).mkdir()
    aged(folder, OLD)
    assert _skipped(made, folder) == tidy.A_REPOSITORY_NOW
    assert (clone / mark).is_dir()


@LAYOUTS
@pytest.mark.parametrize("inside", ["clone", "unpushed worktree", "submodule", "bare", "bundle"])
def test_a_repository_deeper_in_a_copy_keeps_itself_and_the_folder(
    tmp_path: Path, repo: Path, make: Any, inside: str
) -> None:
    folder = make(ended=OLD)
    copy = _copy(_copy(folder / "scratchpad" / "pr-7") / "node_modules" / "inner")
    deep = copy / "deep"
    if inside == "clone":
        by_id._clone(repo, deep)
    elif inside == "unpushed worktree":
        by_id._scratch_worktree(repo, deep)
        by_id._commit(deep, "only here")
    elif inside == "submodule":
        deep.mkdir()
        (deep / ".git").write_text("gitdir: ../.git/modules/deep\n", encoding="utf-8")
    elif inside == "bare":
        _git("init", "--bare", "-q", str(deep), cwd=repo)
    else:
        by_id._bundle(deep, repo)
    aged(folder, OLD)
    made = _stays(tmp_path, folder)
    assert deep in {kept.path for kept in made.kept}, "named itself"
    assert _why(made, folder / "scratchpad" / "pr-7") == tidy.PLAIN_COPY


@LAYOUTS
@pytest.mark.parametrize("main", ["a project", "a folder in one", "another worktree", "forgotten"])
def test_a_real_worktree_whose_git_file_was_emptied_is_kept_with_how_to_repair_it(
    tmp_path: Path, repo: Path, make: Any, main: str
) -> None:
    """A crash or a full disk empties it. Its main repository still lists the tree, and git
    brings it back: the work in it is nowhere else."""
    if main == "a folder in one":
        (repo / "packages").mkdir()
        known = _a_project_at(repo / "packages")
    elif main == "another worktree":
        known = _a_project_at(by_id._scratch_worktree(repo, tmp_path / "beside"))
    else:
        known = _a_project_at(repo)
    if main == "forgotten":
        with store_session() as store:
            store.forget_project(known.id)
    folder = make(ended=OLD)
    tree = by_id._scratch_worktree(repo, folder / "scratchpad" / "tree")
    (tree / "unsaved.txt").write_text("nowhere else\n", encoding="utf-8")
    (tree / ".git").write_text("", encoding="utf-8")
    aged(folder, OLD)
    assert _why(_stays(tmp_path, folder), tree) == tidy.EMPTIED
    _git("worktree", "repair", cwd=repo)
    assert "unsaved.txt" in _git("status", "--short", cwd=tree)


@LAYOUTS
def test_lists_of_worktrees_that_cannot_be_read_keep_every_copy(
    tmp_path: Path, repo: Path, make: Any
) -> None:
    _a_project_at(repo)
    folder = make(ended=OLD)
    _copy(folder / "scratchpad" / "pr-7")
    aged(folder, OLD)
    lists = repo / ".git" / "worktrees"
    lists.mkdir(exist_ok=True)
    lists.chmod(0)
    try:
        _stays(tmp_path, folder)
    finally:
        lists.chmod(0o700)
    _goes(tmp_path, folder)
    assert not folder.exists()


@LAYOUTS
@pytest.mark.parametrize("change", ["a word in it", "a clone beside it", "a file today"])
def test_what_changes_after_the_plan_keeps_it(
    tmp_path: Path, repo: Path, make: Any, change: str
) -> None:
    folder = make(ended=OLD)
    copy = _copy(folder / "scratchpad" / "pr-7")
    aged(folder, OLD)
    made = planned(tmp_path)
    assert rules(made) == {folder: tidy.SESSION_DIR}
    if change == "a word in it":
        (copy / ".git").write_text("gitdir: gone\n", encoding="utf-8")
    elif change == "a clone beside it":
        by_id._clone(repo, copy / "node_modules" / "clone")
    else:
        (copy / "main.py").write_text("print(2)\n", encoding="utf-8")
    if change != "a file today":
        aged(folder, OLD)
    report = tidy.apply(made)
    [(_item, why)] = report.not_freed
    assert folder.is_dir() and why.startswith("skipped: ") and not report.failed


def test_every_other_rule_still_takes_an_empty_git_for_a_repositorys(tmp_path: Path) -> None:
    """An ended agent's temp goes ten minutes after it, a cache before the seven days."""
    temp = ended_agents_temp()
    _copy(temp / "left" / "pr-7")
    aged(temp, OLD)
    recent = numbered(ended=2 * DAY)
    cache = tag(recent / "scratchpad" / "target")
    _copy(cache / "pr-8")
    rooted = _copy(recent / "scratchpad" / "pr-9")
    (rooted / cachedir.TAG).write_bytes(TAG)
    aged(recent, 2 * DAY)
    with store_session() as store:
        assert agent_tmp.sweep_ended(store) == []
    made = planned(tmp_path)
    assert made.items == []
    tidy.apply(made)
    assert all((at / "main.py").is_file() for at in (temp / "left/pr-7", cache / "pr-8", rooted))


# --- the largest folders ----------------------------------------------------------------------


@LAYOUTS
def test_a_folder_of_any_size_gets_an_answer(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A look that gave up after 200,000 entries took the largest folders to be in use."""
    folder = make(ended=OLD)
    (folder / "many").mkdir()
    real = os.scandir
    (folder / "many" / "one").touch()
    aged(folder, OLD)

    class Many:
        """A listing of 200,001 names of one file."""

        def __init__(self, path: Any) -> None:
            with real(path) as listing:
                self.entries = list(listing) * 200_001

        def __enter__(self) -> Any:
            return iter(self.entries)

        def __exit__(self, *_: object) -> None:
            return None

    def scandir(path: Any = ".") -> Any:
        return Many(path) if str(path).endswith("/many") else real(path)

    with monkeypatch.context() as large:
        large.setattr(os, "scandir", scandir)
        newest = cachedir.newest_mtime(folder)
        assert newest is not None and time.time() - newest > 9 * 86400
        assert tidy._unsettled(folder, datetime.now(UTC)) is None
    _goes(tmp_path, folder)


@LAYOUTS
def test_a_look_ends_at_the_first_thing_that_moved_and_says_so(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What is over for long and stays was named nowhere."""
    folder = make(ended=OLD)
    for n in range(20):
        (folder / f"d{n}").mkdir()
    aged(folder, OLD)
    now = time.time()
    os.utime(folder / "d19", (now - 3 * 86400, now - 3 * 86400))
    until = now - 7 * 86400
    listed: list[str] = []
    real = os.scandir

    def scandir(path: Any = ".") -> Any:
        listed.append(str(path))
        return real(path)

    with monkeypatch.context() as counted:
        counted.setattr(os, "scandir", scandir)
        newest = cachedir.newest_mtime(folder, until=until)
    assert newest is not None and newest > until and len(listed) == 1, "no folder opened after it"
    assert _why(_stays(tmp_path, folder), folder) == tidy.MOVED_THIS_WEEK


@LAYOUTS
def test_a_folder_that_cannot_be_looked_through_is_named_with_why(
    tmp_path: Path, make: Any
) -> None:
    folder = make(ended=OLD)
    shut = folder / "shut"
    shut.mkdir()
    aged(folder, OLD)
    shut.chmod(0)
    try:
        made = planned(tmp_path)
        assert made.items == [] and _why(made, folder) == tidy.UNSEEN_THROUGH
    finally:
        shut.chmod(0o700)


@LAYOUTS
def test_a_delete_that_is_cut_off_is_finished_by_the_next_plan(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each file that goes makes its folder look used just now, so what was left waited seven
    days more, each time anew. Tidy renames the folder first, and what bears that name goes."""
    folder = make(ended=OLD)
    for n in range(5):
        (folder / f"d{n}").mkdir()
        (folder / f"d{n}" / "file").touch()
    aged(folder, OLD)
    made = planned(tmp_path)

    def stopped(name: str, *, dir_fd: int, **_: Any) -> None:
        shutil.rmtree(f"{name}/d0", dir_fd=dir_fd)
        raise KeyboardInterrupt

    with monkeypatch.context() as cut:
        cut.setattr(cachedir, "remove_dir", stopped)
        with pytest.raises(KeyboardInterrupt):
            tidy.apply(made)
    [left] = folder.parent.iterdir()
    assert left.name == f"{tidy.GOING}{folder.parts[-1]}" and (left / "d1" / "file").is_file()
    again = planned(tmp_path)
    assert rules(again) == {left: tidy.SESSION_DIR} and again.bytes > 0
    assert "began to free" in str(again.of(left)), "said in a dry run"
    assert left.resolve() in {path for path, _ in tidy._measure(again.roots.temp, 1e12).sizes}
    assert [item.path for item in tidy.apply(again).freed] == [left]
    assert list(folder.parent.iterdir()) == []


@LAYOUTS
@pytest.mark.parametrize("by", ["hand", "a pass"])
def test_a_folder_that_a_resumed_session_makes_anew_during_the_delete_is_freed_all_the_same(
    tmp_path: Path, make: Any, by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old one is gone, and what stands there is the session's new one: no failure, which a
    pass would tell the board of, and ``rlx tidy`` says what it is."""
    folder = make(ended=OLD)
    aged(folder, OLD)
    new = folder / "scratchpad" / "new.md"

    def resumed() -> None:
        new.parent.mkdir(parents=True)
        new.write_text("written since\n", encoding="utf-8")

    with _meanwhile(monkeypatch, cachedir, "remove_dir", resumed):
        if by == "hand":
            shown = CliRunner().invoke(app, ["tidy"], env={"COLUMNS": "400"})
            assert shown.exit_code == 0 and "not freed" not in shown.output, shown.output
            [line] = [line for line in shown.output.splitlines() if folder.parts[-1] in line]
            assert tidy.MADE_ANEW in line
        else:
            tidy._write_stamp({tidy.LISTED_FROM: (datetime.now(UTC) - DAY).isoformat()})
            done = PERIODIC_PASS(datetime.now(UTC))
            assert done is not None and done.freed == {tidy.SESSION_DIR: 1}
            assert done.not_freed == done.failed_anew == 0
            assert tidy.read_stamp()["not_freed_paths"] == []
    assert [path for path in folder.rglob("*") if path.is_file()] == [new]


@LAYOUTS
def test_json_says_of_a_folder_that_it_was_made_anew(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone, again = make(ended=OLD), make(ended=OLD)
    aged(gone, OLD)
    aged(again, OLD)
    made = planned(tmp_path)
    real = tidy._remove

    def removes(path: Path, *args: Any, **how: Any) -> None:
        real(path, *args, **how)
        if path == again:
            again.mkdir()

    monkeypatch.setattr(tidy, "_remove", removes)
    freed = report_json(tidy.apply(made))["freed"]
    assert {(item["path"], item.get("made_anew")) for item in freed} == {
        (str(gone), None),
        (str(again), True),
    }


@LAYOUTS
@pytest.mark.parametrize("how", ["a link", "a project in it", "another's name"])
def test_only_a_folder_tidy_set_aside_itself_is_finished(
    tmp_path: Path, make: Any, how: str
) -> None:
    folder = make(ended=HOUR)
    left = folder.parent / f"{tidy.GOING}{folder.parts[-1]}"
    if how == "a link":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "work").touch()
        left.symlink_to(elsewhere, target_is_directory=True)
    elif how == "a project in it":
        (left / "mine").mkdir(parents=True)
        _a_project_at(left / "mine")
    else:
        left = left.with_name("rlx-going")
        left.mkdir()
    made = planned(tmp_path)
    assert made.items == []
    tidy.apply(made)
    assert left.exists() and (how != "a link" or (tmp_path / "elsewhere" / "work").is_file())


@LAYOUTS
def test_what_another_user_owns_is_neither_finished_nor_a_plain_copy(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make(ended=OLD)
    copy = _copy(folder / "scratchpad" / "pr-7")
    left = folder.parent / f"{tidy.GOING}{folder.parts[-1]}"
    left.mkdir()
    aged(folder, OLD)
    mine = folder.stat().st_uid
    with monkeypatch.context() as other:
        other.setattr(os, "getuid", lambda: mine + 1)
        assert planned(tmp_path).items == [] and not tidy._Copies(())(copy / ".git")
    assert set(rules(planned(tmp_path))) == {folder, left}


@LAYOUTS
def test_a_delete_that_leaves_a_part_is_never_said_to_have_freed_it(
    tmp_path: Path, make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = make(ended=OLD)
    aged(folder, OLD)
    made = planned(tmp_path)

    def refused(*_: Any, **__: Any) -> None:
        raise PermissionError("held by another program")

    with monkeypatch.context() as broken:
        broken.setattr(cachedir, "remove_dir", refused)
        report = tidy.apply(made)
    assert report.freed == [] and len(report.failed) == 1 and tidy.GOING in report.failed[0][1]


def test_a_long_delete_rests_and_a_short_one_does_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS's file-event service is as busy as the delete, and all that watch files wait."""
    clock = [0.0]
    slept: list[float] = []
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", slept.append)
    real = os.unlink

    def unlink(path: Any, *a: Any, **k: Any) -> None:
        clock[0] += cost
        real(path, *a, **k)

    monkeypatch.setattr(os, "unlink", unlink)
    for cost, rests in ((0.0001, 0), (0.06, 5)):
        top = tmp_path / "top"
        for n in range(20):
            (top / "copy" / "node_modules" / f"m{n}").mkdir(parents=True)
            (top / "copy" / "node_modules" / f"m{n}" / "file").touch()
        cachedir.remove_dir(top, pace=cachedir.Pace())
        assert not top.exists() and len(slept) == rests, (cost, slept)


def test_a_resting_delete_takes_what_a_plain_one_takes(tmp_path: Path) -> None:
    """Read-only folders, links out, a tree deeper than it rests, a tag."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "work").touch()
    top = tmp_path / "top"
    deep = top.joinpath(*(f"l{n}" for n in range(cachedir.Pace.LEVELS + 8)))
    deep.mkdir(parents=True)
    (deep / "file").touch()
    tag(top / "l0" / "cache")
    (top / "link").symlink_to(outside, target_is_directory=True)
    shut = top / "l0" / "shut"
    shut.mkdir()
    (shut / "file").touch()
    shut.chmod(0o500)
    cachedir.remove_dir(top, pace=cachedir.Pace())
    assert not top.exists() and (outside / "work").is_file()


def test_what_was_read_before_is_remembered_within_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    """A million folders' worth would stay in the watcher's memory for a day."""
    monkeypatch.setattr(cachedir.ReadBefore, "MOST", 3)
    read = cachedir.ReadBefore()
    for n in range(10):
        read.add(bytes([n]))
    assert [n for n in range(10) if read.knows(bytes([n]))] == [0, 1, 2]
