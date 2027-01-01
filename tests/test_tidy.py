"""``rlx tidy`` (#58, the owner's disk tidy): every rule, pinned in a sandbox.

Every test runs in the suite's isolated home (``isolated_home``, ``isolated_agent_home``), with
real git repositories under ``tmp_path``, fleet rows and board sessions in the sandbox store,
the running processes and the system temp directory behind seams pointed into ``tmp_path``.
:func:`planned` asserts every root a plan may delete under is in ``tmp_path``: nothing here
reads, let alone deletes, this machine's homes, trees, caches or temp directory.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import cachedir, claude_accounts, locking, paths, process_table
from aisquare.core.config import TidySettings
from aisquare.core.locking import holding
from aisquare.core.store import FLEET_HELD, store_session
from aisquare.models import EndedBy, FleetAgent, LaunchSpec, ProjectInfo, TeamSession
from aisquare.services import agent_tmp, tidy
from aisquare.services import fleet as fleet_service
from tests import test_fleet_service as fleet_suite
from tests.test_fleet_pause_resume import _claim
from tests.test_fleet_service import _add_task, _git, _stale_board_session

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason=(
        "POSIX file semantics (os.utime on links, symlinks, unlinking a held lock, sandbox paths "
        "past MAX_PATH), and rlx tidy deletes nothing on native Windows in 0.10.2 (manager "
        "#3647): tests/test_tidy_on_every_platform.py runs there"
    ),
)

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project

TAG = cachedir.SIGNATURE + b"\n# a cache, by its own word\n"
SYSTEM_TEMP_DIRS = tidy._system_temp_dirs
PERIODIC_PASS = tidy.periodic_pass
"""The real periodic job (#59), kept before the suite's fixture turns it off."""
"""The real lookup, kept before :func:`sandboxed` replaces it: asked only for a path."""
COMMAND_LINES = tidy._command_lines
"""The real reader, kept before the suite's fixture replaces it: run here only with a fake
runner, never the real ``ps``."""
BOARD = "prj_tidyboard0001"
"""The sandbox board a session's own row is on (:func:`session_dir`)."""
HOUR = timedelta(hours=1)


@pytest.fixture(autouse=True)
def board(tmp_path: Path) -> ProjectInfo:
    """The board the sessions' own rows are on: a sandbox project, no checkout."""
    root = tmp_path / "board"
    root.mkdir()
    with store_session() as store:
        return store.onboard_project(ProjectInfo(id=BOARD, root=root))


@pytest.fixture(autouse=True)
def sandboxed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """No process list and no system temp directory of this machine's: the running command
    lines are the test's (empty unless it adds one), and the system temp is ``tmp_path``'s."""
    running: list[str] = []
    system = tmp_path / "system-temp"
    system.mkdir(exist_ok=True)  # the suite's own fixture made it (no_tidy_of_the_machine)
    monkeypatch.setattr(tidy, "_command_lines", lambda: list(running))
    monkeypatch.setattr(tidy, "_system_temp_dirs", lambda: [system])
    yield running


NO_BACKGROUND_GIT = (("gc.auto", "0"), ("maintenance.auto", "false"))
"""Every git these tests start, theirs and rlx's: ``git commit`` (also ``fetch``, ``merge``,
...) otherwise leaves a detached ``git maintenance run --auto`` behind, which writes and removes
files in the test's repository while the test walks, ages and snapshots it (manager #4905)."""


@pytest.fixture(autouse=True)
def no_background_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """:data:`NO_BACKGROUND_GIT` as ``git -c`` on every git this process starts, through git's
    ``GIT_CONFIG_COUNT`` variables (added after any already set): the suite's ``_git``, a clone
    of a clone, and tidy's and reap's own git (``git_env`` keeps them) all inherit it."""
    count = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    for offset, (key, value) in enumerate(NO_BACKGROUND_GIT):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{count + offset}", key)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{count + offset}", value)
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(count + len(NO_BACKGROUND_GIT)))


def planned(tmp_path: Path) -> tidy.Plan:
    """``tidy.plan()``, once every root it may delete under is shown to be in the sandbox."""
    made = tidy.plan()
    roots = made.roots
    for root in (*roots.trees, *roots.temp, *roots.locks, *roots.checkouts):
        assert root.is_relative_to(tmp_path.resolve()), f"{root} is outside the sandbox"
    for item in made.items:
        assert item.path.resolve().is_relative_to(tmp_path.resolve()), item
    return made


def tag(directory: Path, *, files: int = 2) -> Path:
    """``directory`` made a tagged cache holding ``files`` small files."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / cachedir.TAG).write_bytes(TAG)
    for n in range(files):
        (directory / f"out-{n}.bin").write_bytes(b"x" * 4096)
    return directory


def aged(path: Path, ago: timedelta) -> None:
    """``path`` and every entry under it last changed ``ago``. An entry gone between the walk
    and its utime is skipped: CI's py3.11 shard met one at 9dba186f (manager #4905), most
    likely a file git's own background maintenance had removed (:func:`no_background_git`)."""
    when = time.time() - ago.total_seconds()
    for here, dirs, files in os.walk(path, topdown=False):
        for name in [*files, *dirs]:
            try:
                os.utime(Path(here) / name, (when, when), follow_symlinks=False)
            except FileNotFoundError:
                continue
    os.utime(path, (when, when))


def session_dir(
    slot: int = 2,
    session: str | None = None,
    *,
    ended: timedelta | None = 3 * HOUR,
    fleet_row: bool = True,
    ended_by: EndedBy | None = "stopped",
) -> Path:
    """A Claude session's temp under the accounts' temp root, as Claude Code lays it out under
    the ``CLAUDE_CODE_TMPDIR`` rlx gives a managed slot. ``ended``: how long ago its board row
    says it ended, its last hook then too (the current positive evidence tidy needs, review of
    #58 M1 and M-a); ``None``: no row and no word that it ended. ``fleet_row``: the fleet row
    that ran it, ended then ``ended_by`` (no row, or no cause: ``team prune``'s idleness end
    alone, which is no evidence, M2)."""
    name = session or str(uuid.uuid4())
    found = claude_accounts.tmp_root() / str(slot) / "claude-501" / "-Users-someone-code-repo"
    found = found / name
    (found / "scratchpad").mkdir(parents=True)
    (found / "scratchpad" / "notes.md").write_text("what the reviewer wrote\n", encoding="utf-8")
    if ended is not None:
        when = datetime.now(UTC) - ended
        with store_session() as store:
            store.upsert_session(
                TeamSession(
                    id=name,
                    project_id=BOARD,
                    role="reviewer",
                    started_at=when,
                    last_seen_at=when,
                    ended_at=when,
                )
            )
            # The explicit end tidy needs beside the board's (review of #58, M2): the fleet
            # row that ran it, stopped on rlx's word.
            if fleet_row:
                store.upsert_fleet_agent(
                    FleetAgent(
                        id=f"agt_{uuid.uuid4().hex[:26]}",
                        project_id=BOARD,
                        label=f"reviewer-ended-{name[:8]}",  # an agent of its own
                        role="reviewer",
                        pane_id="%8",
                        session_id=name,
                        cwd=found,
                        created_at=when - HOUR,
                        ended_at=when,
                        ended_by=ended_by,
                    )
                )
        assert stored_ended(name), "inserted ended: end_session would stamp now"
    return found


BY_ID = session_dir


class _Numbered(type(Path())):  # type: ignore[misc]
    """A numbered folder whose ``name`` is its session's id: the tests name rows, processes and
    held sessions by it."""

    @property
    def name(self) -> str:
        return str(self.__dict__.get("session") or super().name)


def numbered(slot: int = 2, session: str | None = None, **how: Any) -> Path:
    """:func:`session_dir`, where Claude Code makes it now (DK1): ``s/<number>``."""
    made = BY_ID(slot, session, **how)
    home = made.parent.parent / claude_accounts.SCRATCH
    home.mkdir(exist_ok=True)
    found = _Numbered(home / claude_accounts.scratch_number(made.name))
    made.rename(found)
    found.__dict__["session"] = made.name
    return found


def _of_a_session(test: Any) -> bool:
    """Whether ``test`` makes a session's folder, itself or through :func:`_marked_pair`."""
    return bool({"session_dir", "_marked_pair"} & {*test.__code__.co_names})


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    """Every test of a session's folder runs on both layouts: the same rules, word for word."""
    if _of_a_session(metafunc.function):
        metafunc.parametrize("layout", ["by id", "by number"], indirect=True)


@pytest.fixture(autouse=True)
def layout(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    """Where :func:`session_dir` makes a folder. These tests say hours where a numbered one asks
    a day, and free in the first pass, which only lists numbered ones: ``test_tidy_numbered``
    has the tests of both."""
    how = str(getattr(request, "param", "by id"))
    if how == "by number":
        monkeypatch.setattr(sys.modules[__name__], "session_dir", numbered)
        monkeypatch.setattr(tidy, "RESUMABLE", tidy.ENDED_IDLE)
        monkeypatch.setattr(tidy, "_listing_stage", lambda *_: "free")
    return how


def test_a_sessions_folder_is_made_in_both_layouts(layout: str) -> None:
    found = session_dir()
    number = claude_accounts.scratch_number(found.name)
    made = {"by id": found.name, "by number": f"{claude_accounts.SCRATCH}/{number}"}[layout]
    assert str(found).endswith(f"/{made}") and (found / "scratchpad" / "notes.md").is_file()
    here = [test for name, test in globals().items() if name.startswith("test_")]
    assert sum(map(_of_a_session, here)) >= 55, "the tests of a session's folder run on both"


def stored_ended(session: str) -> bool:
    with store_session() as store:
        found = store.get_session(session)
    return found is not None and found.ended_at is not None


def row(project: ProjectInfo, session: str, **fields: object) -> FleetAgent:
    """A fleet row naming ``session``, written to the sandbox store. ``created_at`` is set at
    the insert: an upsert never moves it (nor ``ended_by``, nor ``paused_at``)."""
    created = fields.pop("created_at", datetime.now(UTC) - 5 * HOUR)
    assert isinstance(created, datetime)
    agent = FleetAgent(
        id=f"agt_{uuid.uuid4().hex[:26]}",
        project_id=project.id,
        label=str(fields.pop("label", "reviewer-1")),
        role=str(fields.pop("role", "reviewer")),
        pane_id="%9",
        session_id=session,
        cwd=fields.pop("cwd", project.root),
        created_at=created,
        **fields,
    )
    with store_session() as store:
        return store.upsert_fleet_agent(agent)


def rules(made: tidy.Plan) -> dict[Path, str]:
    return {item.path: item.rule for item in made.items}


def every_path(root: Path) -> set[Path]:
    found = {root}
    for here, dirs, files in os.walk(root):
        found.update(Path(here) / name for name in (*dirs, *files))
    return found


UNPUSHED = "commits on no remote branch yet — push them, then reap again"
"""Reap's own words (``fleet._why_kept``) for a tree whose HEAD no remote branch has: what tidy
says of a session's worktree it keeps for that (hub #4443)."""


def _listed(repo: Path) -> set[Path]:
    """The trees ``git worktree list`` in ``repo`` names, resolved."""
    listed = _git("worktree", "list", "--porcelain", cwd=repo)
    return {
        Path(line.removeprefix("worktree ")).resolve()
        for line in listed.splitlines()
        if line.startswith("worktree ")
    }


# --- 1. live, paused and recently active sessions are untouched --------------------------------


def test_live_paused_running_and_recent_sessions_are_untouched_and_an_ended_one_is_not(
    tmp_path: Path, project: ProjectInfo, sandboxed: list[str]
) -> None:
    live, paused, running, recent, ended = (session_dir() for _ in range(5))
    row(project, live.name)
    # A pause's real shape (review #3696): its row ended ``stopped`` (stop()'s default), paused.
    row(
        project,
        paused.name,
        ended_at=datetime.now(UTC) - 3 * HOUR,
        ended_by="stopped",
        paused_at=datetime.now(UTC),
    )
    sandboxed.append(f"claude --session-id {running.name} --model opus")
    for directory in (live, paused, running, ended):
        tag(directory / "scratchpad" / "target")
        aged(directory, 3 * HOUR)
    tag(recent / "scratchpad" / "target")
    aged(recent, 30 * timedelta(minutes=1))

    made = planned(tmp_path)

    assert rules(made) == {ended / "scratchpad" / "target": tidy.SESSION_CACHE}
    report = tidy.apply(made)
    assert [item.path for item in report.freed] == [ended / "scratchpad" / "target"]
    for directory in (live, paused, running, recent):
        assert (directory / "scratchpad" / "target" / cachedir.TAG).is_file(), directory
    assert (ended / "scratchpad" / "notes.md").is_file(), "evidence stays for 7 days"


# --- 1b. an ended agent's tree, and the agent brought back ------------------------------------


@pytest.mark.parametrize("on", ["a detached HEAD", "its branch"])
def test_a_stopped_agents_unpushed_commit_keeps_its_tree_and_pushed_it_comes_back(
    tmp_path: Path,
    tmux: fleet_suite.FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    on: str,
) -> None:
    """Tidy never drops a commit that is nowhere else, whatever the tree is on. Pushed, the tree
    goes, and the agent restarts on the commit it was on: a reviewer's or a tester's could not,
    with no branch on its row."""
    fleet_suite._remote(project, tmp_path)
    agent = fleet_service.spawn(project, "reviewer", label="reviewer-x", worktree=True).agent
    if on == "a detached HEAD":
        _git("checkout", "-q", "--detach", cwd=agent.cwd)
    fleet_suite._commit(agent.cwd, "probe.txt")
    commit = _git("rev-parse", "HEAD", cwd=agent.cwd)
    was_on = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=agent.cwd)
    fleet_service.stop(project, "reviewer-x", force=True)

    made = planned(tmp_path)
    tidy.apply(made)

    assert (agent.cwd / "probe.txt").is_file()
    assert [kept.why for kept in made.kept if kept.path == agent.cwd] == [UNPUSHED]

    _git("push", "-q", "origin", "HEAD:refs/heads/feat/x", cwd=agent.cwd)
    tidy.apply(planned(tmp_path))
    assert not agent.cwd.exists()

    fleet_service.restart(project, "reviewer-x")

    assert _git("rev-parse", "HEAD", cwd=agent.cwd) == commit
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=agent.cwd) == was_on


#: What git can be in the middle of, with the commands that leave it there with nothing a status
#: shows ({patch}: one that does not apply; {other}: a commit of another branch), and those that
#: call it off.
_MIDDLES = {
    "rebase --autostash": ("rebase --autostash --exec false HEAD~2", "rebase --abort"),
    "rebase": ("rebase --exec false HEAD~2", "rebase --abort"),
    "git am": ("am {patch}", "am --abort"),
    "merge --autostash": ("merge --autostash -s ours --no-commit {other}", "merge --abort"),
    "merge --autostash --squash": (
        "merge --autostash --squash {other}; rm -q going.txt",
        "reset -q --hard; stash pop",
    ),
    "cherry-pick": ("cherry-pick HEAD", "cherry-pick --abort"),
    "cherry-pick of two, one committed by hand": (
        "cherry-pick HEAD HEAD~1; commit --allow-empty -m mine",
        "cherry-pick --quit",
    ),
    "revert": ("revert --no-commit HEAD~1", "revert --abort"),
    "bisect": ("bisect start HEAD HEAD~2", "bisect reset"),
}


@pytest.mark.parametrize("by", ["tidy", "reap"])
@pytest.mark.parametrize("way", list(_MIDDLES))
def test_an_ended_tree_git_is_in_the_middle_of_something_in_is_kept(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo, way: str, by: str
) -> None:
    """A rebase or a merge begun with ``--autostash`` holds the uncommitted changes in the
    tree's own git folder, where no status shows them and no ref does. Stopped on a pushed
    commit, the tree read clean and pushed: it was freed, and the changes went with it."""
    fleet_suite._remote(project, tmp_path)
    tree = fleet_service.spawn(project, "coder", label="coder-x").agent.cwd
    _commit(tree, "kept.txt")
    _commit(tree, "going.txt")
    (tree / "going.txt").write_text("the other branch's\n", encoding="utf-8")
    _git("commit", "-q", "-a", "-m", "other", cwd=tree)
    other = _git("rev-parse", "HEAD", cwd=tree)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=tree)
    _git("rm", "-q", "going.txt", cwd=tree)
    (tree / "here.txt").write_text("here\n", encoding="utf-8")
    _git("add", "here.txt", cwd=tree)
    _git("commit", "-q", "-m", "gone", cwd=tree)
    patch = tmp_path / "late.patch"
    patch.write_text(_git("format-patch", "-1", "--stdout", cwd=tree) + "\n", encoding="utf-8")
    kept = tree / "kept.txt"
    if "--autostash" in way:
        kept.write_text("an edit nobody committed\n", encoding="utf-8")
    begin, abort = (
        [step.split() for step in steps.format(patch=patch, other=other).split("; ")]
        for steps in _MIDDLES[way]
    )
    _git("push", "-q", "origin", "HEAD:refs/heads/feat/x", cwd=tree)
    # Named, as _git names itself: with nobody to commit as (a Linux runner), an am, a merge and a
    # commit stop before they begin. Unchecked: some of these are meant to stop part way.
    named = ["git", "-c", "user.email=fleet@test", "-c", "user.name=fleet"]
    for step in begin:
        subprocess.run([*named, *step], cwd=tree, capture_output=True, check=False)
    assert _git("status", "--porcelain", cwd=tree) == "", "the premise: it reads clean"
    _git("push", "-q", "origin", "HEAD:refs/heads/feat/y", cwd=tree)
    fleet_service.stop(project, "coder-x", force=True)

    if by == "tidy":
        made = planned(tmp_path)
        tidy.apply(made)
        why = _kept_why(made, tree)
    else:
        ((_, why),) = fleet_service.reap(project).worktrees_kept

    what = way if way == "git am" else way.split()[0]
    aside = ", with the uncommitted changes it set aside" if "--autostash" in way else ""
    assert why == f"a {what} is under way there{aside}: finish it or abort it, then reap again"
    for step in abort:
        _git(*step, cwd=tree)
    if aside:
        assert kept.read_text(encoding="utf-8") == "an edit nobody committed\n"
    else:
        assert fleet_service.reap(project).worktrees_removed == [tree], "called off, it goes"


# --- 2 and 3. checkouts in an ended session ---------------------------------------------------


def _scratch_worktree(repo: Path, where: Path) -> Path:
    _git("worktree", "add", "-q", "--detach", str(where), cwd=repo)
    return where


def test_a_scratch_worktree_with_an_unpushed_commit_is_kept_and_only_its_build_output_goes(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """A linked worktree holding a commit no ref has is kept by reap's rule (hub #4443), listed
    with its size and reap's own words; its untracked build output goes."""
    session = session_dir()
    checkout = _scratch_worktree(repo, session / "scratchpad" / "wt")
    (checkout / "probe.txt").write_text("a probe\n", encoding="utf-8")
    _git("add", "probe.txt", cwd=checkout)
    _git("commit", "-q", "-m", "only here", cwd=checkout)
    target = tag(checkout / "target")
    _git("config", "status.showUntrackedFiles", "no", cwd=checkout)  # hides nothing from tidy
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert rules(made) == {target: tidy.SESSION_CACHE}
    (kept,) = [k for k in made.kept if k.path == checkout]
    assert kept.rule == tidy.SESSION_CHECKOUT and kept.why == UNPUSHED
    assert kept.bytes is not None and kept.bytes > 0
    tidy.apply(made)
    assert not target.exists() and (checkout / "probe.txt").is_file()
    assert checkout.resolve() in _listed(repo)


def test_a_clean_scratch_worktree_on_the_default_branch_goes(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """The owner's middle rule (hub #4443) turned #3585's 'even a clean one is kept': a clean
    linked worktree whose HEAD the default branch holds has nothing only in it."""
    session = session_dir()
    checkout = _scratch_worktree(repo, session / "scratchpad" / "wt")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert rules(made) == {checkout: tidy.SESSION_CHECKOUT} and made.kept == []
    tidy.apply(made)
    assert not checkout.exists() and checkout.resolve() not in _listed(repo)


def test_a_scratch_checkout_with_a_tracked_change_is_kept(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    (repo / "kept.txt").write_text("v1\n", encoding="utf-8")
    _git("add", "kept.txt", cwd=repo)
    _git("commit", "-q", "-m", "a file", cwd=repo)
    session = session_dir()
    checkout = _scratch_worktree(repo, session / "scratchpad" / "wt")
    (checkout / "kept.txt").write_text("a mutant left in\n", encoding="utf-8")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert made.items == []
    assert [(k.path, k.why) for k in made.kept] == [(checkout, "uncommitted changes")]
    tidy.apply(made)
    assert (checkout / "kept.txt").read_text(encoding="utf-8") == "a mutant left in\n"


# --- F1 of #3507: a checkout whose repository goes with it keeps what no REMOTE has ------------


def _clone(repo: Path, where: Path) -> Path:
    """A clone of ``repo``'s bare remote at ``where``: its ``main`` is on the remote."""
    remote = repo.parent / "remote.git"
    if not remote.exists():
        _git("clone", "-q", "--bare", str(repo), str(remote), cwd=repo.parent)
    _git("clone", "-q", str(remote), str(where), cwd=repo.parent)
    return where


def _commit(checkout: Path, name: str) -> str:
    (checkout / name).write_text(f"{name}\n", encoding="utf-8")
    _git("add", name, cwd=checkout)
    _git("commit", "-q", "-m", name, cwd=checkout)
    return _git("rev-parse", "HEAD", cwd=checkout)


def _kept_why(made: tidy.Plan, path: Path) -> str:
    (why,) = [k.why for k in made.kept if k.path == path]
    return why


@pytest.mark.parametrize(
    "form", ["unpushed", "another branch", "a stash", "all on its remote", "8 days"]
)
def test_a_clone_in_a_session_is_never_deleted_whatever_it_holds(
    tmp_path: Path, repo: Path, form: str
) -> None:
    """Round 2's F1 forms, and the control that went then: every clone is kept now, with its size
    and the way to remove it by hand, and the session around it stays."""
    (repo / "tracked.txt").write_text("v1\n", encoding="utf-8")
    _git("add", "tracked.txt", cwd=repo)
    _git("commit", "-q", "-m", "tracked", cwd=repo)
    session = session_dir(ended=8 * timedelta(days=1) if form == "8 days" else 3 * HOUR)
    clone = _clone(repo, session / "scratchpad" / "clone")
    if form in ("unpushed", "8 days"):
        _commit(clone, "only-here.txt")
    elif form == "another branch":
        _git("switch", "-q", "-c", "side", cwd=clone)
        _commit(clone, "side.txt")
        _git("switch", "-q", "main", cwd=clone)
    elif form == "a stash":
        (clone / "tracked.txt").write_text("work in progress\n", encoding="utf-8")
        _git("stash", "-q", cwd=clone)
    aged(session, 8 * timedelta(days=1) if form == "8 days" else 3 * HOUR)
    before = every_path(clone)

    made = planned(tmp_path)
    tidy.apply(made)

    assert made.items == [] and _kept_why(made, clone) == tidy.NEVER_A_REPOSITORY
    assert every_path(clone) == before


def test_a_repository_inside_a_session_and_its_worktree_are_both_kept(
    tmp_path: Path, repo: Path
) -> None:
    session = session_dir(ended=8 * timedelta(days=1))
    inner = _clone(repo, session / "scratchpad" / "repo")
    tree = session / "scratchpad" / "wt"
    _git("worktree", "add", "-q", "-b", "feature", str(tree), cwd=inner)
    _commit(tree, "feature.txt")
    aged(session, 8 * timedelta(days=1))

    made = planned(tmp_path)

    assert made.items == []
    assert {inner, tree} <= {k.path for k in made.kept}


def test_a_commit_in_a_tests_clone_leaves_no_git_running_in_the_background(repo: Path) -> None:
    """The flake at 9dba186f (manager #4905), most likely this: a commit in a session's clone
    leaves git's detached ``maintenance run --auto`` (``gc --auto`` before git 2.29) behind, to
    write and remove files while :func:`aged` walks the clone. Under :func:`no_background_git`
    git starts neither."""
    clone = _clone(repo, session_dir() / "scratchpad" / "clone")
    for key, value in NO_BACKGROUND_GIT:
        assert _git("config", "--get", key, cwd=clone) == value
    traced = fleet_suite._git_in(
        clone, "commit", "-q", "--allow-empty", "-m", "traced", GIT_TRACE="1"
    )
    assert traced.returncode == 0, traced.stderr
    assert "commit" in traced.stderr  # the trace is on
    assert "maintenance run" not in traced.stderr and "gc --auto" not in traced.stderr


def test_aged_skips_an_entry_gone_since_the_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """:func:`aged` met a file git had removed between ``os.walk`` and ``os.utime`` (manager
    #4905): it ages the rest and skips that one."""
    folder = tmp_path / "aged"
    folder.mkdir()
    (folder / "kept.txt").write_text("kept\n", encoding="utf-8")
    walk = os.walk

    def walk_listing_a_gone_file(top: Path, topdown: bool = True) -> Iterator[Any]:
        for here, dirs, files in walk(top, topdown=topdown):
            yield here, dirs, [*files, "maintenance.lock"]

    monkeypatch.setattr(os, "walk", walk_listing_a_gone_file)

    aged(folder, 3 * HOUR)

    for path in (folder, folder / "kept.txt"):
        assert time.time() - path.stat().st_mtime > 2.9 * 3600, path


# --- the owner's middle rule (hub #4443): a session's LINKED worktrees go through git ---------


def _origin(repo: Path) -> Path:
    """``repo``'s ``origin``: a bare remote holding its ``main``."""
    remote = repo.parent / "origin.git"
    _git("clone", "-q", "--bare", str(repo), str(remote), cwd=repo.parent)
    _git("remote", "add", "origin", str(remote), cwd=repo)
    return remote


def _own_git_dir(tree: Path) -> Path:
    """A linked worktree's own git directory in its main repository (``.git/worktrees/<n>``)."""
    return Path(_git("rev-parse", "--absolute-git-dir", cwd=tree)).resolve()


def _outside_git(repo: Path) -> set[Path]:
    """Every path of the checkout ``repo`` but its ``.git``: what a removal must not touch."""
    return every_path(repo) - every_path(repo / ".git")


@pytest.mark.parametrize(
    "form",
    [
        "on the default branch",
        "on a remote branch alone",
        "with untracked build output",
        "with ignored files",
        "with a relative gitdir",
        "with its main named through a link",
        "named back through a link",
    ],
)
def test_a_clean_pushed_linked_worktree_of_an_ended_session_goes_through_git(
    tmp_path: Path, repo: Path, project: ProjectInfo, form: str
) -> None:
    """The owner's middle rule (hub #4443): a LINKED scratch worktree of an ended session that
    reap's rule keeps nothing in goes whole, its size on the dry run's list, by ``git worktree
    remove`` in its main repository: its own git directory there and its ``git worktree list``
    entry go with it. Its untracked CACHEDIR.TAG output is no work (reap frees it first, or git
    would refuse). The main checkout and the session's notes stay."""
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    if form == "on a remote branch alone":
        _origin(repo)
        _git("switch", "-q", "-c", "review", cwd=tree)
        _commit(tree, "review.txt")
        _git("push", "-q", "origin", "review", cwd=tree)
    elif form == "with untracked build output":
        tag(tree / "target")
        tag(tree / "build" / "out")  # a folder holding nothing but a cache is build output too
    elif form == "with ignored files":
        (repo / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
        (tree / "run.log").write_text("a test run's log\n", encoding="utf-8")
    elif form == "with a relative gitdir":
        (tree / ".git").write_text(
            f"gitdir: {os.path.relpath(_own_git_dir(tree), tree)}\n", encoding="utf-8"
        )
        assert _git("status", "--porcelain", cwd=tree) == ""
    elif form == "with its main named through a link":
        # The four-way check compares resolved paths (manager #4465 (a)).
        link = tmp_path / "repo-link"
        link.symlink_to(repo, target_is_directory=True)
        named = link / _own_git_dir(tree).relative_to(repo.resolve())
        (tree / ".git").write_text(f"gitdir: {named}\n", encoding="utf-8")
        assert _git("status", "--porcelain", cwd=tree) == ""
    elif form == "named back through a link":
        link = tmp_path / "session-link"
        link.symlink_to(session, target_is_directory=True)
        back = link / (tree / ".git").relative_to(session)
        (_own_git_dir(tree) / "gitdir").write_text(f"{back}\n", encoding="utf-8")
        assert tree.resolve() in _listed(repo)
    own = _own_git_dir(tree)
    aged(session, 3 * HOUR)
    main_before = _outside_git(repo)

    made = planned(tmp_path)

    assert rules(made) == {tree: tidy.SESSION_CHECKOUT}, made.kept
    assert tree not in {k.path for k in made.kept}
    report = tidy.apply(made)
    assert [item.path for item in report.freed] == [tree] and report.not_freed == []
    assert report.bytes == made.bytes > 0
    assert not tree.exists() and not own.exists()
    assert tree.resolve() not in _listed(repo)
    assert _outside_git(repo) == main_before
    assert (session / "scratchpad" / "notes.md").is_file()


def test_two_ended_sessions_worktrees_of_one_main_both_go_and_its_list_ends_clean(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """Manager #4465 (b): each removal and prune in the same main leaves the other's entry to
    its own turn; at the end the main lists itself alone, with nothing left to prune."""
    first, second = session_dir(), session_dir()
    trees = [
        _scratch_worktree(repo, first / "scratchpad" / "wt"),
        _scratch_worktree(repo, second / "scratchpad" / "wt-mut"),
    ]
    tag(trees[1] / "target")
    for session in (first, second):
        aged(session, 3 * HOUR)

    made = planned(tmp_path)
    report = tidy.apply(made)

    assert rules(made) == {tree: tidy.SESSION_CHECKOUT for tree in trees}
    assert sorted(item.path for item in report.freed) == sorted(trees)
    assert report.not_freed == [] and not any(tree.exists() for tree in trees)
    assert _listed(repo) == {repo.resolve()}
    assert _git("worktree", "prune", "--dry-run", "--verbose", cwd=repo) == ""
    assert not (repo / ".git" / "worktrees").exists() or not any(
        (repo / ".git" / "worktrees").iterdir()
    )


@pytest.mark.parametrize(
    ("holds", "why"),
    [
        ("an unpushed commit", UNPUSHED),
        ("a tracked change", "uncommitted changes"),
        ("an untracked file", "uncommitted changes"),
        ("an untracked file status hides", "uncommitted changes"),
        ("an untracked file beside build output", "uncommitted changes"),
        ("an ignored repository", fleet_service.NESTED_REPOSITORY),
    ],
)
def test_a_linked_worktree_holding_work_is_kept_and_named_in_reaps_words(
    tmp_path: Path, repo: Path, project: ProjectInfo, holds: str, why: str
) -> None:
    """Anything reap's rule keeps a tree for keeps a session's worktree, named with reap's own
    reason and its size; the real run leaves every file in it, and its worktree entry."""
    _commit(repo, "tracked.txt")
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    if holds == "an unpushed commit":
        _commit(tree, "only-here.txt")
    elif holds == "a tracked change":
        (tree / "tracked.txt").write_text("a mutant left in\n", encoding="utf-8")
    elif holds == "an untracked file status hides":
        _git("config", "status.showUntrackedFiles", "no", cwd=tree)
        (tree / "probe.txt").write_text("a probe\n", encoding="utf-8")
    elif holds == "an untracked file beside build output":
        tag(tree / "target")
        (tree / "probe.txt").write_text("a probe\n", encoding="utf-8")
    elif holds == "an ignored repository":
        (repo / ".git" / "info" / "exclude").write_text("inner/\n", encoding="utf-8")
        _git("init", "-q", str(tree / "inner"), cwd=tree)
    else:
        (tree / "probe.txt").write_text("a probe\n", encoding="utf-8")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert tree not in rules(made)
    (kept,) = [k for k in made.kept if k.path == tree]
    assert (kept.rule, kept.why) == (tidy.SESSION_CHECKOUT, why)
    assert kept.bytes is not None and kept.bytes > 0
    before = every_path(tree) - {tree / "target", *every_path(tree / "target")}
    tidy.apply(made)
    assert before <= every_path(tree) and tree.resolve() in _listed(repo)


@pytest.mark.parametrize("standalone", ["a clone", "a clone whose .git is a link", "a bare clone"])
def test_a_standalone_repository_is_kept_even_clean_and_pushed_beside_a_worktree_that_goes(
    tmp_path: Path, repo: Path, project: ProjectInfo, standalone: str
) -> None:
    """The ruling's other half (hub #4443): a STANDALONE repository is never deleted, however
    clean and pushed: a clone whose ``main`` is its remote's, one whose ``.git`` is a link, a
    bare one. Kept with :data:`tidy.NEVER_A_REPOSITORY`, every file of it left, while a linked
    worktree in the same session goes."""
    session = session_dir()
    scratchpad = session / "scratchpad"
    linked = _scratch_worktree(repo, scratchpad / "wt")
    if standalone == "a bare clone":
        found = scratchpad / "bare.git"
        _git("clone", "-q", "--bare", str(repo), str(found), cwd=tmp_path)
    else:
        found = _clone(repo, scratchpad / "clone")
        assert _git("status", "--porcelain", cwd=found) == ""
        assert _git("rev-parse", "HEAD", cwd=found) == _git("rev-parse", "origin/main", cwd=found)
    if standalone == "a clone whose .git is a link":
        elsewhere = tmp_path / "git-dirs" / "clone.git"
        elsewhere.parent.mkdir()
        (found / ".git").rename(elsewhere)
        (found / ".git").symlink_to(elsewhere, target_is_directory=True)
        assert _git("status", "--porcelain", cwd=found) == ""
    aged(session, 3 * HOUR)
    before = every_path(found)

    made = planned(tmp_path)
    tidy.apply(made)

    assert rules(made) == {linked: tidy.SESSION_CHECKOUT}
    assert _kept_why(made, found) == tidy.NEVER_A_REPOSITORY
    assert every_path(found) == before and not linked.exists()


@pytest.mark.parametrize("state", ["live", "paused", "running", "recently active"])
def test_a_live_paused_running_or_recent_sessions_worktree_is_untouched(
    tmp_path: Path, repo: Path, project: ProjectInfo, sandboxed: list[str], state: str
) -> None:
    """Liveness as for every session rule: a worktree in a session a live or paused row in any
    project names, a running process names, or that moved in the last 2 h, is not looked at; an
    ended session's beside it goes."""
    held, ended = session_dir(), session_dir()
    kept = _scratch_worktree(repo, held / "scratchpad" / "wt")
    gone = _scratch_worktree(repo, ended / "scratchpad" / "wt")
    if state == "live":
        row(project, held.name)
    elif state == "paused":
        row(
            project,
            held.name,
            ended_at=datetime.now(UTC) - 3 * HOUR,
            ended_by="stopped",
            paused_at=datetime.now(UTC),
        )
    elif state == "running":
        sandboxed.append(f"claude --resume {held.name}")
    aged(held, 30 * timedelta(minutes=1) if state == "recently active" else 3 * HOUR)
    aged(ended, 3 * HOUR)
    before = every_path(kept)

    made = planned(tmp_path)
    tidy.apply(made)

    assert rules(made) == {gone: tidy.SESSION_CHECKOUT}
    assert kept not in {k.path for k in made.kept}
    assert every_path(kept) == before and kept.resolve() in _listed(repo)
    assert not gone.exists()


@pytest.mark.parametrize("how", ["a row takes it up", "its process runs", "it writes again"])
def test_a_session_taken_up_after_the_plan_keeps_its_worktree(
    tmp_path: Path, project: ProjectInfo, repo: Path, sandboxed: list[str], how: str
) -> None:
    """Liveness asked again just before ``git worktree remove`` (``tidy._guarded``)."""
    ended = session_dir()
    tree = _scratch_worktree(repo, ended / "scratchpad" / "wt")
    aged(ended, 3 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {tree: tidy.SESSION_CHECKOUT}

    if how == "a row takes it up":
        row(project, ended.name)
    elif how == "its process runs":
        sandboxed.append(f"claude --session-id {ended.name}")
    else:
        with store_session() as store:
            store.upsert_session(
                TeamSession(
                    id=ended.name,
                    project_id=BOARD,
                    role="reviewer",
                    started_at=datetime.now(UTC),
                    last_seen_at=datetime.now(UTC),
                )
            )
    report = tidy.apply(made)

    assert report.freed == []
    assert [(i.path, why) for i, why in report.not_freed] == [
        (tree, "skipped: the session is no longer ended")
    ]
    assert tree.is_dir() and tree.resolve() in _listed(repo)


# --- round 2 (review #4577): what git status is told not to see, and refs a tree keeps alone ---


def _hiding_fsmonitor(tree: Path, where: Path) -> Path:
    """A file-system monitor hook for ``tree`` that says nothing ever changed, counting each run
    in the file it returns: git's status then shows no edit at all."""
    runs = where / "fsmonitor-runs"
    hook = where / "fsmonitor-hook"
    hook.write_text(f"#!/bin/sh\necho ran >> '{runs}'\nprintf 'token\\0'\n", encoding="utf-8")
    hook.chmod(0o755)
    _git("config", "core.fsmonitor", str(hook), cwd=tree)
    _git("update-index", "--fsmonitor", cwd=tree)
    _git("status", "--porcelain", cwd=tree)  # the monitor's token is in the index now
    return runs


def _hide_an_edit(repo: Path, tree: Path, how: str, tmp_path: Path) -> None:
    """Edit ``tree``'s tracked ``tracked.txt`` (or not, for the forms that hide nothing) where
    ``git status`` is told not to look, and show that a plain status sees nothing."""
    target = tree / "tracked.txt"
    if how.startswith("an assume-unchanged"):
        _git("update-index", "--assume-unchanged", "tracked.txt", cwd=tree)
    elif how.startswith("a skip-worktree"):
        _git("update-index", "--skip-worktree", "tracked.txt", cwd=tree)
    elif how == "core.ignoreStat's marks":
        _git("config", "core.ignoreStat", "true", cwd=repo)
        aged(target, HOUR)
        _git("add", "tracked.txt", cwd=tree)  # rewritten with the setting on: marked
        assert _git("ls-files", "-v", "tracked.txt", cwd=tree).startswith("h ")
    elif how == "a file-system monitor that says nothing changed":
        _hiding_fsmonitor(tree, tmp_path)
    if how == "a skip-worktree path with nothing there":
        target.unlink()  # a sparse checkout's: nothing on disk to lose
    elif not how.endswith("no edit"):
        target.write_text("an edit status cannot see\n", encoding="utf-8")
    assert _git("status", "--porcelain", cwd=tree) == "", how


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("an assume-unchanged edit", fleet_service.UNSEEN_EDITS),
        ("a skip-worktree edit", fleet_service.UNSEEN_EDITS),
        ("core.ignoreStat's marks", fleet_service.UNSEEN_EDITS),
        ("a file-system monitor that says nothing changed", "uncommitted changes"),
        ("an assume-unchanged mark, no edit", None),
        ("a skip-worktree path with nothing there", None),
    ],
)
def test_a_tracked_edit_git_status_is_told_not_to_see_keeps_a_session_worktree(
    tmp_path: Path, repo: Path, project: ProjectInfo, how: str, why: str | None
) -> None:
    """Review #4577, MAJOR 1: an edit hidden from ``git status`` (and so from ``git worktree
    remove``'s own check) read clean, and went with the tree. Reap's rule now looks past an
    assume-unchanged mark by a forced refresh in the tree, keeps a tree with a skip-worktree
    file on disk, and turns any file-system monitor off, so the edit it hid shows as a change.
    A mark that hides no edit, and a sparse path with nothing there, keep nothing."""
    _commit(repo, "tracked.txt")
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    _hide_an_edit(repo, tree, how, tmp_path)
    aged(session, 3 * HOUR)
    marks = _git("ls-files", "-v", cwd=tree)  # plain git: a monitor's hook runs for it
    runs = tmp_path / "fsmonitor-runs"
    ran_before = runs.read_text(encoding="utf-8") if runs.exists() else ""

    made = planned(tmp_path)
    tidy.apply(made)

    if why is None:
        assert rules(made) == {tree: tidy.SESSION_CHECKOUT} and not tree.exists()
        return
    # The monitor is never asked, nor its hook run, by anything tidy or reap does.
    assert (runs.read_text(encoding="utf-8") if runs.exists() else "") == ran_before
    assert made.items == [] and _kept_why(made, tree) == why
    assert (tree / "tracked.txt").read_text(encoding="utf-8") == "an edit status cannot see\n"
    assert tree.resolve() in _listed(repo) and _git("ls-files", "-v", cwd=tree) == marks


@pytest.mark.parametrize(
    "how", ["an assume-unchanged edit", "a skip-worktree edit", "core.ignoreStat's marks"]
)
def test_reap_keeps_an_ended_agents_tree_with_an_edit_status_is_told_not_to_see(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo, how: str
) -> None:
    """The same rule in reap itself: ``fleet._why_kept`` is reap's, and reap deleted the edit."""
    _commit(project.root, "tracked.txt")
    agent = _ended_coder(project, "coder-hidden")
    _hide_an_edit(project.root, agent.cwd, how, tmp_path)
    marks = _git("ls-files", "-v", cwd=agent.cwd)

    report = fleet_service.reap(project)

    assert _git("ls-files", "-v", cwd=agent.cwd) == marks, "reap wrote the marks away"

    assert agent.cwd not in report.worktrees_removed
    assert (agent.cwd, fleet_service.UNSEEN_EDITS) in report.worktrees_kept
    assert (agent.cwd / "tracked.txt").read_text(encoding="utf-8") == "an edit status cannot see\n"


def _marked_pair(repo: Path) -> tuple[Path, Path]:
    """Two ended sessions' worktrees with ``tracked.txt`` marked assume-unchanged: the first
    edited under its mark, the second not."""
    _commit(repo, "tracked.txt")
    edited = _scratch_worktree(repo, session_dir() / "scratchpad" / "wt")
    unedited = _scratch_worktree(repo, session_dir() / "scratchpad" / "wt")
    for tree in (edited, unedited):
        _git("update-index", "--assume-unchanged", "tracked.txt", cwd=tree)
        aged(tree.parent.parent, 3 * HOUR)
    (edited / "tracked.txt").write_text("an edit status cannot see\n", encoding="utf-8")
    return edited, unedited


def _index_state(tree: Path) -> tuple[bytes, int, str]:
    """``tree``'s index as a judge must leave it: its bytes, its mtime, and its marks."""
    index = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree)) / "index"
    return index.read_bytes(), index.stat().st_mtime_ns, _git("ls-files", "-v", cwd=tree)


def test_judging_a_hidden_edit_never_writes_the_trees_index(
    tmp_path: Path, repo: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #4652, round 3: the forced refresh ran on the real index, and on an edited file it
    cleared the person's assume-unchanged mark and wrote the index though it failed: the tree,
    kept, then gave its hidden edit to the next ``commit -a``. It runs on a throwaway copy now:
    each tree's index keeps its bytes, its mtime and its marks, the edited tree is kept, the
    unedited one goes, and no copy is left behind."""
    edited, unedited = _marked_pair(repo)
    before = {tree: _index_state(tree) for tree in (edited, unedited)}
    temp = tmp_path / "rlx-process-temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    made_in: list[str] = []
    real_folder = tempfile.TemporaryDirectory

    def folder(**kwargs: Any) -> tempfile.TemporaryDirectory[str]:
        made_in.append(str(kwargs.get("dir")))
        assert str(kwargs.get("prefix")) == fleet_service.INDEX_COPY_PREFIX
        return real_folder(**kwargs)

    monkeypatch.setattr(tempfile, "TemporaryDirectory", folder)

    made = planned(tmp_path)

    assert rules(made) == {unedited: tidy.SESSION_CHECKOUT}
    assert _kept_why(made, edited) == fleet_service.UNSEEN_EDITS
    for tree, state in before.items():
        assert _index_state(tree) == state, tree
        assert state[2].startswith("h tracked.txt")
    # Round 4: each copy is made in rlx's own temp root, under a name it can be found by, and
    # removed; none in the process's temp folder.
    assert made_in == [str(paths.agent_tmp_root())] * 2
    assert not list(paths.agent_tmp_root().glob(f"{fleet_service.INDEX_COPY_PREFIX}*"))
    assert list(temp.iterdir()) == []
    tidy.apply(made)
    assert _index_state(edited) == before[edited] and not unedited.exists()
    assert (edited / "tracked.txt").read_text(encoding="utf-8") == "an edit status cannot see\n"


@pytest.mark.parametrize("marked_by", ["update-index --assume-unchanged", "core.ignoreStat"])
def test_a_secret_hidden_by_assume_unchanged_stays_hidden_through_every_look(
    tmp_path: Path, repo: Path, project: ProjectInfo, marked_by: str
) -> None:
    """Tester #4662's repro, in rlx: ``local.cfg`` marked assume-unchanged holds a password
    written under the mark. Round 2's refresh of the real index cleared the mark on the first
    look, so ``git status`` showed the edit and the next ``commit -a`` took it, and every later
    look said "uncommitted changes". Two plans (``--dry-run``, the watcher's pass, the Doctor's
    row) and the real run now each keep the tree as UNSEEN_EDITS, and the person's git still
    shows nothing."""
    _commit(repo, "local.cfg")
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    if marked_by == "core.ignoreStat":
        _git("config", "core.ignoreStat", "true", cwd=repo)
        aged(tree / "local.cfg", HOUR)
        _git("add", "local.cfg", cwd=tree)
    else:
        _git("update-index", "--assume-unchanged", "local.cfg", cwd=tree)
    (tree / "local.cfg").write_text("password=hunter2\n", encoding="utf-8")
    aged(session, 3 * HOUR)
    assert _git("ls-files", "-v", "local.cfg", cwd=tree) == "h local.cfg"
    assert _git("status", "--porcelain", cwd=tree) == ""

    looks = [planned(tmp_path), planned(tmp_path)]
    report = tidy.apply(looks[-1])

    for made in looks:
        assert made.items == [] and _kept_why(made, tree) == fleet_service.UNSEEN_EDITS
    assert [(k.path, k.why) for k in report.kept if k.path == tree] == [
        (tree, fleet_service.UNSEEN_EDITS)
    ]
    assert _git("ls-files", "-v", "local.cfg", cwd=tree) == "h local.cfg"
    assert _git("status", "--porcelain", cwd=tree) == ""
    assert (tree / "local.cfg").read_text(encoding="utf-8") == "password=hunter2\n"


def test_judging_a_hidden_edit_takes_no_index_lock_even_while_another_git_holds_it(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """Round 3: the refresh took the tree's ``index.lock`` outside reap's branch lock (the
    respawn checkout #259 round 20 saw fail). Reap's rule never takes it now: with a lock
    another git holds in each tree, the edited tree is still judged kept and the unedited one
    clean, and each lock and index is left exactly as it was."""
    edited, unedited = _marked_pair(repo)
    held: dict[Path, tuple[Path, tuple[bytes, int, str]]] = {}
    for tree in (edited, unedited):
        lock = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree)) / "index.lock"
        lock.write_bytes(b"another git's\n")
        held[tree] = (lock, _index_state(tree))

    assert fleet_service._why_kept(repo, edited, "main") == fleet_service.UNSEEN_EDITS
    assert fleet_service._why_kept(repo, unedited, "main") is None
    for tree, (lock, state) in held.items():
        assert lock.read_bytes() == b"another git's\n", tree
        assert _index_state(tree) == state, tree


def _no_index_copy_folder(**_kwargs: Any) -> tempfile.TemporaryDirectory[str]:
    raise OSError(28, "No space left on device")


def test_a_copy_folder_that_cannot_be_made_keeps_the_tree_and_reap_carries_on(
    tmux: object, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review #4694, round 4: an ``OSError`` making the index copy's folder (the temp folder
    gone, unwritable, the disk full) escaped reap's rule, and reap, which catches FleetError
    alone, stopped mid-loop. Now the check fails closed: the marked tree is kept, said, and
    reap goes on to remove the clean tree after it."""
    _commit(project.root, "tracked.txt")
    marked = _ended_coder(project, "coder-marked")
    _git("update-index", "--assume-unchanged", "tracked.txt", cwd=marked.cwd)
    clean = _ended_coder(project, "coder-clean")
    monkeypatch.setattr(tempfile, "TemporaryDirectory", _no_index_copy_folder)

    report = fleet_service.reap(project)

    assert (marked.cwd, fleet_service.UNSEEN_EDITS) in report.worktrees_kept
    assert clean.cwd in report.worktrees_removed and not clean.cwd.exists()
    assert marked.cwd.is_dir()


def test_a_copy_folder_that_cannot_be_made_keeps_a_session_worktree_and_the_plan_goes_on(
    tmp_path: Path, repo: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    edited, unedited = _marked_pair(repo)
    monkeypatch.setattr(tempfile, "TemporaryDirectory", _no_index_copy_folder)

    made = planned(tmp_path)

    assert made.items == []
    assert _kept_why(made, unedited) == _kept_why(made, edited) == fleet_service.UNSEEN_EDITS


def _shared_indexes(tree: Path) -> set[str]:
    git_dir = Path(_git("rev-parse", "--absolute-git-dir", cwd=tree))
    return {path.name for path in git_dir.glob("sharedindex.*")}


def test_a_split_index_is_judged_on_its_copy_and_writes_no_shared_index(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """Review #4694's scratch shape, in the suite: worktrees whose index is split, in a
    repository set to split it (``core.splitIndex``). The copy reads its base from the git dir;
    ``core.splitIndex=false`` on the refresh writes the copy whole, so no new shared index lands
    in the real git dir. The edited tree is kept, the unedited one goes, and each index keeps
    its bytes, mtime and marks."""
    edited, unedited = _marked_pair(repo)
    _git("config", "core.splitIndex", "true", cwd=repo)
    for tree in (edited, unedited):
        _git("update-index", "--split-index", cwd=tree)
        assert _shared_indexes(tree), "the index is split"
    # Every index write splits anew (git-config: 0 always writes a new shared index): a refresh
    # writing the copy split would put a new shared index in the real git dir.
    _git("config", "splitIndex.maxPercentChange", "0", cwd=repo)
    before = {tree: (_index_state(tree), _shared_indexes(tree)) for tree in (edited, unedited)}

    made = planned(tmp_path)

    assert rules(made) == {unedited: tidy.SESSION_CHECKOUT}
    assert _kept_why(made, edited) == fleet_service.UNSEEN_EDITS
    for tree, (state, shared) in before.items():
        assert (_index_state(tree), _shared_indexes(tree)) == (state, shared), tree
    tidy.apply(made)
    assert not unedited.exists() and _index_state(edited) == before[edited][0]


@pytest.mark.parametrize("sparse_index", [False, True], ids=["cone", "cone, sparse index"])
def test_a_sparse_checkouts_skipped_paths_hide_nothing_but_a_file_written_there_keeps_it(
    tmp_path: Path, repo: Path, project: ProjectInfo, sparse_index: bool
) -> None:
    """Review #4694's other shape: a sparse checkout's skip-worktree paths with nothing on disk
    hide nothing, so its tree goes; a file written at such a path keeps the tree."""
    for name in ("inside/kept.txt", "outside/skipped.txt"):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text(f"{name}\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "two folders", cwd=repo)
    sparse, written = session_dir(), session_dir()
    trees = [_scratch_worktree(repo, s / "scratchpad" / "wt") for s in (sparse, written)]
    for tree in trees:
        flags = ["--sparse-index"] if sparse_index else []
        _git("sparse-checkout", "set", "--cone", *flags, "inside", cwd=tree)
        assert not (tree / "outside").exists()
    (trees[1] / "outside").mkdir()
    (trees[1] / "outside" / "skipped.txt").write_text("written by hand\n", encoding="utf-8")
    for session in (sparse, written):
        aged(session, 3 * HOUR)

    made = planned(tmp_path)
    tidy.apply(made)

    assert rules(made) == {trees[0]: tidy.SESSION_CHECKOUT} and not trees[0].exists()
    assert _kept_why(made, trees[1]) in (fleet_service.UNSEEN_EDITS, "uncommitted changes")
    assert (trees[1] / "outside" / "skipped.txt").read_text(encoding="utf-8") == (
        "written by hand\n"
    )


@pytest.mark.parametrize("ref", ["refs/worktree/keep", "refs/bisect/bad", "refs/rewritten/onto"])
def test_a_worktree_whose_own_ref_alone_reaches_a_commit_is_kept(
    tmp_path: Path, repo: Path, project: ProjectInfo, ref: str
) -> None:
    """Review #4577, MINOR 4: a worktree's own refs go with it. One that points at a commit no
    shared ref or remote reaches keeps the tree, though its HEAD is back on the default branch;
    one at a commit a branch holds keeps nothing."""
    ended, control = session_dir(), session_dir()
    tree = _scratch_worktree(repo, ended / "scratchpad" / "wt")
    _commit(tree, "only-here.txt")
    _git("update-ref", ref, "HEAD", cwd=tree)
    _git("checkout", "-q", "--detach", "main", cwd=tree)
    shared = _scratch_worktree(repo, control / "scratchpad" / "wt")
    _git("update-ref", ref, "main", cwd=shared)
    for session in (ended, control):
        aged(session, 3 * HOUR)

    made = planned(tmp_path)
    tidy.apply(made)

    assert rules(made) == {shared: tidy.SESSION_CHECKOUT} and not shared.exists()
    assert _kept_why(made, tree) == fleet_service.OWN_REF.format(ref=ref)
    assert tree.resolve() in _listed(repo)
    assert _git("rev-parse", "--verify", "--quiet", ref, cwd=tree)


def test_reap_keeps_an_ended_agents_tree_whose_own_ref_alone_reaches_a_commit(
    tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = _ended_coder(project, "coder-bisecting")
    alone = _git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "on no branch", cwd=agent.cwd)
    _git("update-ref", "refs/bisect/bad", alone, cwd=agent.cwd)

    report = fleet_service.reap(project)

    assert agent.cwd not in report.worktrees_removed
    assert (agent.cwd, fleet_service.OWN_REF.format(ref="refs/bisect/bad")) in (
        report.worktrees_kept
    )


def test_removing_a_worktree_leaves_every_other_worktrees_entry_in_its_main(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """Review #4577, MINOR 3: no ``git worktree prune``. The main may be any repository on the
    machine, and another worktree of it whose folder is away (an unplugged disk's) keeps its
    entry, its HEAD and its reflog: only the tree tidy removes loses its own."""
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    away = _scratch_worktree(repo, tmp_path / "on-an-unplugged-disk")
    away_entry = _own_git_dir(away)
    shutil.rmtree(away)
    assert "prunable" in _git("worktree", "list", "--porcelain", cwd=repo)
    aged(session, 3 * HOUR)

    made = planned(tmp_path)
    tidy.apply(made)

    assert not tree.exists() and tree.resolve() not in _listed(repo)
    assert away.resolve() in _listed(repo) and (away_entry / "HEAD").is_file()


def test_tidys_help_says_a_removed_worktree_takes_its_ignored_files() -> None:
    """Review #4577, MINOR 5: reap's rule lets git-ignored files go with a tree; said."""
    shown = CliRunner().invoke(app, ["tidy", "--help"], env={"COLUMNS": "200"})
    assert shown.exit_code == 0, shown.output
    said = " ".join(shown.output.split())
    assert "A worktree that goes takes its git-ignored files with it" in said, said
    assert "a clone is never deleted" in said


def test_a_worktree_whose_main_repository_is_gone_is_kept(tmp_path: Path) -> None:
    """Only ``git worktree remove`` in its main removes a worktree: with the main gone there is
    nothing to ask, so it stays, said so, and tidy deletes none of it itself."""
    main = tmp_path / "gone-main"
    main.mkdir()
    _git("init", "-q", "-b", "main", cwd=main)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=main)
    session = session_dir()
    tree = _scratch_worktree(main, session / "scratchpad" / "wt")
    shutil.rmtree(main)
    aged(session, 3 * HOUR)
    before = every_path(tree)

    made = planned(tmp_path)
    tidy.apply(made)

    assert made.items == [] and _kept_why(made, tree) == tidy.MAIN_GONE
    assert every_path(tree) == before


@pytest.mark.parametrize(
    "points",
    [
        "outside any .git/worktrees",
        "at a submodule's git dir",
        "into a main that is no repository",
        "into a main that forgot it",
        "at another tree's entry",
    ],
)
def test_a_gitdir_that_is_no_worktree_of_a_real_main_repository_is_kept(
    tmp_path: Path, repo: Path, points: str
) -> None:
    """A ``.git`` file is a worktree only where a main repository's ``.git/worktrees`` holds it
    and git, asked in that main, lists it: any other is kept, said so, and every file stays."""
    session = session_dir()
    tree = session / "scratchpad" / "wt"
    if points in ("into a main that forgot it", "at another tree's entry"):
        _scratch_worktree(repo, tree)
        if points == "into a main that forgot it":
            shutil.rmtree(_own_git_dir(tree))
        else:
            other = _scratch_worktree(repo, tmp_path / "other-wt")
            (tree / ".git").write_text(f"gitdir: {_own_git_dir(other)}\n", encoding="utf-8")
    else:
        tree.mkdir(parents=True)
        if points == "outside any .git/worktrees":
            own = tmp_path / "elsewhere" / "wt"
        elif points == "at a submodule's git dir":
            own = repo / ".git" / "modules" / "wt"
        else:
            own = tmp_path / "not-a-repo" / ".git" / "worktrees" / "wt"
        own.mkdir(parents=True)
        (own / "gitdir").write_text(f"{tree / '.git'}\n", encoding="utf-8")
        (tree / ".git").write_text(f"gitdir: {own}\n", encoding="utf-8")
        (tree / "work.txt").write_text("work\n", encoding="utf-8")
    aged(session, 3 * HOUR)
    before = every_path(tree)

    made = planned(tmp_path)
    tidy.apply(made)

    assert made.items == [] and _kept_why(made, tree) == tidy.NOT_A_WORKTREE
    assert every_path(tree) == before


def test_a_worktree_its_main_has_locked_is_kept(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    _git("worktree", "lock", "--reason", "a person holds it", str(tree), cwd=repo)
    aged(session, 3 * HOUR)

    made = planned(tmp_path)
    tidy.apply(made)

    assert made.items == [] and _kept_why(made, tree) == tidy.WORKTREE_LOCKED
    assert tree.is_dir() and tree.resolve() in _listed(repo)


def test_a_worktree_git_refuses_after_the_plan_is_kept_in_gits_words(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    """Locked between the plan and the real run: git refuses, tidy says so in git's words, and
    no delete of tidy's own takes its place (never rmtree, hub #4443 (e))."""
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    tag(tree / "target")
    aged(session, 3 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {tree: tidy.SESSION_CHECKOUT}
    _git("worktree", "lock", "--reason", "a person holds it", str(tree), cwd=repo)
    before = every_path(tree) - every_path(tree / "target")

    report = tidy.apply(made)

    assert report.freed == []
    [(item, why)] = report.not_freed
    assert item.path == tree and why.startswith("git worktree remove refused: ")
    assert "locked" in why, why
    # Its build output went before git refused: said, not lost from the report (review NIT).
    assert why.endswith("; its build output went first: target") and not (tree / "target").exists()
    assert every_path(tree) == before and tree.resolve() in _listed(repo)


def test_tidy_removes_a_worktree_by_git_alone_and_keeps_it_when_git_refuses(
    tmp_path: Path, repo: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE removal is ``git worktree remove <tree>`` in its main repository, never forced: when
    git says no, the tree stays whole and the report says git's words."""
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    aged(session, 3 * HOUR)
    real = fleet_service._git
    asked: list[tuple[Path, tuple[str, ...]]] = []

    def refusing(cwd: Path, *args: str) -> fleet_service._GitResult:
        if args[:2] == ("worktree", "remove"):
            asked.append((cwd, args))
            return fleet_service._GitResult(128, "", "fatal: refused, for the test\n")
        return real(cwd, *args)

    monkeypatch.setattr(fleet_service, "_git", refusing)
    made = planned(tmp_path)
    before = every_path(tree)

    report = tidy.apply(made)

    assert asked == [(repo.resolve(), ("worktree", "remove", str(tree)))]
    assert [(i.path, why) for i, why in report.not_freed] == [
        (tree, "git worktree remove refused: fatal: refused, for the test")
    ]
    assert every_path(tree) == before and tree.resolve() in _listed(repo)


def test_tidy_judges_a_worktree_by_reaps_own_rule_never_a_copy(
    tmp_path: Path, repo: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``fleet._why_kept`` itself decides, asked against the worktree's main repository and the
    branch reap judges by there: what it says keeps the tree, in its words, at the plan and
    again just before git removes it."""
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    aged(session, 3 * HOUR)
    asked: list[tuple[Path, Path, str]] = []
    verdict: list[str | None] = ["reap keeps it, for the test"]

    def reaps(root: Path, at: Path, default: str) -> str | None:
        asked.append((root, at, default))
        return verdict[0]

    monkeypatch.setattr(fleet_service, "_why_kept", reaps)

    kept = planned(tmp_path)
    assert kept.items == [] and _kept_why(kept, tree) == "reap keeps it, for the test"
    assert asked == [(repo.resolve(), tree, "main")]

    verdict[0] = None
    made = planned(tmp_path)
    assert rules(made) == {tree: tidy.SESSION_CHECKOUT}
    verdict[0] = "reap changed its mind, for the test"
    report = tidy.apply(made)
    assert [(i.path, why) for i, why in report.not_freed] == [
        (tree, "reap changed its mind, for the test")
    ]
    assert tree.is_dir() and tree.resolve() in _listed(repo)


def test_a_report_only_tidy_lists_a_worktree_and_removes_nothing(
    tmp_path: Path, repo: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Native Windows reports only (manager #3647): the worktree is on the list, and stays."""
    monkeypatch.setattr(tidy, "DELETES", False)
    session = session_dir()
    tree = _scratch_worktree(repo, session / "scratchpad" / "wt")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)
    report = tidy.apply(made)

    assert rules(made) == {tree: tidy.SESSION_CHECKOUT}
    assert report.freed == [] and report.not_freed == [(made.items[0], tidy.REPORTS_ONLY)]
    assert tree.is_dir() and tree.resolve() in _listed(repo)


def test_a_session_worktree_freed_counts_as_a_worktree_on_the_receipt() -> None:
    report = tidy.PassReport(
        at=datetime.now(UTC),
        freed_bytes=3 * 10**9,
        freed={tidy.SESSION_CHECKOUT: 2, tidy.ENDED_WORKTREE: 1, tidy.SESSION_CACHE: 1},
        not_freed=0,
        kept=0,
    )
    assert tidy.receipt_text(report) == "tidy freed 3.0 GB: 3 worktrees, 1 session temp path"


# --- C2 of review #3522: a tag never authorises a root, nor anything holding a .git ----------


@pytest.mark.parametrize("by", ["CARGO_TARGET_DIR=scratchpad", "UV_CACHE_DIR=scratchpad"])
def test_a_tagged_scratchpad_authorises_nothing_and_hides_no_checkout(
    tmp_path: Path, repo: Path, by: str
) -> None:
    """A build pointed at the scratchpad tags its root: the tag is ignored, said apart from what
    is kept, and the checkouts in it are found and kept."""
    session = session_dir()
    scratchpad = tag(session / "scratchpad", files=1)
    unpushed = _clone(repo, scratchpad / "unpushed")
    _commit(unpushed, "only-here.txt")
    clean = _clone(repo, scratchpad / "clean")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert made.items == [], by
    assert {unpushed, clean} <= {k.path for k in made.kept}
    assert scratchpad in made.ignored and scratchpad not in {k.path for k in made.kept}
    tidy.apply(made)
    assert (scratchpad / "notes.md").is_file() and (unpushed / "only-here.txt").is_file()


def test_a_tag_at_a_live_coders_tree_root_never_takes_the_tree(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``pytest -o cache_dir=.`` tags a tree's root: only the build output strictly inside goes,
    and the tree, its files and its .venv stay. The root's tag is said apart from ``kept``."""
    _agent, tree = _idle_coder_tree(project, waited=25 * HOUR)
    (tree / cachedir.TAG).write_bytes(TAG)

    made = planned(tmp_path)

    assert rules(made) == {tree / "target": tidy.IDLE_BUILD_CACHE}
    assert tree in made.ignored and tree not in {k.path for k in made.kept}
    tidy.apply(made)
    assert (tree / "notes.txt").is_file() and (tree / ".venv").is_dir()


def test_a_tracked_tagged_folder_is_never_build_output(tmp_path: Path, repo: Path) -> None:
    """A repository that tracks a CACHEDIR.TAG at its root and a tagged folder of tracked files:
    in a session's checkout of it that reap's rule keeps, neither goes."""
    (repo / cachedir.TAG).write_bytes(TAG)
    vendored = tag(repo / "vendor" / "cache", files=1)
    _git("add", "-f", cachedir.TAG, str(vendored.relative_to(repo)), cwd=repo)
    _git("commit", "-q", "-m", "tracked tags", cwd=repo)
    session = session_dir()
    checkout = _scratch_worktree(repo, session / "scratchpad" / "wt")
    _commit(checkout, "only-here.txt")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert made.items == [] and checkout in made.ignored
    assert _kept_why(made, checkout) == UNPUSHED


def test_a_tagged_folder_holding_a_repository_is_no_build_output(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Reap's rule too: a tagged untracked folder with a nested repository in it keeps the tree."""
    agent = _ended_coder(project, "coder-nested")
    nested = tag(agent.cwd / "target")
    _git("init", "-q", str(nested / "repo"), cwd=agent.cwd)

    report = fleet_service.reap(project)

    assert (agent.cwd, "uncommitted changes") in report.worktrees_kept
    assert (nested / "repo" / ".git").is_dir()


def test_cachedir_never_counts_a_root_or_a_tagged_folder_holding_a_git(tmp_path: Path) -> None:
    root = tag(tmp_path / "root", files=1)
    inner = tag(root / "inner", files=1)
    holding_git = tag(root / "has-git", files=1)
    (holding_git / "deep" / ".git").mkdir(parents=True)
    assert cachedir.cache_dirs(root) == [inner]
    assert not cachedir.is_cache(holding_git) and not cachedir.only_caches(holding_git)


# --- M1 and M2 of review #3522: positive evidence; every project's rows --------------------


def test_a_session_with_no_word_that_it_ended_is_never_ended_by_idleness(
    tmp_path: Path,
) -> None:
    quiet = session_dir(ended=None)
    tag(quiet / "scratchpad" / "target")
    aged(quiet, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_only_a_session_ended_a_week_ago_with_no_repository_goes_whole(
    tmp_path: Path, repo: Path
) -> None:
    """The whole directory goes on evidence that it ended a week ago, and only when no repository
    is in it; with no evidence, never."""
    week = 8 * timedelta(days=1)
    empty = session_dir(ended=week)
    aged(empty, week)
    silent = session_dir(ended=None)
    aged(silent, week)
    holding = session_dir(ended=week)
    clone = _clone(repo, holding / "scratchpad" / "clone")
    cache = tag(holding / "scratchpad" / "target")
    aged(holding, week)

    made = planned(tmp_path)

    assert rules(made) == {empty: tidy.SESSION_DIR, cache: tidy.SESSION_CACHE}
    assert clone in {k.path for k in made.kept}


@pytest.mark.parametrize("how", ["rows ended, no board word", "a row made after its end"])
def test_stale_or_missing_evidence_ends_no_session(
    tmp_path: Path, project: ProjectInfo, how: str
) -> None:
    """Review of #58, M-a: ended rows alone are no evidence, and a row made after the board's
    end (a resume) means it is not ended now."""
    if how == "rows ended, no board word":
        session = session_dir(ended=None)
        row(project, session.name, ended_at=datetime.now(UTC) - 3 * HOUR)
    else:
        # Ended on rlx's word, so only its being made after the board's end (a resume) says
        # the session is not ended now (an upsert never moved created_at: written at insert).
        session = session_dir(ended=5 * HOUR)
        row(
            project,
            session.name,
            ended_at=datetime.now(UTC) - 3 * HOUR,
            ended_by="stopped",
            created_at=datetime.now(UTC) - 4 * HOUR,
        )
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_a_paused_row_in_a_forgotten_project_still_holds_its_session(
    tmp_path: Path, project: ProjectInfo
) -> None:
    session = session_dir()
    row(
        project,
        session.name,
        ended_at=datetime.now(UTC),
        ended_by="stopped",  # a pause's real shape (review #3696)
        paused_at=datetime.now(UTC),
    )
    with store_session() as store:
        store.forget_project(project.id)
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


# --- round 3 (review #3584, manager #3585): no repository is ever deleted --------------------


def test_a_checkouts_own_repository_is_not_another(tmp_path: Path, repo: Path) -> None:
    """A main checkout's ``.git`` is a directory shaped like a bare repository: below its root,
    it is neither counted nor walked into. A repository inside it is."""
    assert not cachedir.holds_repository(repo, below_only=True)
    assert cachedir.holds_repository(repo)
    _git("init", "-q", str(repo / "vendor" / "inner"), cwd=repo)
    assert cachedir.holds_repository(repo, below_only=True)


@pytest.mark.parametrize("nested", ["an ignored clone", "a submodule's .git file"])
def test_reap_keeps_a_tree_that_holds_any_repository_but_its_own(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo, nested: str
) -> None:
    """C-a: a repository git ignores, or a submodule whose commits live in its own git dir, is
    judged by nothing in the tree's status: the tree is kept and named."""
    agent = _ended_coder(project, "coder-nested")
    (agent.cwd / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    _git("add", ".gitignore", cwd=agent.cwd)
    _git("commit", "-q", "-m", "ignore vendor", cwd=agent.cwd)
    inner = agent.cwd / "vendor" / "lib"
    inner.mkdir(parents=True)
    if nested == "an ignored clone":
        _git("init", "-q", str(inner), cwd=agent.cwd)
    else:
        (inner / ".git").write_text("gitdir: ../../.git/modules/lib\n", encoding="utf-8")

    report = fleet_service.reap(project)

    assert (agent.cwd, fleet_service.NESTED_REPOSITORY) in report.worktrees_kept
    assert (inner / ".git").exists()


def test_a_cache_holding_a_bare_repository_is_never_freed(tmp_path: Path, repo: Path) -> None:
    session = session_dir()
    cache = tag(session / "scratchpad" / "target")
    _git("init", "-q", "--bare", str(cache / "mirror.git"), cwd=tmp_path)
    plain = tag(session / "scratchpad" / "plain-cache")
    aged(session, 3 * HOUR)

    assert rules(planned(tmp_path)) == {plain: tidy.SESSION_CACHE}


def test_a_live_rows_tree_inside_a_session_holds_it(tmp_path: Path, project: ProjectInfo) -> None:
    """M-c: liveness is not by id alone: a live row working inside the session's directory."""
    session = session_dir()
    row(project, str(uuid.uuid4()), label="coder-2", role="coder", cwd=session / "scratchpad")
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_a_session_a_live_row_held_before_a_clear_is_held(
    tmp_path: Path, project: ProjectInfo
) -> None:
    """M-c: ``fleet-held:<old id>``: the row moved on to another session, and is live."""
    session = session_dir()
    live = row(project, str(uuid.uuid4()), label="coder-3", role="coder")
    with store_session() as store:
        store.set_meta(f"{FLEET_HELD}{session.name}", live.id)
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_the_one_delete_refuses_what_holds_a_project_or_lies_inside_one(tmp_path: Path) -> None:
    """M-c: project roots by containment, not equality, forgotten ones included."""
    temp = (tmp_path / "temp").resolve()
    project_inside = temp / "a-project"
    project_inside.mkdir(parents=True)
    roots = tidy.Roots(temp=frozenset({temp}), checkouts=frozenset({project_inside}))
    assert not roots.allows(temp / "a-project")
    assert not roots.allows(temp / "a-project" / "src")
    holder = temp / "holder"
    (holder / "nested-project").mkdir(parents=True)
    roots = tidy.Roots(
        temp=frozenset({temp}), checkouts=frozenset({(holder / "nested-project").resolve()})
    )
    assert not roots.allows(holder) and roots.allows(temp / "elsewhere")


@pytest.mark.parametrize("what", ["a cache", "the session dir"])
def test_a_repository_that_appears_after_the_plan_is_never_deleted(
    tmp_path: Path, what: str
) -> None:
    """M-d: apply runs the repository scan again just before each removal."""
    if what == "a cache":
        session = session_dir()
        target = tag(session / "scratchpad" / "target")
        aged(session, 3 * HOUR)
        made = planned(tmp_path)
        assert rules(made) == {target: tidy.SESSION_CACHE}
        _git("init", "-q", str(target / "late"), cwd=tmp_path)
        path = target
    else:
        session = session_dir(ended=8 * timedelta(days=1))
        aged(session, 8 * timedelta(days=1))
        made = planned(tmp_path)
        assert rules(made) == {session: tidy.SESSION_DIR}
        _git("init", "-q", str(session / "scratchpad" / "late"), cwd=tmp_path)
        path = session

    report = tidy.apply(made)

    assert report.freed == [] and path.is_dir()
    assert report.not_freed and report.not_freed[0][1].startswith("skipped")


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="needs a mode to bite")
def test_a_folder_rmtree_cannot_open_is_loosened_never_a_traceback(tmp_path: Path) -> None:
    """The rmtree hook made the failed ``os.open`` again without its flags: a TypeError that
    escaped apply and reap. It loosens the folder and the second pass removes it."""
    tree = tmp_path / "cache"
    shut = tree / "shut"
    shut.mkdir(parents=True)
    (shut / "inside.bin").write_bytes(b"x")
    shut.chmod(0)

    cachedir.remove_dir(tree)

    assert not tree.exists()


def test_an_agent_taken_up_again_after_the_plan_keeps_its_tree(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """A spawn of the same label after the plan works in the same tree: the real run re-asks the
    rows, under reap's lock, and removes nothing under the new agent."""
    built = _ended_coder(project, "coder-built")
    made = planned(tmp_path)
    assert rules(made) == {built.cwd: tidy.ENDED_WORKTREE}
    again = fleet_service.spawn(project, "coder", label="coder-built").agent
    assert again.cwd == built.cwd and again.ended_at is None

    report = tidy.apply(made)

    assert built.cwd.is_dir() and report.freed == []


def test_a_cache_holding_an_environment_deeper_is_not_an_idle_coders_build_output(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    _agent, tree = _idle_coder_tree(project, waited=25 * HOUR)
    tools = tag(tree / "tools-cache")
    (tools / "venv").mkdir()
    (tools / "venv" / cachedir.ENVIRONMENT_MARKER).write_text("home = /usr\n", encoding="utf-8")

    assert rules(planned(tmp_path)) == {tree / "target": tidy.IDLE_BUILD_CACHE}


def test_a_freed_tree_with_a_root_tag_is_never_also_said_kept(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Tester #3577, m1: the root-tag note is its own list."""
    built = _ended_coder(project, "coder-built")
    exclude = Path(
        _git("rev-parse", "--path-format=absolute", "--git-path", "info/exclude", cwd=built.cwd)
    )
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(f"/{cachedir.TAG}\n", encoding="utf-8")  # git ignores it: the tree is clean
    (built.cwd / cachedir.TAG).write_bytes(TAG)

    made = planned(tmp_path)

    assert rules(made) == {built.cwd: tidy.ENDED_WORKTREE}
    assert built.cwd in made.ignored and built.cwd not in {k.path for k in made.kept}


# --- the minors of review #3522 ----------------------------------------------------------------


def test_a_tree_planned_kept_is_never_removed_by_the_real_run(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """``apply`` decides nothing again: the change that kept the tree is gone by the real run,
    and still only its build output goes."""
    changed = _ended_coder(project, "coder-changed")
    (changed.cwd / "wip.txt").write_text("unfinished\n", encoding="utf-8")
    cache = tag(changed.cwd / "target")
    made = planned(tmp_path)
    assert rules(made) == {cache: tidy.ENDED_WORKTREE_CACHE}
    (changed.cwd / "wip.txt").unlink()

    tidy.apply(made)

    assert changed.cwd.is_dir() and not cache.exists()


def test_the_branch_sweep_is_in_the_dry_run_and_the_real_run_deletes_those_alone(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = _ended_coder(project, "coder-merged")
    branch = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=agent.cwd)

    made = planned(tmp_path)

    assert made.branches == [(project.root, branch)]
    shown = json.loads(CliRunner().invoke(app, ["--json", "tidy", "--dry-run"]).stdout)
    assert shown["branches"] == [{"repo": str(project.root), "branch": branch}]
    report = tidy.apply(made)
    assert report.branches_deleted == [(project.root, branch)]
    assert _git("branch", "--list", branch, cwd=project.root) == ""


def test_an_idle_coders_task_in_doing_is_read_on_its_own_board(
    tmp_path: Path,
    tmux: object,
    claude_on_path: Path,
    project: ProjectInfo,
    board: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A coder spawned under a hub reads the hub's board (``row.board``), not its project's: its
    task in doing is there."""
    monkeypatch.setenv("AISQUARE_TEAM_HUB", str(board.root))
    agent, _tree = _idle_coder_tree(project, waited=25 * HOUR)
    assert agent.board is not None and agent.board != project.id, (agent.board, project.id)
    with store_session() as store:
        hub = store.get_project(agent.board) or store.onboard_project(
            ProjectInfo(id=agent.board, root=board.root)
        )
    _claim(agent, _add_task(hub, "keep building, on the hub"))

    assert planned(tmp_path).items == []


def test_a_config_that_cannot_be_read_turns_the_coder_rule_off(
    tmp_path: Path,
    tmux: object,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _idle_coder_tree(project, waited=25 * HOUR)

    def broken() -> object:
        raise ValueError("config.toml: not TOML")

    monkeypatch.setattr(tidy, "load_config", broken)

    assert tidy._settings().idle_build_hours == 0
    assert planned(tmp_path).items == []


@pytest.mark.skipif(not hasattr(os, "getuid") or os.getuid() == 0, reason="needs a mode to bite")
def test_a_delete_never_changes_the_mode_of_what_a_link_points_at(tmp_path: Path) -> None:
    """The removal hook loosens what refused inside the tree alone: a read-only folder holding a
    link out goes, and the link's target keeps its mode."""
    outside = tmp_path / "outside.txt"
    outside.write_text("not ours\n", encoding="utf-8")
    outside.chmod(0o400)
    stuck = tmp_path / "stuck"
    stuck.mkdir()
    (stuck / "link").symlink_to(outside)
    stuck.chmod(0o500)

    cachedir.remove_dir(stuck)

    assert not stuck.exists() and outside.is_file()
    assert oct(outside.stat().st_mode & 0o777) == oct(0o400)


def test_reap_deletes_nothing_through_a_tree_that_is_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real-tree"
    _git("init", "-q", str(real), cwd=tmp_path)
    target = tag(real / "target")
    link = tmp_path / "linked-tree"
    link.symlink_to(real, target_is_directory=True)

    assert fleet_service._remove_untracked_caches(link) == []
    assert target.is_dir()


def test_the_process_list_is_every_process_not_only_a_terminals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[list[str]] = []

    def fake(argv: list[str]) -> subprocess.CompletedProcess[str]:
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, "claude --session-id abc\n", "")

    monkeypatch.setattr(process_table, "_run", fake)
    if sys.platform == "win32":
        assert COMMAND_LINES() is None
        return
    assert COMMAND_LINES() == ["claude --session-id abc"]
    assert asked == [["ps", "-A", "-ww", "-o", "args="]]


def test_a_session_whose_root_is_a_checkout_is_kept(tmp_path: Path, repo: Path) -> None:
    session = session_dir(ended=8 * timedelta(days=1))
    shutil.rmtree(session / "scratchpad")
    _clone(repo, session)
    aged(session, 8 * timedelta(days=1))

    made = planned(tmp_path)

    assert made.items == [] and _kept_why(made, session) == tidy.NEVER_A_REPOSITORY


def test_git_runs_with_no_variable_pointing_it_at_another_repository() -> None:
    from aisquare.core import spawn

    env = spawn.git_env({"GIT_DIR": "/elsewhere/.git", "GIT_WORK_TREE": "/elsewhere", "A": "1"})

    assert "GIT_DIR" not in env and "GIT_WORK_TREE" not in env and env["A"] == "1"


# --- 4. ended agents' worktrees: reap's worktree half, with the tag rule -----------------------


def _ended_coder(project: ProjectInfo, label: str) -> FleetAgent:
    agent = fleet_service.spawn(project, "coder", label=label).agent
    fleet_service.stop(project, label, force=True)
    return agent


def test_reap_removes_an_ended_tree_whose_only_untracked_content_is_build_output(
    tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The new rule in reap itself (``fleet._why_kept``): an untracked ``target/`` holding its
    CACHEDIR.TAG kept a reviewer's tree forever (5.7 GB on the owner's Mac). It is deleted, then
    the tree is judged, and goes. A tree with a real change stays, as it always did, and still
    loses its build output."""
    built = _ended_coder(project, "coder-built")
    tag(built.cwd / "rlxd" / "target")
    changed = _ended_coder(project, "coder-changed")
    (changed.cwd / "wip.txt").write_text("unfinished\n", encoding="utf-8")
    cache = tag(changed.cwd / "target")

    report = fleet_service.reap(project)

    assert report.worktrees_removed == [built.cwd] and not built.cwd.exists()
    assert (changed.cwd, "uncommitted changes") in report.worktrees_kept
    assert (changed.cwd / "wip.txt").is_file() and not cache.exists()


def test_tidy_lists_and_frees_the_ended_trees_reap_would_and_names_the_one_it_keeps(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    built = _ended_coder(project, "coder-built")
    tag(built.cwd / "target")
    changed = _ended_coder(project, "coder-changed")
    (changed.cwd / "wip.txt").write_text("unfinished\n", encoding="utf-8")
    cache = tag(changed.cwd / "target")

    made = planned(tmp_path)

    assert rules(made) == {built.cwd: tidy.ENDED_WORKTREE, cache: tidy.ENDED_WORKTREE_CACHE}
    assert tidy.Kept(tidy.ENDED_WORKTREE, changed.cwd, "uncommitted changes") in made.kept
    report = tidy.apply(made)
    assert {i.path for i in report.freed} == {built.cwd, cache} and report.not_freed == []
    assert (changed.cwd / "wip.txt").is_file() and not built.cwd.exists()


# --- 5. idle live coders' build output ---------------------------------------------------------


def _idle_coder_tree(project: ProjectInfo, *, waited: timedelta) -> tuple[FleetAgent, Path]:
    agent = fleet_service.spawn(project, "coder", label="coder-idle").agent
    _stale_board_session(agent, "waiting", seen_ago=waited)
    tree = agent.cwd
    (tree / "notes.txt").write_text("untracked, the coder's\n", encoding="utf-8")
    venv = tag(tree / ".venv", files=1)
    (venv / cachedir.ENVIRONMENT_MARKER).write_text("home = /usr/bin\n", encoding="utf-8")
    tag(tree / "target")
    return agent, tree


def test_an_idle_coder_past_the_threshold_loses_only_its_build_output(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    _agent, tree = _idle_coder_tree(project, waited=25 * HOUR)
    tracked = _git("ls-files", cwd=tree).split()

    made = planned(tmp_path)

    assert rules(made) == {tree / "target": tidy.IDLE_BUILD_CACHE}
    tidy.apply(made)
    assert not (tree / "target").exists()
    assert (tree / ".venv" / cachedir.ENVIRONMENT_MARKER).is_file(), "a live coder's .venv stays"
    assert (tree / "notes.txt").is_file()
    assert all((tree / name).exists() for name in tracked)


@pytest.mark.parametrize("why", ["a task in doing", "under the threshold", "rule off"])
def test_an_idle_coder_loses_nothing_while_it_holds_a_task_is_recent_or_the_rule_is_off(
    tmp_path: Path,
    tmux: object,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    agent, _tree = _idle_coder_tree(
        project, waited=(2 if why == "under the threshold" else 25) * HOUR
    )
    if why == "a task in doing":
        _claim(agent, _add_task(project, "keep building"))
    if why == "rule off":
        monkeypatch.setattr(tidy, "_settings", lambda: TidySettings(idle_build_hours=0))

    assert planned(tmp_path).items == []


def test_a_coder_working_in_the_projects_own_checkout_is_never_touched(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = fleet_service.spawn(project, "coder", label="coder-main", worktree=False).agent
    assert agent.cwd.resolve() == project.root.resolve()
    _stale_board_session(agent, "waiting", seen_ago=25 * HOUR)
    tag(project.root / "target")

    assert planned(tmp_path).items == []


# --- 6. evidence: small files until the TTL, then the whole session ----------------------------


def test_an_ended_sessions_small_files_stay_a_week_then_its_directory_goes(
    tmp_path: Path, repo: Path
) -> None:
    week_old = session_dir(ended=8 * timedelta(days=1))
    aged(week_old, 8 * timedelta(days=1))
    days_old = session_dir(ended=3 * timedelta(days=1))
    aged(days_old, 3 * timedelta(days=1))
    holding_work = session_dir(ended=8 * timedelta(days=1))
    checkout = _scratch_worktree(repo, holding_work / "scratchpad" / "wt")
    _commit(checkout, "only-here.txt")
    aged(holding_work, 8 * timedelta(days=1))

    made = planned(tmp_path)

    assert rules(made) == {week_old: tidy.SESSION_DIR}
    tidy.apply(made)
    assert not week_old.exists()
    assert (days_old / "scratchpad" / "notes.md").is_file()
    assert checkout.is_dir() and checkout in {k.path for k in made.kept}


# --- 8. stale home-migration locks in the system temp directory --------------------------------


def test_only_a_stale_free_migration_lock_of_the_exact_name_goes(tmp_path: Path) -> None:
    system = tmp_path / "system-temp"
    stale, held, fresh = (system / f"rlx-home-migration-{n * 16}.lock" for n in "abc")
    other = system / "rlx-home-migration-notours.lock"
    for path in (stale, held, fresh, other):
        path.write_bytes(b"")
    for path in (stale, held, other):
        aged(path, 25 * HOUR)

    made = planned(tmp_path)

    assert rules(made) == {stale: tidy.MIGRATION_LOCK, held: tidy.MIGRATION_LOCK}
    with holding(held, wait_s=0):  # a move running now
        report = tidy.apply(made)
    assert [i.path for i in report.freed] == [stale]
    assert [(i.path, why) for i, why in report.not_freed] == [(held, "skipped: a move holds it")]
    assert held.exists() and fresh.exists() and other.exists()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("per-user", ["per-user", "/tmp"]),
        ("/tmp", ["/tmp"]),
        (None, ["/tmp"]),
    ],
    ids=["its-own-and-tmp", "its-own-is-tmp", "none-known"],
)
def test_on_macos_the_locks_are_looked_for_in_the_per_user_temp_dir_and_in_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str | None, expected: list[str]
) -> None:
    """The validator's F12: the brief found stale locks in macOS's per-user temp dir AND in
    ``/tmp`` (a mover run with ``TMPDIR`` unset or ``/tmp`` leaves its lock there), and the
    rule looked in the per-user one alone. The real lookup, asked only for the paths: nothing
    there is listed or read. ``/tmp`` once, when the per-user answer is ``/tmp`` itself."""
    own = tmp_path / "var-folders" / "T"
    said = {"per-user": str(own), "/tmp": "/tmp", None: None}[answer]

    def confstr(name: int) -> str | None:
        assert name == tidy._DARWIN_USER_TEMP_DIR
        if said is None:
            raise ValueError("unrecognized configuration name")
        return said

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "confstr", confstr, raising=False)  # Windows has none
    places = {"per-user": own, "/tmp": Path("/tmp")}

    assert SYSTEM_TEMP_DIRS() == [places[each] for each in expected]


def test_a_stale_free_lock_goes_from_either_temp_dir_and_nothing_else_in_tmp_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With both temp dirs looked in (F12), each keeps the rule: the exact name, this user's,
    stale and free. ``shared`` stands for ``/tmp``, in the sandbox."""
    own, shared = tmp_path / "system-temp", tmp_path / "shared-temp"
    shared.mkdir()
    monkeypatch.setattr(tidy, "_system_temp_dirs", lambda: [own, shared])
    stale_own, stale_shared, held, fresh = (
        directory / f"rlx-home-migration-{n * 16}.lock"
        for directory, n in ((own, "a"), (shared, "b"), (shared, "c"), (shared, "d"))
    )
    others = [shared / "rlx-home-migration-notours.lock", shared / "rlx-tidy-501.lock"]
    for path in (stale_own, stale_shared, held, fresh, *others):
        path.write_bytes(b"")
    for path in (stale_own, stale_shared, held, *others):
        aged(path, 25 * HOUR)

    made = planned(tmp_path)

    expected = {stale_own: tidy.MIGRATION_LOCK, stale_shared: tidy.MIGRATION_LOCK}
    assert rules(made) == {**expected, held: tidy.MIGRATION_LOCK}
    with holding(held, wait_s=0):  # a move running now
        report = tidy.apply(made)
    assert sorted(i.path for i in report.freed) == sorted(expected)
    assert [(i.path, why) for i, why in report.not_freed] == [(held, "skipped: a move holds it")]
    assert held.exists() and fresh.exists() and all(path.exists() for path in others)


# --- 9. a real run frees exactly the dry run's list -------------------------------------------


def test_a_real_run_frees_exactly_the_dry_runs_list_and_nothing_else(
    tmp_path: Path, repo: Path, project: ProjectInfo
) -> None:
    ended = session_dir()
    tree = _scratch_worktree(repo, ended / "scratchpad" / "wt")
    tag(tree / "target")  # the tree's own: counted once, in the tree's item
    cache = tag(ended / "scratchpad" / "pytest-cache")
    aged(ended, 3 * HOUR)
    old = session_dir(ended=8 * timedelta(days=1))
    aged(old, 8 * timedelta(days=1))
    lock = tmp_path / "system-temp" / f"rlx-home-migration-{'f' * 16}.lock"
    lock.write_bytes(b"")
    aged(lock, 25 * HOUR)
    watched = (claude_accounts.tmp_root(), tmp_path / "system-temp")
    before = set().union(*(every_path(root) for root in watched))

    dry = planned(tmp_path)
    report = tidy.apply(dry)

    listed = [item.path for item in dry.items]
    assert sorted(listed) == sorted([tree, cache, old, lock])
    assert tree.resolve() not in _listed(repo)
    assert [item.path for item in report.freed] == listed and report.not_freed == []
    gone = before - set().union(*(every_path(root) for root in watched))
    assert all(any(p == item or p.is_relative_to(item) for item in listed) for p in gone)
    assert report.bytes == dry.bytes > 0


@pytest.mark.parametrize("how", ["a row takes it up", "its process runs", "it writes again"])
def test_a_session_taken_up_after_the_plan_is_skipped_and_said_so(
    tmp_path: Path, project: ProjectInfo, sandboxed: list[str], how: str
) -> None:
    """``apply`` asks each session again just before: one that was ended at the plan and is not
    now keeps everything, and the report says why, never another path in its place."""
    ended = session_dir()
    cache = tag(ended / "scratchpad" / "target")
    aged(ended, 3 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {cache: tidy.SESSION_CACHE}

    if how == "a row takes it up":
        row(project, ended.name)
    elif how == "its process runs":
        sandboxed.append(f"claude --resume {ended.name}")
    else:
        with store_session() as store:
            store.upsert_session(
                TeamSession(
                    id=ended.name,
                    project_id=project.id,
                    role="reviewer",
                    started_at=datetime.now(UTC),
                    last_seen_at=datetime.now(UTC),
                )
            )
    report = tidy.apply(made)

    assert report.freed == []
    assert [(i.path, why) for i, why in report.not_freed] == [
        (cache, "skipped: the session is no longer ended")
    ]
    assert (cache / cachedir.TAG).is_file()


# --- 10. what it prints -----------------------------------------------------------------------


def test_the_dry_run_prints_each_path_with_its_size_and_rule_and_json_holds_the_same(
    tmp_path: Path, project: ProjectInfo
) -> None:
    ended = session_dir()
    cache = tag(ended / "scratchpad" / "target", files=3)
    aged(ended, 3 * HOUR)
    runner = CliRunner()

    text = runner.invoke(app, ["tidy", "--dry-run"])
    shown = runner.invoke(app, ["--json", "tidy", "--dry-run"])

    assert text.exit_code == 0 and shown.exit_code == 0, text.output + shown.output
    assert "would free" in text.output and tidy.SESSION_CACHE in text.output
    assert cache.name in text.output and cache.exists(), "a dry run deletes nothing"
    data = json.loads(shown.stdout)
    assert data["dry_run"] is True and data["counts"] == {tidy.SESSION_CACHE: 1}
    (entry,) = data["paths"]
    assert entry["rule"] == tidy.SESSION_CACHE and Path(entry["path"]) == cache
    assert entry["bytes"] == cachedir.allocated_bytes(cache) == data["bytes"] > 0
    real = json.loads(runner.invoke(app, ["--json", "tidy"]).stdout)
    assert real["freed"] == data["paths"] and not cache.exists()


@pytest.mark.parametrize("columns", ["80", "120"])
def test_a_kept_paths_why_is_printed_whole_at_any_width(
    tmp_path: Path, repo: Path, columns: str
) -> None:
    """Tester #3507, F3: the ``kept:`` table dropped its WHY at 80 and 120 columns, the line that
    says what to push. Each kept path is two lines now, and the why is never cut."""
    session = session_dir()
    clone = _clone(repo, session / "scratchpad" / "clone")
    _commit(clone, "only-here.txt")
    aged(session, 3 * HOUR)
    why = _kept_why(planned(tmp_path), clone)

    shown = CliRunner().invoke(app, ["tidy", "--dry-run"], env={"COLUMNS": columns})

    assert shown.exit_code == 0, shown.output
    assert f"      {why}" in shown.output.splitlines(), shown.output


# --- 11. links and roots ----------------------------------------------------------------------


def test_a_link_out_of_a_session_is_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious.txt").write_text("not rlx's\n", encoding="utf-8")
    old = session_dir(ended=8 * timedelta(days=1))
    (old / "scratchpad" / "link").symlink_to(outside, target_is_directory=True)
    aged(old, 8 * timedelta(days=1))

    tidy.apply(planned(tmp_path))

    assert not old.exists() and (outside / "precious.txt").is_file()


def test_the_one_delete_refuses_a_path_outside_the_roots_a_root_itself_and_a_link(
    tmp_path: Path,
) -> None:
    roots = tidy.Roots(temp=frozenset({(tmp_path / "temp").resolve()}))
    (tmp_path / "temp").mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    link = tmp_path / "temp" / "link"
    link.symlink_to(outside, target_is_directory=True)
    for path in (outside, tmp_path / "temp", link):
        with pytest.raises(tidy.Refused):
            tidy._remove(path, roots)
    assert outside.is_dir() and link.is_symlink()


def test_a_cachedir_tag_without_the_specs_signature_tags_nothing(tmp_path: Path) -> None:
    """The spec's word is its signature: a file that only bears the name marks no cache."""
    ended = session_dir()
    signed = tag(ended / "scratchpad" / "target")
    unsigned = ended / "scratchpad" / "results"
    unsigned.mkdir()
    (unsigned / cachedir.TAG).write_text("not the signature\n", encoding="utf-8")
    (unsigned / "evidence.log").write_text("a test run's log\n", encoding="utf-8")
    aged(ended, 3 * HOUR)

    assert rules(planned(tmp_path)) == {signed: tidy.SESSION_CACHE}


# --- 12. never touched ------------------------------------------------------------------------


def test_slot_ones_claude_home_and_files_beside_the_session_layout_are_never_looked_at(
    tmp_path: Path,
) -> None:
    """Slot 1 is the shell's own Claude home, never rlx's: no temp root of rlx's is there. And
    under rlx's root, only directories named by a session id are judged."""
    beside = claude_accounts.tmp_root() / "2" / "claude-501" / "-proj" / "not-a-session"
    tag(beside / "target")
    aged(beside, 30 * timedelta(days=1))

    made = planned(tmp_path)

    assert made.items == [] and (beside / "target").is_dir()
    # rlx's two temp roots: the accounts' and the agents' own (#57's rule), nothing of slot 1.
    assert made.roots.temp == {
        claude_accounts.tmp_root().resolve(),
        paths.agent_tmp_root().resolve(),
    }


def test_a_process_list_that_cannot_be_read_ends_no_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended = session_dir()
    tag(ended / "scratchpad" / "target")
    aged(ended, 3 * HOUR)
    monkeypatch.setattr(tidy, "_command_lines", lambda: None)

    made = planned(tmp_path)

    assert made.items == []
    assert [k.why for k in made.kept] == [
        "the running processes could not be read: no session ended"
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="no ps there: none is asked")
def test_one_process_with_any_bytes_in_its_arguments_does_not_hide_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program may be started with any bytes, and macOS's ``ps`` hands them on. One of them
    made the whole list unreadable: no session was taken for ended while it ran, and nothing
    of any was tidied."""
    ps = tmp_path / "bin" / "ps"
    ps.parent.mkdir()
    ps.write_text("#!/bin/sh\nprintf 'worker --name caf\\351 \\377\\nclaude --resume here-1\\n'\n")
    ps.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ps.parent}{os.pathsep}{os.environ['PATH']}")

    commands = COMMAND_LINES()

    assert commands == [os.fsdecode(b"worker --name caf\xe9 \xff"), "claude --resume here-1"]
    assert tidy._named_running("here-1", commands) is True
    assert tidy._named_running("gone-1", commands) is False, "told, so its session has ended"


def test_the_system_temp_dir_is_found_without_this_processs_tmpdir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Each fleet agent runs with its own TMPDIR: the locks a mover left are looked for where
    the system keeps temp files, never where this process's TMPDIR points. The real lookup,
    asked only for the path: nothing there is listed or read."""
    own = tmp_path / "an-agents-own"
    own.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", None)  # tempfile's own answer, asked afresh
    monkeypatch.setenv("TMPDIR", str(own))
    monkeypatch.setenv("TEMP", str(own))
    monkeypatch.setenv("TMP", str(own))
    found = SYSTEM_TEMP_DIRS()
    assert all(not path.is_relative_to(tmp_path) for path in found), found


def test_every_root_these_tests_plan_under_is_the_sandboxs(tmp_path: Path) -> None:
    """A guard on the guards: the home every test here plans in is the sandbox's."""
    assert paths.aisquare_home().resolve().is_relative_to(tmp_path.resolve())
    assert claude_accounts.tmp_root().resolve().is_relative_to(tmp_path.resolve())


# --- round 4 (review #3646, manager #3647) --------------------------------------------------


@pytest.mark.parametrize(
    "how", ["team prune's idleness end, no fleet row", "a fleet row ended with no cause"]
)
def test_a_board_end_with_no_explicit_end_beside_it_is_no_evidence(
    tmp_path: Path, how: str
) -> None:
    """M2: ``team prune`` ends an idle board session and records no cause; only an explicit end
    (a stop, a death, on rlx's word) beside the board's counts. A week on, nothing goes."""
    week = 8 * timedelta(days=1)
    if how.startswith("team prune"):
        session = session_dir(ended=week, fleet_row=False)
    else:
        session = session_dir(ended=week, ended_by=None)
    cache = tag(session / "scratchpad" / "target")
    aged(session, week)

    made = planned(tmp_path)

    assert made.items == []
    tidy.apply(made)
    assert cache.is_dir() and (session / "scratchpad" / "notes.md").is_file()


def test_the_whole_directory_waits_a_week_from_its_newest_file_anywhere(tmp_path: Path) -> None:
    """M2: the session ended a week ago, but a file deep inside moved two days ago: the whole
    directory waits (and its notes stay); its caches may still go."""
    week = 8 * timedelta(days=1)
    session = session_dir(ended=week)
    deep = session / "scratchpad" / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (deep / "late.log").write_text("written later\n", encoding="utf-8")
    aged(session, week)
    aged(deep / "late.log", 2 * timedelta(days=1))

    made = planned(tmp_path)

    assert session not in rules(made)
    tidy.apply(made)
    assert (deep / "late.log").is_file() and (session / "scratchpad" / "notes.md").is_file()


def test_the_whole_directory_is_dated_again_just_before_it_goes(tmp_path: Path) -> None:
    week = 8 * timedelta(days=1)
    session = session_dir(ended=week)
    aged(session, week)
    made = planned(tmp_path)
    assert rules(made) == {session: tidy.SESSION_DIR}
    (session / "scratchpad" / "deeper").mkdir()
    (session / "scratchpad" / "deeper" / "now.txt").write_text("now\n", encoding="utf-8")
    os.utime(session / "scratchpad", (time.time() - week.total_seconds(),) * 2)

    report = tidy.apply(made)

    assert report.freed == [] and session.is_dir()
    assert report.not_freed[0][1] == "skipped: something in it moved this week"


def _mounted_at(monkeypatch: pytest.MonkeyPatch, *mounts: Path) -> None:
    """Each of ``mounts``, and all under it, read as on another filesystem (``cachedir._device``,
    the one seam every walk and every delete asks)."""
    real = cachedir._device

    def device(path: Path | str) -> int | None:
        found = real(path)
        inside = any(Path(path) == m or Path(path).is_relative_to(m) for m in mounts)
        return None if found is None else found + (7 if inside else 0)

    monkeypatch.setattr(cachedir, "_device", device)


def test_no_session_rule_crosses_a_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """M3: a mount in an ended session is not walked, nor freed, whether it is tagged itself or
    holds a cache; and the whole directory holding one, a week on, stays."""
    recent = session_dir()
    mounted = tag(recent / "scratchpad" / "mnt")
    under = tag(recent / "scratchpad" / "other-mnt" / "target")
    ours = tag(recent / "scratchpad" / "target")
    aged(recent, 3 * HOUR)
    week = 8 * timedelta(days=1)
    old = session_dir(ended=week)
    (old / "scratchpad" / "mnt").mkdir()
    aged(old, week)
    mounts = (mounted, under.parent, old / "scratchpad" / "mnt")
    _mounted_at(monkeypatch, *mounts)
    listed: list[Path] = []
    real_scandir = os.scandir

    def scandir(path: Any = ".") -> Any:
        """Every folder any walk lists, tidy's and ``cachedir``'s alike."""
        if isinstance(path, (str, os.PathLike)):
            listed.append(Path(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    made = planned(tmp_path)
    monkeypatch.setattr(os, "scandir", real_scandir)

    assert rules(made) == {ours: tidy.SESSION_CACHE}
    assert not [p for p in listed if any(p == m or p.is_relative_to(m) for m in mounts)]
    tidy.apply(made)
    assert (mounted / cachedir.TAG).is_file() and (under / cachedir.TAG).is_file()
    assert old.is_dir()


def test_reap_neither_frees_nor_removes_across_a_mount(
    tmp_path: Path,
    tmux: object,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M3, reap's paths: a tagged mount in a tree, untracked, is not build output: it is the
    tree's untracked content, which keeps the tree."""
    agent = _ended_coder(project, "coder-mount")
    mounted = tag(agent.cwd / "mnt")
    _mounted_at(monkeypatch, mounted)

    assert fleet_service._untracked_caches(agent.cwd)[1] == []
    assert fleet_service._remove_untracked_caches(agent.cwd) == []
    with pytest.raises(ValueError):
        cachedir.remove_within(mounted, agent.cwd)
    report = fleet_service.reap(project)

    assert (agent.cwd, "uncommitted changes") in report.worktrees_kept
    assert (mounted / cachedir.TAG).is_file()


def test_an_ended_tree_whose_recorded_path_is_now_a_link_is_kept_by_tidy_and_reap(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """The symlinked recorded tree: the tree moved and a link left at its path. ``git worktree
    remove`` given the link would act on wherever it points; nothing goes through it."""
    agent = _ended_coder(project, "coder-linked")
    moved = agent.cwd.parent / "coder-linked-moved"
    agent.cwd.rename(moved)
    agent.cwd.symlink_to(moved, target_is_directory=True)
    cache = tag(moved / "target")

    made = planned(tmp_path)

    assert agent.cwd not in rules(made) and cache not in rules(made)
    assert _kept_why(made, agent.cwd) == fleet_service.LINKED_TREE
    tidy.apply(made)
    report = fleet_service.reap(project)
    assert (agent.cwd, fleet_service.LINKED_TREE) in report.worktrees_kept
    assert (cache / cachedir.TAG).is_file() and (moved / ".git").is_file()


def test_a_tree_whose_status_cannot_be_read_is_kept_and_said(
    tmp_path: Path,
    tmux: object,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_untracked_caches`` inside the try: git failing there keeps the tree, never a
    traceback."""
    agent = _ended_coder(project, "coder-unread")

    def broken(tree: Path) -> list[Path]:
        raise fleet_service.FleetError("git is not there")

    monkeypatch.setattr(tidy, "_untracked_caches", broken)

    made = planned(tmp_path)

    assert made.items == []
    assert _kept_why(made, agent.cwd) == "git could not be asked (git is not there)"


def test_a_fleet_held_row_that_cannot_be_read_holds_its_session(tmp_path: Path) -> None:
    session = session_dir()
    with store_session() as store:
        store.set_meta(f"{FLEET_HELD}{session.name}", f"agt_{'0' * 26}")
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_a_live_row_no_project_lists_still_holds_its_session(tmp_path: Path) -> None:
    """A purged project's live row is listed by no project: it is read by the session's id."""
    session = session_dir()
    orphan = FleetAgent(
        id=f"agt_{uuid.uuid4().hex[:26]}",
        project_id="prj_purgedproject01",
        label="coder-orphan",
        role="coder",
        pane_id="%5",
        session_id=session.name,
        cwd=tmp_path,
        created_at=datetime.now(UTC) - 5 * HOUR,
    )
    with store_session() as store:
        store.upsert_fleet_agent(orphan)
        assert all(r.id != orphan.id for r in tidy._every_row(store))
    tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    assert planned(tmp_path).items == []


def test_a_lock_made_anew_while_tidy_took_it_is_not_unlinked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock inode race: the file tidy locked is the one it unlinks; one made anew at the name
    meanwhile is another mover's."""
    lock = tmp_path / "system-temp" / f"rlx-home-migration-{'d' * 16}.lock"
    lock.write_bytes(b"")
    aged(lock, 25 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {lock: tidy.MIGRATION_LOCK}
    real_held = locking.held
    fresh = tmp_path / "fresh.lock"
    fresh.write_bytes(b"another mover's\n")

    @contextmanager
    def swapping(fd: int, *, wait_s: float) -> Iterator[None]:
        with real_held(fd, wait_s=wait_s):
            os.replace(fresh, lock)
            yield

    monkeypatch.setattr(locking, "held", swapping)

    report = tidy.apply(made)

    assert report.freed == []
    assert report.not_freed == [(made.items[0], "skipped: the lock was made anew")]
    assert lock.read_bytes() == b"another mover's\n"


def test_a_folder_swapped_for_a_link_after_the_check_deletes_nothing_elsewhere(
    tmp_path: Path,
) -> None:
    """The parent swap race: the folder is pinned once checked, and what it holds then is
    compared with what was checked."""
    temp = tmp_path / "temp"
    target = tag(temp / "sub" / "target")
    elsewhere = tag(tmp_path / "elsewhere" / "sub" / "target")

    class Swapping(tidy.Roots):
        def allows(self, path: Path) -> bool:
            allowed = super().allows(path)
            os.rename(temp / "sub", temp / "sub.checked")
            (temp / "sub").symlink_to(tmp_path / "elsewhere" / "sub", target_is_directory=True)
            return allowed

    roots = Swapping(temp=frozenset({temp.resolve()}))

    with pytest.raises(tidy.Refused):
        tidy._remove(target, roots)

    assert (elsewhere / cachedir.TAG).is_file()
    assert (temp / "sub.checked" / "target" / cachedir.TAG).is_file()


def test_a_cache_inside_a_tree_reap_judges_honours_the_callers_roots(tmp_path: Path) -> None:
    """Reap's delete, run for tidy, asks tidy's roots too."""
    tree = tmp_path / "tree"
    _git("init", "-q", str(tree), cwd=tmp_path)
    target = tag(tree / "target")

    assert fleet_service._remove_untracked_caches(tree, allows=lambda path: False) == []
    assert target.is_dir()
    assert fleet_service._remove_untracked_caches(tree, allows=lambda path: True) == [target]


# --- round 5 (review #3696, manager #3697) --------------------------------------------------


def test_a_real_pause_ends_its_row_stopped_and_the_pause_alone_holds_the_session(
    tmp_path: Path, tmux: fleet_suite.FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """A fleet pause ends its row ``stopped`` (stop()'s default) with ``paused_at``. With the
    board's end and that explicit end both there, the pause alone (``_held_by``) keeps the
    session's build output."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    agent = fleet_service.spawn(project, "coder", label="coder-paused").agent
    fleet_service.pause_agent(project, "coder-paused", grace=0)
    with store_session() as store:
        paused = store.get_fleet_agent(agent.id)
    assert paused is not None and paused.session_id
    assert paused.ended_by == "stopped" and paused.paused_at is not None
    session = session_dir(session=paused.session_id)
    _made_at(paused, datetime.now(UTC) - 5 * HOUR)  # before the board's end: no resume after
    cache = tag(session / "scratchpad" / "target")
    aged(session, 3 * HOUR)

    made = planned(tmp_path)

    assert made.items == []
    tidy.apply(made)
    assert (cache / cachedir.TAG).is_file()


def _branches(project: ProjectInfo) -> set[str]:
    listed = _git("for-each-ref", "--format=%(refname:short)", "refs/heads/", cwd=project.root)
    return set(listed.split())


def test_tidy_keeps_a_done_agents_worktree_and_branch_and_an_explicit_reap_removes_them(
    tmp_path: Path, tmux: fleet_suite.FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """AS1 (manager, after a tidy freed three stopped agents' trees): an agent auto-stop parked
    once it finished wakes in its own worktree, so tidy, which the watcher runs by itself,
    keeps its tree and its branch while it is wakeable, and so does a reap that runs by
    itself. Beside it a coder stopped by hand loses both, as before. An explicit ``fleet reap``
    then ends the park and removes them."""
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    done = fleet_service.spawn(project, "coder", label="coder-done").agent
    fleet_service.pause_agent(
        project, "coder-done", grace=0, actor="auto-stop", finished="its task is in review"
    )
    stopped = _ended_coder(project, "coder-stopped")
    with store_session() as store:
        parked = store.get_fleet_agent(done.id)
        assert parked is not None and fleet_service.auto_parked(store, parked) is not None
        ended = store.get_fleet_agent(stopped.id)
    assert parked.branch and ended is not None and ended.branch
    assert {parked.branch, ended.branch} <= _branches(project)

    made = planned(tmp_path)

    assert rules(made) == {stopped.cwd: tidy.ENDED_WORKTREE}, "the done agent's tree is no item"
    tidy.apply(made)
    assert done.cwd.is_dir() and not stopped.cwd.exists()
    branches = _branches(project)
    assert parked.branch in branches and ended.branch not in branches

    by_itself = fleet_service.reap(project)  # as the captain's recovery reaps its home
    assert by_itself.worktrees_removed == [] and done.cwd.is_dir()
    assert parked.branch in _branches(project)

    report = fleet_service.reap(project, end_parks=True)  # `fleet reap`, the person's word

    assert report.worktrees_removed == [done.cwd] and not done.cwd.exists()
    assert parked.branch in [branch for _repo, branch in report.branches_deleted]


def _made_at(agent: FleetAgent, when: datetime) -> None:
    """``agent``'s row made at ``when``: written in the store itself, as an upsert never moves
    ``created_at``."""
    connection = sqlite3.connect(str(paths.db_path()))
    try:
        connection.execute(
            "UPDATE fleet_agent SET created_at = ? WHERE id = ?", (when.isoformat(), agent.id)
        )
        connection.commit()
    finally:
        connection.close()
    with store_session() as store:
        found = store.get_fleet_agent(agent.id)
    assert found is not None and found.created_at == when


def _bundle(where: Path, repo: Path) -> Path:
    where.parent.mkdir(parents=True, exist_ok=True)
    _git("bundle", "create", str(where), "--all", cwd=repo)
    return where


def test_a_git_bundle_is_a_repository_tidy_never_deletes(tmp_path: Path, repo: Path) -> None:
    """A bundle is a repository in one file (manager #3697). A session holding only one is kept
    whole a week on, the bundle listed with its size; a cache holding one is no cache; a file
    that only looks like one keeps nothing."""
    week = 8 * timedelta(days=1)
    holding = session_dir(ended=week)
    bundle = _bundle(holding / "scratchpad" / "work.bundle", repo)
    lookalike = session_dir(ended=week)
    (lookalike / "scratchpad" / "notes.bundle").write_bytes(b"# v2 git bundles are files\n")
    recent = session_dir()
    cache = tag(recent / "scratchpad" / "target")
    inside = _bundle(cache / "deep" / "x.bundle", repo)
    plain = tag(recent / "scratchpad" / "plain")
    for directory, ago in ((holding, week), (lookalike, week), (recent, 3 * HOUR)):
        aged(directory, ago)

    made = planned(tmp_path)

    assert rules(made) == {lookalike: tidy.SESSION_DIR, plain: tidy.SESSION_CACHE}
    assert _kept_why(made, bundle) == tidy.NEVER_A_REPOSITORY
    assert _kept_why(made, inside) == tidy.NEVER_A_REPOSITORY
    assert [k.bytes for k in made.kept if k.path == bundle] == [cachedir.allocated_bytes(bundle)]
    tidy.apply(made)
    assert bundle.is_file() and inside.is_file() and not lookalike.exists()


@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "getuid") or os.getuid() == 0,
    reason="needs a mode that denies reading: not as root, nor on Windows",
)
def test_a_cache_kept_for_what_tidy_cannot_read_is_named(tmp_path: Path) -> None:
    """Tester #3875 (d): a session's cache holding a file tidy cannot read (#3804) stays, and the
    plan says why, the outermost only, with its size; a cache beside it goes."""
    recent = session_dir()
    cache = tag(recent / "scratchpad" / "target")
    inner = tag(cache / "deep" / "target")
    shut = inner / "unreadable.bin"
    shut.write_bytes(b"x" * 4096)
    plain = tag(recent / "scratchpad" / "plain")
    aged(recent, 3 * HOUR)
    shut.chmod(0)
    try:
        made = planned(tmp_path)
        unsized = tidy.plan(size_kept=False)
        tidy.apply(made)
    finally:
        shut.chmod(0o600)

    assert rules(made) == {plain: tidy.SESSION_CACHE}
    named = [(k.rule, k.path, k.why) for k in made.kept if k.path.is_relative_to(cache)]
    assert named == [(tidy.SESSION_CACHE, cache, tidy.UNSEEN_THROUGH)]
    [size] = [k.bytes for k in made.kept if k.path == cache]
    assert size is not None and size >= 4096
    assert [k.bytes for k in unsized.kept if k.path == cache] == [None]
    assert shut.is_file() and not plain.exists()


class _TagFirst:
    """A listing with ``CACHEDIR.TAG`` first: the worst order a filesystem may list."""

    def __init__(self, listing: Any) -> None:
        with listing:
            self.entries = sorted(listing, key=lambda entry: entry.name != cachedir.TAG)

    def __enter__(self) -> _TagFirst:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def __iter__(self) -> Iterator[Any]:
        return iter(self.entries)


def test_a_caches_tag_is_deleted_last(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#59: a delete ended mid-way leaves a cache still tagged, never an untagged rest no rule
    judges again. Listed tag first, the tag still goes last, through tidy's pinned delete and
    through reap's (``cachedir.remove_within``, an ended tree's build output: reviewer #3926);
    a read-only cache still goes whole."""
    recent = session_dir()
    cache = tag(recent / "scratchpad" / "target", files=6)
    (cache / "deep").mkdir()
    (cache / "deep" / "inner.bin").write_bytes(b"x")
    shut = tag(recent / "scratchpad" / "shut", files=2)
    aged(recent, 3 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {cache: tidy.SESSION_CACHE, shut: tidy.SESSION_CACHE}
    real_scandir, real_unlink = os.scandir, os.unlink
    unlinked: list[str] = []

    def unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        real_unlink(path, *args, **kwargs)
        unlinked.append(os.fsdecode(path))

    monkeypatch.setattr(os, "scandir", lambda path=".": _TagFirst(real_scandir(path)))
    monkeypatch.setattr(os, "unlink", unlink)

    tidy._remove(cache, made.roots)

    assert not cache.exists() and len(unlinked) == 8
    assert unlinked[-1] == cachedir.TAG and unlinked.count(cachedir.TAG) == 1
    tree = tmp_path / "tree"
    built = tag(tree / "target", files=3)
    tag(built / "nested", files=2)
    unlinked.clear()
    cachedir.remove_within(built, tree)
    assert not built.exists() and len(unlinked) == 7
    assert unlinked[-1] == cachedir.TAG and unlinked.count(cachedir.TAG) == 2, unlinked
    shut.chmod(0o500)  # nothing in it can be unlinked until it is loosened
    try:
        tidy._remove(shut, made.roots)
    finally:
        if shut.exists():
            shut.chmod(0o700)
    assert not shut.exists()


_KILLED_MID_DELETE = """
import json, os, sys, time
from datetime import datetime
from pathlib import Path

given = json.loads(sys.argv[1])
sandbox = Path(given["sandbox"])
for path in (given["system"], given["cache"], *given["temp"], os.environ["AISQUARE_HOME"]):
    assert Path(path).resolve().is_relative_to(sandbox), path  # the sandbox's alone
assert given["tree"] is None or Path(given["tree"]).resolve().is_relative_to(sandbox)

from aisquare.services import fleet, tidy

system, cache = Path(given["system"]), Path(given["cache"])
tidy._system_temp_dirs = lambda: [system]  # never this machine's temp dir
tidy._command_lines = lambda: []
tidy.a_home_move_runs = lambda: False
roots = tidy.Roots(
    temp=frozenset(Path(root) for root in given["temp"]),
    trees=frozenset(Path(root) for root in given["trees"]),
)


def delete():
    if given["tree"] is None:  # a session's cache: tidy's own pinned delete
        tidy._remove(cache, roots)
    else:  # an ended tree's build output: the delete reap makes before git removes the tree
        fleet._remove_untracked_caches(Path(given["tree"]))


def plan(*, now=None, size_kept=True):
    made = tidy.Plan(roots=roots)
    made.add([tidy.Item(given["rule"], cache, 1, None)], delete)
    return made


tidy.plan = plan  # no rule runs here: the one delete, of the sandbox's one cache
real_unlink, gone = os.unlink, []


def unlink(path, *args, **kwargs):
    real_unlink(path, *args, **kwargs)
    gone.append(path)
    if len(gone) == 5:
        print("deleting", flush=True)
        time.sleep(600)


class TagFirst:  # every listing with CACHEDIR.TAG first: the worst order a disk may list in
    def __init__(self, listing):
        with listing:
            self.entries = sorted(listing, key=lambda entry: entry.name != "CACHEDIR.TAG")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def __iter__(self):
        return iter(self.entries)


real_scandir = os.scandir
os.scandir = lambda path=".": TagFirst(real_scandir(path))
os.unlink = unlink
tidy.periodic_pass(datetime.fromisoformat(given["at"]))
print("finished", flush=True)
"""


def _killed_mid_delete(
    tmp_path: Path, made: tidy.Plan, at: datetime, cache: Path, rule: str, tree: Path | None
) -> set[str]:
    """A pass in a child process, its one delete ``cache`` (tidy's, or reap's for an ended
    ``tree``), every folder listed tag first, SIGKILLed after 5 files went; what is left in
    ``cache``."""
    given = {
        "sandbox": str(tmp_path.resolve()),
        "system": str(tmp_path / "system-temp"),
        "cache": str(cache),
        "temp": [str(root) for root in made.roots.temp],
        "trees": [str(root) for root in made.roots.trees],
        "at": at.isoformat(),
        "rule": rule,
        "tree": None if tree is None else str(tree),
    }
    child = subprocess.Popen(
        [sys.executable, "-c", _KILLED_MID_DELETE, json.dumps(given)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "HOME": str(tmp_path / "child-home")},
    )
    watchdog = threading.Timer(60, child.kill)  # a child that never says so ends anyway
    watchdog.start()
    try:
        assert child.stdout is not None
        said = child.stdout.readline().strip()
        assert said == "deleting", child.stderr.read() if child.stderr else said
    finally:
        watchdog.cancel()
        child.kill()
        child.wait(30)
    return {path.name for path in cache.iterdir()}


def test_a_pass_killed_mid_delete_leaves_no_stamp_and_the_next_frees_the_rest(
    tmp_path: Path,
) -> None:
    """Manager #3897 (c): a pass killed mid-delete (a stop's end of its tmux session, a
    SIGKILL) wrote no stamp, so a pass is still due; its cache is still tagged (the tag goes
    last), and the next pass, the real rules, frees the rest and writes its stamp."""
    recent = session_dir()
    cache = tag(recent / "scratchpad" / "target", files=40)
    aged(recent, 3 * HOUR)
    made = planned(tmp_path)
    assert rules(made) == {cache: tidy.SESSION_CACHE}
    at = datetime.now(UTC)

    left = _killed_mid_delete(tmp_path, made, at, cache, tidy.SESSION_CACHE, None)

    assert cachedir.TAG in left and 30 < len(left) < 41, "killed mid-delete, the tag kept"
    assert not tidy.stamp_path().exists() and tidy.is_due(at, 60)
    tidy._write_stamp({tidy.LISTED_FROM: at.isoformat()})  # its list was a day ago
    passed = PERIODIC_PASS(at)
    assert passed is not None and passed.freed == {tidy.SESSION_CACHE: 1}
    assert not cache.exists() and tidy.read_stamp()["last_pass_at"] == at.isoformat(
        timespec="seconds"
    )
    assert not tidy.is_due(at, 60)


def test_an_ended_trees_build_output_killed_mid_delete_is_still_freed_with_its_tree(
    tmp_path: Path, tmux: object, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Reviewer #3926's MINOR 2, the brief's reviewer-* case: an ended reviewer's tree whose
    only untracked content is build output. Reap deletes that first (``cachedir.remove_within``)
    and then the tree. Killed with the cache's tag gone, the rest would be an untagged
    untracked folder, and reap would keep the tree for good. The tag goes last: the next pass
    frees the rest and the tree."""
    built = fleet_service.spawn(project, "reviewer", label="reviewer-built").agent
    fleet_service.stop(project, "reviewer-built", force=True)
    cache = tag(built.cwd / "target", files=40)
    made = planned(tmp_path)
    assert rules(made) == {built.cwd: tidy.ENDED_WORKTREE}
    at = datetime.now(UTC)

    left = _killed_mid_delete(tmp_path, made, at, cache, tidy.ENDED_WORKTREE_CACHE, built.cwd)

    assert cachedir.TAG in left and 30 < len(left) < 41, "killed mid-delete, the tag kept"
    assert not tidy.stamp_path().exists() and tidy.is_due(at, 60)
    assert rules(planned(tmp_path)) == {built.cwd: tidy.ENDED_WORKTREE}, "still reap's to free"
    passed = PERIODIC_PASS(at)
    assert passed is not None and passed.freed == {tidy.ENDED_WORKTREE: 1}
    assert not built.cwd.exists() and not tidy.is_due(at, 60)


def test_both_rules_keep_what_they_cannot_see_into_with_one_reason(tmp_path: Path) -> None:
    """Manager #4001: a session's tagged cache (#59) and an ended agent's temp directory (#57),
    each holding a folder tidy cannot read, are kept with ONE reason, the same text in
    ``rlx tidy --dry-run --json``'s ``why`` for both."""
    recent = session_dir()
    cache = tag(recent / "scratchpad" / "target")
    shut = cache / "deep"
    shut.mkdir()
    (shut / "inside.bin").write_bytes(b"x")
    aged(recent, 3 * HOUR)
    key = "a" * agent_tmp.KEY_LENGTH
    temp = paths.agent_tmp_dir(key)
    locked = temp / "locked"
    locked.mkdir(parents=True)
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{key}",
                project_id=BOARD,
                label="coder-1",
                role="coder",
                pane_id="%9",
                cwd=tmp_path,
                created_at=datetime.now(UTC) - timedelta(days=2),
                ended_at=datetime.now(UTC) - timedelta(days=1),
                launch_spec=LaunchSpec(binary="claude", tmp_key=key),
            )
        )
    shut.chmod(0)
    locked.chmod(0)
    try:
        shown = CliRunner().invoke(app, ["--json", "tidy", "--dry-run"])
    finally:
        shut.chmod(0o700)
        locked.chmod(0o700)

    assert shown.exit_code == 0, shown.output
    said = {
        (entry["rule"], entry["why"])
        for entry in json.loads(shown.stdout)["kept"]
        if entry["rule"] in (tidy.SESSION_CACHE, tidy.AGENT_TMPDIR)
    }
    assert said == {
        (tidy.SESSION_CACHE, tidy.UNSEEN_THROUGH),
        (tidy.AGENT_TMPDIR, tidy.UNSEEN_THROUGH),
    }


def test_a_plan_without_kept_sizes_walks_no_kept_repository(tmp_path: Path, repo: Path) -> None:
    """#59's periodic job plans without them: a repository tidy never deletes is never walked
    again each pass. A person's dry run still shows them."""
    session = session_dir()
    clone = _clone(repo, session / "scratchpad" / "clone")
    aged(session, 3 * HOUR)

    sized = planned(tmp_path)
    unsized = tidy.plan(size_kept=False)

    [with_size] = [k.bytes for k in sized.kept if k.path == clone]
    assert with_size is not None and with_size > 0
    assert [k.bytes for k in unsized.kept if k.path == clone] == [None]
