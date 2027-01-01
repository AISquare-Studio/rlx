"""Tidy in a home that is a project itself, and on the largest scratch folders.

The captain and a Bossman work on a board of their own: a project whose root is rlx's home. The
accounts' cache lies in the home, so Tidy took every ended session's folder for a part of that
project and refused it, though its dry run and its first list promised it.

It makes rlx delete more on everyone's machine, so most of this is what stays.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import claude_accounts, paths
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo, TeamEvent
from aisquare.services import agent_tmp, tidy
from tests import test_tidy as by_id
from tests.test_tidy import BOARD, BY_ID, HOUR, aged, numbered, planned, rules, tag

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
        path = _ended_agents_temp()
    made = planned(tmp_path)
    assert rules(made)[path] == kind
    report = tidy.apply(made)
    assert path in [item.path for item in report.freed] and report.not_freed == []
    assert not path.exists()


def _ended_agents_temp() -> Path:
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
@pytest.mark.parametrize("stamp", ["none", "numbered ones listed long ago"])
def test_folders_by_id_get_the_same_list_and_the_same_day(tmp_path: Path, stamp: str) -> None:
    """In a home that is a project Tidy has freed none of them so far, so a pass says first what
    goes: one list for both kinds."""
    _home_row()
    old, new = BY_ID(ended=OLD), numbered(ended=OLD)
    for folder in (old, new):
        aged(folder, OLD)
    now = datetime.now(UTC)
    if stamp != "none":  # a 0.10.8 candidate had listed the numbered ones, and freed none
        tidy._write_stamp({"numbered_from": (now - DAY).isoformat()})
    first = tidy.periodic_pass(now)
    assert first is not None and old.is_dir() and (stamp != "none" or new.is_dir())
    said = tidy.first_list_path().read_text(encoding="utf-8")
    assert old.name in said and (stamp != "none" or new.parts[-1] in said)
    assert said.count(", over since ") == (2 if stamp == "none" else 1), "each by whose it is"
    for hours in (1, 23):
        assert tidy.periodic_pass(now + hours * HOUR) is not None and old.is_dir()
    assert tidy.disk_use(budget_s=30, now=now + 23.5 * HOUR).would_free > 0, "said until it goes"
    assert len(_said()) == 1
    assert tidy.periodic_pass(now + 24 * HOUR) is not None
    assert not old.exists() and not new.exists()


@pytest.mark.usefixtures("passes")
def test_a_home_that_becomes_a_project_later_gives_no_second_notice(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    assert tidy.periodic_pass(now) is not None
    _home_row()
    old = BY_ID(ended=OLD)
    aged(old, OLD)
    assert tidy.periodic_pass(now + 2 * HOUR) is not None
    assert not old.exists() and _said() == []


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
            assert "by_id_from" not in tidy.read_stamp()
