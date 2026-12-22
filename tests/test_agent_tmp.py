"""Each agent's own temporary directory (#57; the owner's disk-tidy brief, item 1).

Every fleet agent, and every launch by hand, runs with ``TMPDIR`` (``TEMP`` and ``TMP`` on
Windows) at ``<home>/tmp/<key>``, made ``0700`` at launch and removed once the agent has
ended: whatever its tools leave in the temporary directory, in any language, goes with it.

- A fleet agent's key is minted at its first spawn and kept in its launch spec, which every
  replacement replays: a restart and a switch keep the directory and its files. A fork, or
  another agent, gets its own.
- A launch from inside an agent is a launch by hand: its own key, never its parent's.
- A ``TMPDIR`` the binding or ``--env`` names is the operator's and wins.
- A home that would make the path longer than macOS's own temporary directory keeps the
  inherited one; a socket bound in pytest's ``tmp_path`` under a real one fits.
- :func:`agent_tmp.ended_dirs` is the one selection, read-only; ``sweep_ended`` removes it. Live,
  paused and recently ended agents keep theirs; so does any whose process still runs.

Driven as ``tests/test_fleet_service.py`` drives the fleet (the real store in an isolated
home, that suite's in-memory ``FakeTmux``) and ``tests/test_launch.py`` drives a launch (its
exec intercepted). No real tmux server, and no real agent, is started.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import paths, procs
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.codex import PERMISSION_PROFILE
from aisquare.core.agent_adapters.types import store_dir
from aisquare.core.spawn import OUTER_TMPDIR_ENV, TMP_KEY_ENV, tmux_client_env
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, LaunchSpec, ProjectInfo
from aisquare.services import agent_tmp, store_broker, tidy, usage_stats
from aisquare.services import fleet as fleet_service
from tests import conftest
from tests import test_fleet_service as fleet_suite
from tests import test_launch as launch_suite
from tests.test_fleet_service import FakeTmux, _git
from tests.test_the_marker_walk_never_asks_the_disk_of_rlx_s_own_home import (
    JUNCTION_TAG,
    ON_WINDOWS,
    _junction,
    _told_as_windows_tells_a_junction,
)

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project
work_dir = launch_suite.work_dir
spy = launch_suite.spy

posix = pytest.mark.skipif(sys.platform == "win32", reason="TMPDIR and unix sockets: POSIX")


@pytest.fixture
def roomy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test home under ``tmp_path`` is longer than any real one: the length rule is pinned
    on its own (``test_a_home_too_long_for_a_socket_keeps_the_inherited_temp_dir``)."""
    monkeypatch.setattr(agent_tmp, "MAX_BYTES", 10_000)


def _key_of(agent: FleetAgent) -> str:
    assert agent.launch_spec is not None and agent.launch_spec.tmp_key is not None
    return agent.launch_spec.tmp_key


def _window_key(tmux: FakeTmux, index: int = -1) -> object:
    env = tmux.spawned[index]["env"]
    assert isinstance(env, dict)
    return env.get(TMP_KEY_ENV)


# --- the key: minted once, replayed by every replacement -----------------------------


def test_a_spawn_mints_a_key_that_its_window_carries_and_a_restart_keeps(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    agent = fleet_service.spawn(project, "manager").agent
    key = _key_of(agent)
    assert agent_tmp.is_key(key) and _window_key(tmux) == key

    tmux.die(agent.pane_id, 0)
    fleet_service.list_agents(project)
    started = fleet_service.restart(project, "manager").started

    assert started.id != agent.id, "a restart is a new row"
    assert _key_of(started) == key and _window_key(tmux) == key, "with the same directory"


def test_a_switch_keeps_the_key_and_a_fork_gets_its_own(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its idle box: a stop types /exit there
    fleet_suite._two_slots_with_usage(monkeypatch, work=95, personal=10)
    agent = fleet_service.spawn(project, "coder", worktree=False, account="2").agent
    key = _key_of(agent)

    switched = fleet_service.switch(project, agent.label, reason="session limit").started
    assert switched.account_slot == 3 and _key_of(switched) == key

    tmux.die(switched.pane_id, 0)
    fleet_service.list_agents(project)
    fork = fleet_service.hand_off(project, switched.label).started.agent
    assert _key_of(fork) != key and agent_tmp.is_key(_key_of(fork))
    assert _window_key(tmux) == _key_of(fork)


def test_a_relabel_keeps_the_key_with_the_row(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo
) -> None:
    """Why the key is the spec's and not the label's: a relabel renames a live agent, and a
    label-keyed directory would then match no live row and be swept from under it."""
    agent = fleet_suite._coder(project)
    fleet_service.relabel(project, agent.label, "login fix")
    with store_session() as store:
        row = store.get_fleet_agent(agent.id)
    assert row is not None and row.label != agent.label and _key_of(row) == _key_of(agent)


# --- the launch: where TMPDIR is set -------------------------------------------------


@posix
@pytest.mark.parametrize("shell_tmpdir", ["set", "unset"])
def test_a_launch_by_hand_runs_its_agent_in_a_private_dir_of_its_own(
    runner: CliRunner,
    work_dir: Path,
    spy: dict[str, Any],
    roomy: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    shell_tmpdir: str,
) -> None:
    # A plain shell's, set here and not inherited: a run from inside a fleet agent carries
    # that agent's own TMPDIR and the outer one its launch kept, and a run under `env -i`
    # carries neither, so the launch saw a different shell in each.
    inherited = ""
    for name in ("TMPDIR", OUTER_TMPDIR_ENV, TMP_KEY_ENV):
        monkeypatch.delenv(name, raising=False)
    if shell_tmpdir == "set":
        inherited = str(tmp_path / "shell-tmp")
        Path(inherited).mkdir()
        monkeypatch.setenv("TMPDIR", inherited)
    result = runner.invoke(app, ["launch", "coder"])

    assert result.exit_code == 0, result.output
    env = spy["env"]
    directory = Path(env["TMPDIR"])
    assert directory.parent == paths.agent_tmp_root() and agent_tmp.is_key(directory.name)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert env[OUTER_TMPDIR_ENV] == inherited and TMP_KEY_ENV not in env
    owner = agent_tmp.read_owner(directory.name)
    assert owner is not None and owner.kind == "launch" and owner.pid == os.getpid()
    # The launcher's own TMPDIR is the agent's too: its sandbox and broker steps model the
    # agent's writable roots from it, and its own temporary files land there.
    assert os.environ["TMPDIR"] == str(directory)
    assert Path(tempfile.gettempdir()) == directory


@posix
def test_a_fleet_window_runs_in_the_dir_its_spec_names_and_a_nested_launch_in_its_own(
    runner: CliRunner,
    work_dir: Path,
    spy: dict[str, Any],
    roomy: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TMP_KEY_ENV, "abc234")
    monkeypatch.setenv("AISQUARE_LAUNCH_ID", "")  # a fleet window's: no launch inherited
    assert runner.invoke(app, ["launch", "coder"]).exit_code == 0
    window = spy["env"]
    assert window["TMPDIR"] == str(paths.agent_tmp_dir("abc234"))
    owner = agent_tmp.read_owner("abc234")
    assert owner is not None and owner.kind == "fleet"

    # The same variables, inherited by a launch from inside that agent's tool shell: it is
    # a launch by hand, with a directory of its own, and the true outer TMPDIR kept.
    for name in ("TMPDIR", OUTER_TMPDIR_ENV, "AISQUARE_LAUNCH_ID"):
        monkeypatch.setenv(name, window[name])
    monkeypatch.setenv(TMP_KEY_ENV, "abc234")
    assert runner.invoke(app, ["launch", "coder"]).exit_code == 0
    nested = spy["env"]
    assert nested["TMPDIR"] != window["TMPDIR"]
    assert Path(nested["TMPDIR"]).parent == paths.agent_tmp_root()
    assert nested[OUTER_TMPDIR_ENV] == window[OUTER_TMPDIR_ENV]


@posix
def test_a_tmpdir_the_binding_names_is_the_operators(
    runner: CliRunner, work_dir: Path, spy: dict[str, Any], roomy: None, tmp_path: Path
) -> None:
    chosen = tmp_path / "mine"
    result = runner.invoke(app, ["launch", "coder", "--env", f"TMPDIR={chosen}"])

    assert result.exit_code == 0, result.output
    assert spy["env"]["TMPDIR"] == str(chosen)
    assert not paths.agent_tmp_root().exists(), "nothing made"


def test_windows_sets_temp_and_tmp_with_no_socket_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(agent_tmp, "VARS", ("TEMP", "TMP"))
    monkeypatch.setattr(agent_tmp, "MAX_BYTES", 1)  # no cap there: Windows binds no unix socket
    env: dict[str, str] = {}
    environ: dict[str, str] = {}

    assert agent_tmp.prepare(env, environ=environ) is None

    directory = env["TEMP"]
    assert env["TMP"] == directory == environ["TEMP"] == environ["TMP"]
    assert Path(directory).parent == paths.agent_tmp_root() and "TMPDIR" not in env


@posix
def test_a_home_too_long_for_a_socket_keeps_the_inherited_temp_dir() -> None:
    """The test home is under ``tmp_path``, far past the 49 bytes macOS's own TMPDIR takes."""
    assert len(os.fsencode(paths.agent_tmp_dir("abc234"))) > agent_tmp.MAX_BYTES
    env = {"TMPDIR": "/inherited"}
    environ: dict[str, str] = {}

    said = agent_tmp.prepare(env, environ=environ)

    assert said is not None and "keeps the inherited one" in said and "49" in said
    assert env == {"TMPDIR": "/inherited"} and environ == {}
    assert not paths.agent_tmp_root().exists()


@posix
def test_a_launch_that_keeps_the_inherited_temp_dir_says_so_once_it_goes_ahead(
    runner: CliRunner, work_dir: Path, spy: dict[str, Any]
) -> None:
    """The test home is too long: the launch says so in one line, before its banner. A launch
    refused before that (an account no one holds) says nothing of it."""
    result = runner.invoke(app, ["launch", "coder"])
    assert result.exit_code == 0, result.output
    said = [line for line in result.output.splitlines() if line.startswith("agent temp: ")]
    assert len(said) == 1 and "keeps the inherited one" in said[0]
    assert result.output.index("agent temp: ") < result.output.index("Launching ")

    refused = runner.invoke(app, ["launch", "coder", "--account", "9"])
    assert refused.exit_code != 0 and "agent temp: " not in refused.output


@posix
def test_a_link_in_place_of_the_dir_is_refused(roomy: None, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    paths.agent_tmp_root().mkdir(parents=True)
    paths.agent_tmp_dir("abc234").symlink_to(elsewhere)
    env = {TMP_KEY_ENV: "abc234", "TMPDIR": "/inherited"}
    environ: dict[str, str] = {}

    said = agent_tmp.prepare(env, environ=environ)

    assert said is not None and "could not be made" in said
    assert env["TMPDIR"] == "/inherited" and environ == {}


# --- removal: ended_dirs is the one selection, sweep removes it -----------------------


NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    """The processes that run: pid -> start token. Nothing else does."""
    running: dict[int, str] = {}
    monkeypatch.setattr(procs, "alive", lambda pid: pid in running)
    monkeypatch.setattr(
        procs,
        "inspect",
        lambda pid: procs.ProcInfo(1, running[pid], "") if pid in running else None,
    )
    return running


def _dir(key: str, *, kind: str | None = "fleet", pid: int = 4242, at: datetime = NOW) -> Path:
    directory = paths.agent_tmp_dir(key)
    directory.mkdir(parents=True)
    (directory / "pytest-of-someone").mkdir()
    if kind is not None:
        record = {"kind": kind, "pid": pid, "started": "t0", "at": at.isoformat()}
        (paths.agent_tmp_root() / f"{key}.owner").write_text(json.dumps(record))
    return directory


def _row(
    project: ProjectInfo,
    key: str,
    *,
    ended: datetime | None,
    paused: datetime | None = None,
    label: str = "coder-1",
) -> None:
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id=f"agt_{key}_{label}",
                project_id=project.id,
                label=label,
                role="coder",
                pane_id="%9",
                cwd=project.root,
                created_at=NOW - timedelta(hours=1),
                ended_at=ended,
                paused_at=paused,
                launch_spec=LaunchSpec(binary="claude", tmp_key=key),
            )
        )


def test_a_fleet_agents_dir_goes_only_once_it_ended_past_the_grace(
    project: ProjectInfo, processes: dict[int, str]
) -> None:
    live, recent, ended, paused = (_dir(k) for k in ("aaaaaa", "bbbbbb", "cccccc", "dddddd"))
    _row(project, "aaaaaa", ended=None, label="coder-1")
    _row(project, "bbbbbb", ended=NOW - timedelta(minutes=9), label="coder-2")
    _row(project, "cccccc", ended=NOW - timedelta(minutes=10), label="coder-3")
    _row(project, "dddddd", ended=NOW - timedelta(days=3), paused=NOW, label="coder-4")

    assert agent_tmp.ended_dirs(now=NOW) == [ended]
    assert all(d.exists() for d in (live, recent, ended, paused)), "the selection reads only"

    assert agent_tmp.sweep_ended(now=NOW) == [ended]
    assert not ended.exists() and not (paths.agent_tmp_root() / "cccccc.owner").exists()
    assert live.exists() and recent.exists() and paused.exists()


def test_a_dir_whose_process_still_runs_is_kept_whatever_its_row_says(
    project: ProjectInfo, processes: dict[int, str]
) -> None:
    held = _dir("aaaaaa", pid=4242)
    processes[4242] = "t0"
    _row(project, "aaaaaa", ended=NOW - timedelta(days=1))

    assert agent_tmp.ended_dirs(now=NOW) == []

    processes[4242] = "t1"  # the pid is another process's now: the agent is gone
    assert agent_tmp.ended_dirs(now=NOW) == [held]


def test_a_hand_launchs_dir_goes_with_its_process(processes: dict[int, str]) -> None:
    running = _dir("aaaaaa", kind="launch", pid=11)
    gone = _dir("bbbbbb", kind="launch", pid=12)
    processes[11] = "t0"

    assert agent_tmp.ended_dirs(now=NOW) == [gone]
    assert agent_tmp.sweep_ended(now=NOW) == [gone] and running.exists()


def test_a_fleet_dir_no_row_carries_goes_after_the_grace(processes: dict[int, str]) -> None:
    """A spawn whose window never wrote its row: kept while its process runs, then once its
    record is older than the grace."""
    young = _dir("aaaaaa", at=NOW - timedelta(minutes=5))
    old = _dir("bbbbbb", at=NOW - timedelta(minutes=11))

    assert agent_tmp.ended_dirs(now=NOW) == [old]
    assert young.exists()


def test_a_dir_with_no_record_goes_after_a_day_and_nothing_else_is_touched(
    processes: dict[int, str], tmp_path: Path
) -> None:
    orphan = _dir("aaaaaa", kind=None)
    old = (NOW - timedelta(days=2)).timestamp()
    os.utime(orphan, (old, old))
    fresh = _dir("bbbbbb", kind=None)
    os.utime(fresh, (NOW.timestamp(), NOW.timestamp()))
    root = paths.agent_tmp_root()
    (root / "notakey").mkdir()
    (root / "abcdef").write_text("a file, not a dir")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    if sys.platform != "win32":
        (root / "zzzzzz").symlink_to(elsewhere)

    assert agent_tmp.sweep_ended(now=NOW) == [orphan]
    assert fresh.exists() and (root / "notakey").exists() and (root / "abcdef").exists()
    assert elsewhere.exists()
    assert not agent_tmp.remove_dir(elsewhere), "nothing outside <home>/tmp"


def test_reap_removes_the_ended_dirs_and_says_so(
    tmux: FakeTmux, project: ProjectInfo, processes: dict[int, str]
) -> None:
    ended = _dir("cccccc")
    _row(project, "cccccc", ended=datetime.now(UTC) - timedelta(hours=1))

    report = fleet_service.reap(project)

    assert report.temp_dirs_removed == [ended] and not ended.exists()


def test_every_listing_sweeps_at_most_once_a_minute(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_suite._coder(project)
    swept: list[int] = []

    def sweep_ended() -> list[Path]:
        swept.append(1)
        return []

    monkeypatch.setattr(agent_tmp, "sweep_ended", sweep_ended)
    monkeypatch.setattr(agent_tmp, "_last_sweep", 0.0)

    fleet_service.list_agents(project)
    fleet_service.list_agents(project)

    assert swept == [1]


@posix
def test_removal_clears_what_the_agent_left_read_only_and_never_follows_a_link(
    processes: dict[int, str], tmp_path: Path
) -> None:
    """Read-only folders (Go's module cache is ``0555``) are made writable and go. A folder no
    one can read keeps its directory: what is in it cannot be seen, and a repository could
    be (manager on #57, as ``rlx tidy`` keeps it)."""
    directory = _dir("aaaaaa", kind="launch", pid=12)
    locked = directory / "locked"
    (locked / "deeper").mkdir(parents=True)
    (locked / "deeper" / "file").write_text("x")
    (locked / "deeper").chmod(0o500)
    locked.chmod(0o500)
    unseen = _dir("bbbbbb", kind="launch", pid=13)
    hidden = unseen / "hidden"
    hidden.mkdir()
    hidden.chmod(0o000)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    outside.chmod(0o500)
    (directory / "link").symlink_to(outside)
    try:
        assert agent_tmp.sweep_ended(now=NOW) == [directory] and not directory.exists()
        assert stat.S_IMODE(outside.stat().st_mode) == 0o500, "a link's target is never changed"
        assert (outside / "keep").read_text() == "mine"
        assert hidden.exists() and agent_tmp.owner_path("bbbbbb").exists()
    finally:  # what a failure leaves, pytest can still clean
        for each in (outside, locked, locked / "deeper", hidden):
            if os.path.lexists(each):
                with contextlib.suppress(OSError):
                    each.chmod(0o700)


JUNCTION_WHERE = ("inside an agent's folder", "in place of an agent's folder")


@pytest.mark.parametrize("where", JUNCTION_WHERE)
@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("a junction", marks=ON_WINDOWS),
        pytest.param(
            "a symbolic link told as Windows tells a junction",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="Windows' os.path.islink is C code no stand-in reaches: a real junction",
            ),
        ),
    ],
)
def test_removal_never_goes_through_a_junction_an_agent_left(
    processes: dict[int, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    where: str,
) -> None:
    """JF1's sweep: before an ended agent's folder goes, what it left read-only is made
    writable, never through a link. ``os.walk(followlinks=False)`` and ``os.path.islink`` say
    a Windows junction is none, so the walk went into one and made writable the folders, and
    on Windows the files, that it reached outside the agent's folder; a junction in place of
    the folder (its ``lstat`` a folder's) was taken for the folder and made writable whole.
    Nothing outside the agent's folder is changed now, and the removal after it goes through
    no junction either. A real junction on Windows; elsewhere a symbolic link told as Windows
    tells a junction. Not on Windows: there ``os.path.islink`` and ``os.path.isdir``, which the
    old walk asked, are C code (``nt._path_islink``, 3.12 on) that the stand-in's ``os.lstat``
    cannot reach, so it would see the symbolic link (CI, the first run of this test)."""
    directory = _dir("aaaaaa", kind="launch", pid=12)
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    keep = outside / "keep"
    keep.write_text("mine")
    keep.chmod(stat.S_IREAD)  # on Windows, the read-only flag
    for folder in (outside / "sub", outside):
        folder.chmod(0o500)
    flags = {each: stat.S_IMODE(os.stat(each).st_mode) for each in (outside, outside / "sub", keep)}
    if where == JUNCTION_WHERE[0]:
        link = directory / "linked"
    else:
        link = paths.agent_tmp_dir("bbbbbb")
        record = {"kind": "launch", "pid": 13, "started": "t0", "at": NOW.isoformat()}
        agent_tmp.owner_path("bbbbbb").write_text(json.dumps(record))
    if kind == "a junction":
        _junction(link, outside)
        assert getattr(os.lstat(link), "st_reparse_tag", None) == JUNCTION_TAG, "a junction"
        told: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
    else:
        link.symlink_to(outside, target_is_directory=True)
        told = _told_as_windows_tells_a_junction(monkeypatch, link)
    try:
        with told:
            assert os.path.isdir(link) and not os.path.islink(link), "the premise: a junction"
            assert agent_tmp.ended_dirs(now=NOW) == [directory], "a junction is no agent's folder"
            assert agent_tmp.remove_dir(directory) and not os.path.lexists(directory)
            assert not agent_tmp.remove_dir(link), "a junction in place of a folder never goes"

        now = {each: stat.S_IMODE(os.stat(each).st_mode) for each in flags}
        assert now == flags, "nothing a junction reaches is made writable"
        assert keep.read_text() == "mine" and (outside / "sub").is_dir()
        assert os.path.lexists(link) is (where == JUNCTION_WHERE[1])
    finally:  # what a failure leaves, pytest can still clean
        keep.chmod(stat.S_IREAD | stat.S_IWRITE)
        for folder in (outside, outside / "sub"):
            with contextlib.suppress(OSError):
                folder.chmod(0o700)


MADE_WHERE = ("in place of the root, <home>/tmp", "in place of the agent's folder")


@pytest.mark.parametrize("where", MADE_WHERE)
@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("a junction", marks=ON_WINDOWS),
        pytest.param(
            "a symbolic link told as Windows tells a junction",
            marks=pytest.mark.skipif(
                sys.platform == "win32", reason="a real junction is made there instead"
            ),
        ),
    ],
)
def test_a_junction_in_place_of_the_temp_folder_is_refused(
    roomy: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, where: str
) -> None:
    """JF2: ``_make`` asked ``S_ISDIR`` of each folder's ``lstat`` alone, which a Windows
    junction's is, so a junction at ``<home>/tmp`` or ``<home>/tmp/<key>`` passed: the agent's
    temp folder was where it leads, made there and made ``0700`` there. It is refused now, as a
    symbolic link is (``test_a_link_in_place_of_the_dir_is_refused``), with nothing made or
    changed where it leads and the inherited temp folder kept. A real junction on Windows;
    elsewhere a symbolic link told as Windows tells a junction."""
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o755)
    mode = stat.S_IMODE(os.stat(outside).st_mode)
    root = paths.agent_tmp_root()
    if where == MADE_WHERE[0]:
        root.parent.mkdir(parents=True, exist_ok=True)
        link = root
    else:
        root.mkdir(parents=True)
        link = paths.agent_tmp_dir("abc234")
    if kind == "a junction":
        _junction(link, outside)
        assert getattr(os.lstat(link), "st_reparse_tag", None) == JUNCTION_TAG, "a junction"
        told: contextlib.AbstractContextManager[None] = contextlib.nullcontext()
    else:
        link.symlink_to(outside, target_is_directory=True)
        told = _told_as_windows_tells_a_junction(monkeypatch, link)
    env = {TMP_KEY_ENV: "abc234"}
    environ: dict[str, str] = {}

    with told:
        assert stat.S_ISDIR(os.lstat(link).st_mode), "the premise: its lstat is a folder's"
        said = agent_tmp.prepare(env, environ=environ)

    assert said is not None and "could not be made" in said and "junction" in said
    assert not any(var in env for var in agent_tmp.VARS) and environ == {}
    assert list(outside.iterdir()) == [], "nothing is made where the junction leads"
    assert stat.S_IMODE(os.stat(outside).st_mode) == mode, "nor is it made 0700"


# --- a sandboxed Codex may write its own TMPDIR, inside the home it holds read-only -----


def _table(
    env: dict[str, str], argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> dict[str, str] | None:
    """What ``start_for_launch`` hands Codex as its filesystem table; ``None`` when it hands
    none (no store profile: the operator's sandbox). Its broker is never started."""

    def not_started(directory: Path, env: object) -> None:
        raise RuntimeError("not started in this test")

    monkeypatch.setattr(store_broker, "run_broker", not_started)
    launched, _ = store_broker.start_for_launch(env, get_adapter("codex"), argv)
    key = f"permissions.{PERMISSION_PROFILE}.filesystem="
    found = [arg for arg in launched if arg.startswith(key)]
    if not found:
        return None
    table: dict[str, str] = tomllib.loads(f"t = {found[-1].partition('=')[2]}")["t"]
    return table


@pytest.mark.parametrize(
    ("case", "seat", "own", "writes"),
    [
        ("the store's profile, a coder", "workspace", True, True),
        ("the store's profile, a read-only reviewer", "read_only", True, True),
        ("a TMPDIR outside the home: Codex's own rule", "workspace", False, False),
        ("the operator's sandbox, no store profile", None, True, None),
    ],
)
def test_a_sandboxed_codex_may_write_its_own_tmpdir_in_the_home_it_holds_read_only(
    case: str,
    seat: str | None,
    own: bool,
    writes: bool | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review of #643, the MAJOR: under the store's profile a sandboxed Codex holds the whole
    rlx home read-only, and its TMPDIR is in it. Its own directory is writable within (the
    more specific path winning, as its broker's inbox is), to every seat; its owner record
    stays read-only; another TMPDIR adds nothing.

    The env names it as a launch does here (:func:`agent_tmp.prepare`): ``TMPDIR`` on POSIX,
    ``TEMP`` and ``TMP`` on Windows, where Codex runs under the same profile (CI on 3e689512
    set ``TMPDIR`` alone, which no Windows launch does)."""
    monkeypatch.chdir(tmp_path)
    mine = paths.agent_tmp_dir("abc234").resolve() if own else tmp_path / "T"
    env = {"AISQUARE_LAUNCH_ID": "launch-57", **dict.fromkeys(agent_tmp.VARS, str(mine))}
    codex = get_adapter("codex")
    argv = (
        ["codex", *codex.store_access(seat, store_dir())]  # type: ignore[arg-type]
        if seat is not None
        else ["codex", "--sandbox", "workspace-write"]
    )

    table = _table(env, argv, monkeypatch)

    if writes is None:
        assert table is None, case
        return
    assert table is not None and table[str(store_dir())] == "read", case
    assert (table.get(str(mine)) == "write") is writes, case
    owner = paths.agent_tmp_root().resolve() / "abc234.owner"
    assert table.get(str(owner)) != "write", "the record beside it stays the home's"


# --- what stays shared ------------------------------------------------------------------


def test_a_tmux_server_started_from_an_agent_keeps_the_tmpdir_it_inherited() -> None:
    inside = {"TMPDIR": "/home/u/.rlx/tmp/abc234", OUTER_TMPDIR_ENV: "/var/folders/x/T/"}
    assert tmux_client_env(inside)["TMPDIR"] == "/var/folders/x/T/"
    client = tmux_client_env({"TMPDIR": "/home/u/.rlx/tmp/abc234", OUTER_TMPDIR_ENV: ""})
    assert "TMPDIR" not in client and OUTER_TMPDIR_ENV not in client
    assert tmux_client_env({"TMPDIR": "/tmp", TMP_KEY_ENV: "abc234"}) == {"TMPDIR": "/tmp"}


def test_a_repository_made_in_an_agents_dir_is_a_throwaway() -> None:
    assert paths.agent_tmp_root() in usage_stats._ephemeral_roots()


# --- a socket bound in pytest's tmp_path fits under the TMPDIR a launch leaves ----------


@pytest.fixture
def short_home() -> Iterator[Path]:
    """A home as short as a person's: under ``/tmp``, resolved as pytest resolves its own
    basetemp (``/private/tmp`` on macOS), removed after."""
    if sys.platform == "win32":
        pytest.skip("no /tmp and no unix sockets")
    made = Path(tempfile.mkdtemp(prefix="r57.", dir="/tmp")).resolve()
    try:
        yield made
    finally:
        shutil.rmtree(made, ignore_errors=True)


@pytest.fixture
def tiny_root() -> Iterator[Path]:
    """A directory under ``/tmp`` as short as one can be, NOT resolved: ``prepare`` measures
    the home it is named verbatim, so a home under it gives agent directories from 27 bytes up
    (a person's is 28-29). Removed after."""
    if sys.platform == "win32":
        pytest.skip("no /tmp, and no socket cap on Windows")
    made = Path(tempfile.mkdtemp(prefix="h", dir="/tmp"))
    try:
        yield made
    finally:
        shutil.rmtree(made, ignore_errors=True)


#: The agent directory of a home as long as a person's (``/Users/runner/.rlx/tmp/abc234``).
A_PERSONS = 29

#: The agent directory of a fleet checker's 172-byte scratch home (reviewer #4016).
A_CHECKERS = 172 + len("/.rlx/tmp/abc234")

#: The ``USER`` the child pytest runs as. It names ``pytest-of-<USER>`` in the socket's path,
#: so the run's own (one of 16 characters already failed, reviewer #4031) would make the
#: result depend on who runs it. CI's runners are ``runner``.
A_USER = "runner"


def _a_dir_of(length: int, under: Path) -> Path:
    """A new directory under ``under`` whose path is ``length`` bytes, or the shortest one under
    it can be: a socket that binds under a longer path binds under the shorter one too."""
    pad = max(length - len(os.fsencode(under)) - 1, 1)
    directory = under / ("d" * pad)
    directory.mkdir(mode=0o700)
    return directory


def _a_socket_in_tmp_path_under(
    tmpdir: Path, short_home: Path, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    """A child pytest run as :data:`A_USER` with ``tmpdir`` as TMPDIR, binding a socket in
    ``tmp_path`` from a test whose name is at pytest's 30-character cap: the run, for the test
    to judge."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_bind.py").write_text(
        textwrap.dedent(
            """
            import socket

            def test_a_name_long_enough_to_reach_the_cap_of_pytest(tmp_path):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.bind(str(tmp_path / "s.sock"))
            """
        )
    )
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(short_home),
        "TMPDIR": str(tmpdir),
        "USER": A_USER,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", os.devnull,
         "--rootdir", str(suite), str(suite / "test_bind.py")],
        cwd=suite, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


def _bound(done: subprocess.CompletedProcess[str]) -> bool:
    return done.returncode == 0 and "1 passed" in done.stdout


def _prepared_at(
    length: int, root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str | None, dict[str, str], dict[str, str], int]:
    """``prepare`` under a home (``RLX_HOME``, under ``root``) whose agent directories are
    ``length`` bytes, or the shortest ``root`` allows: the branch depends on the length alone,
    at most :data:`agent_tmp.MAX_BYTES` or over. Returns its line, the agent's env, this
    process's environ (a stand-in) and the length measured."""
    shortest = len(os.fsencode(root)) + len("/h/tmp/abc234")
    length = max(length, shortest)
    home = root / ("h" * (length - shortest + 1))
    monkeypatch.setenv(paths.RLX_HOME_ENV, str(home))
    assert len(os.fsencode(paths.agent_tmp_dir("abc234"))) == length
    monkeypatch.setattr(tempfile, "tempdir", tempfile.tempdir)
    env = {"TMPDIR": "/inherited"}
    environ: dict[str, str] = {}
    return agent_tmp.prepare(env, environ=environ), env, environ, length


def _its_own(said: str | None, env: dict[str, str], length: int) -> bool:
    """``prepare``'s own-dir branch: no line, and TMPDIR its own directory of ``length``."""
    own = Path(env.get("TMPDIR", ""))
    return (
        said is None
        and own.parent == paths.agent_tmp_root()
        and own.is_dir()
        and len(os.fsencode(own)) == length
    )


def _the_inherited_one(
    said: str | None, env: dict[str, str], environ: dict[str, str], length: int
) -> bool:
    """``prepare``'s fallback: its one line, naming ``length``, the agent's TMPDIR and this
    process's environ as they were, nothing made under the home."""
    return (
        said is not None
        and said.startswith("agent temp: ")
        and f"would be {length} bytes, over the {agent_tmp.MAX_BYTES} " in said
        and said.endswith("it keeps the inherited one")
        and env == {"TMPDIR": "/inherited"}
        and environ == {}
        and not paths.agent_tmp_root().exists()
    )


@posix
def test_at_the_developers_home_length_prepare_takes_its_branch(
    tiny_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the developer's home's length, as the run found it (each test's own ``HOME`` is a
    sandbox, #54; only its length is read, nothing in it): an agent directory of at most
    :data:`agent_tmp.MAX_BYTES` is the agent's own, a longer one (every fleet checker's
    scratch home) keeps the inherited TMPDIR (#66). A home shorter than a scratch one can be
    is measured at the shortest (27 bytes): the same branch.

    Whether a socket fits is proved apart, at a person's length and under the fallback
    (``test_both_lengths_of_home_take_a_socket_whoever_runs_them``). Between them lies a band
    this does not bind in: an agent directory of 39-49 bytes (a 23-33-byte home) is the
    agent's own, yet a socket in pytest's ``tmp_path`` under it (about 65 bytes more as
    ``runner``) is past macOS's 104-byte ``sun_path``. That is no worse than macOS's own
    ``TMPDIR`` (49 bytes, which ``MAX_BYTES`` is), where the same socket fails the same way:
    ``MAX_BYTES`` promises a directory no longer than that one, not a socket that fits.
    """
    real = len(os.fsencode(conftest._DEVELOPERS_HOME / ".rlx" / "tmp" / "abc234"))
    said, env, environ, measured = _prepared_at(real, tiny_root, monkeypatch)
    if real <= agent_tmp.MAX_BYTES:
        assert _its_own(said, env, measured), f"a {real}-byte agent dir: {said} {env}"
    else:
        assert measured == real
        assert _the_inherited_one(said, env, environ, real), f"a {real}-byte agent dir: {said}"


@posix
@pytest.mark.parametrize(
    "length",
    [A_PERSONS, agent_tmp.MAX_BYTES + 1, A_CHECKERS],
    ids=["a person's home: its own", "a byte too long: the inherited one", "a checker's home"],
)
def test_both_lengths_of_home_take_a_socket_whoever_runs_them(
    length: int,
    short_home: Path,
    tiny_root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both branches at lengths padded here, so neither depends on who runs the suite (#66):
    ``prepare``'s branch at ``length``, then a socket in ``tmp_path`` (the child as
    :data:`A_USER`). At a person's length the agent's own directory takes it. Over
    :data:`agent_tmp.MAX_BYTES` the inherited TMPDIR is kept, and the socket binds under a
    stand-in for it of a person's length too, so that bind repeats the first one: what is
    proved there is that the fallback leaves the socket where it was before rlx."""
    said, env, environ, measured = _prepared_at(length, tiny_root, monkeypatch)
    assert measured == length, "the premise: a scratch home of exactly that length"
    if length <= agent_tmp.MAX_BYTES:
        assert _its_own(said, env, length), f"a {length}-byte agent dir: {said} {env}"
    else:
        assert _the_inherited_one(said, env, environ, length), f"a {length}-byte dir: {said}"
    done = _a_socket_in_tmp_path_under(_a_dir_of(A_PERSONS, short_home), short_home, tmp_path)
    assert _bound(done), f"a {A_PERSONS}-byte TMPDIR: " + done.stdout + done.stderr


def test_the_socket_bind_itself_needs_no_room_beyond_sun_path(short_home: Path) -> None:
    """The child's check can fail: the same bind under a path past sun_path is refused."""
    if not hasattr(socket, "AF_UNIX"):
        pytest.skip("no unix sockets here")
    deep = short_home / ("x" * 120)
    deep.mkdir()
    with (
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock,
        pytest.raises(OSError),
    ):
        sock.bind(str(deep / "s.sock"))


# --- rlx tidy's rule: ended_dirs plans it, tidy's one delete removes it (#3494) ------------

tidy_only_deletes_on_posix = pytest.mark.skipif(
    sys.platform == "win32",
    reason="rlx tidy deletes nothing on native Windows in 0.10.2 (manager #3647)",
)


def _tidy_plan(tmp_path: Path) -> tidy.Plan:
    """``tidy.plan()``, once every root it may delete under is shown to be the sandbox's."""
    made = tidy.plan()
    sandbox = tmp_path.resolve()
    for root in (*made.roots.trees, *made.roots.temp, *made.roots.locks):
        assert root.is_relative_to(sandbox), f"{root} is outside the sandbox"
    assert paths.agent_tmp_root().resolve() in made.roots.temp
    return made


def _agent_items(made: tidy.Plan) -> list[Path]:
    return [item.path for item in made.items if item.rule == tidy.AGENT_TMPDIR]


@tidy_only_deletes_on_posix
def test_tidy_frees_exactly_the_dirs_ended_dirs_lists_with_their_owner_records(
    project: ProjectInfo,
    processes: dict[int, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planned from ``agent_tmp.ended_dirs`` and removed through tidy's one guarded delete
    (``tidy._remove``, ruling #3494), each path the dry run listed, with its size."""
    now = datetime.now(UTC)
    ended, live, recent, paused = (
        _dir(k, pid=9999, at=now - timedelta(hours=1))
        for k in ("aaaaaa", "bbbbbb", "cccccc", "dddddd")
    )
    running = _dir("eeeeee", pid=4242, at=now - timedelta(hours=1))
    processes[4242] = "t0"  # its process still runs: the row's end is not the agent's
    (ended / "pytest-of-someone" / "basetemp.bin").write_bytes(b"x" * 8192)
    _row(project, "aaaaaa", ended=now - timedelta(hours=1), label="coder-1")
    _row(project, "bbbbbb", ended=None, label="coder-2")
    _row(project, "cccccc", ended=now - timedelta(minutes=2), label="coder-3")
    _row(project, "dddddd", ended=now - timedelta(days=3), paused=now, label="coder-4")
    _row(project, "eeeeee", ended=now - timedelta(days=1), label="coder-5")
    owner = agent_tmp.owner_path("aaaaaa")

    made = _tidy_plan(tmp_path)

    assert _agent_items(made) == [ended, owner]
    assert {item.rule for item in made.items if item.path in (ended, owner)} == {"agent tmpdir"}
    assert next(i for i in made.items if i.path == ended).bytes >= 8192, "its size is said"
    assert all(d.exists() for d in (ended, live, recent, paused, running)), "a plan reads only"
    shown = json.loads(CliRunner().invoke(app, ["--json", "tidy", "--dry-run"]).stdout)
    assert shown["counts"].get(tidy.AGENT_TMPDIR) == 2
    assert [p["path"] for p in shown["paths"] if p["rule"] == tidy.AGENT_TMPDIR] == [
        str(ended),
        str(owner),
    ]

    through: list[Path] = []
    remove = tidy._remove

    def guarded(path: Path, roots: tidy.Roots) -> None:
        through.append(path)
        remove(path, roots)

    monkeypatch.setattr(tidy, "_remove", guarded)
    report = tidy.apply(made)

    assert through == [ended, owner], "every delete is tidy's guarded one"
    assert [i.path for i in report.freed if i.rule == tidy.AGENT_TMPDIR] == [ended, owner]
    assert not ended.exists() and not owner.exists()
    assert all(d.exists() for d in (live, recent, paused, running))
    assert all(agent_tmp.owner_path(d.name).exists() for d in (live, recent, paused, running))


@tidy_only_deletes_on_posix
def test_tidy_keeps_an_ended_agents_dir_holding_a_repository_and_names_it(
    project: ProjectInfo, processes: dict[int, str], tmp_path: Path
) -> None:
    """rlx tidy never deletes a git repository (manager #3585): a clone an agent made in its
    TMPDIR keeps the whole directory, the clone named with its size; so does a folder tidy
    cannot look through, where one could be."""
    now = datetime.now(UTC)
    cloned, unread = _dir("aaaaaa", pid=9999), _dir("bbbbbb", pid=9999)
    _row(project, "aaaaaa", ended=now - timedelta(hours=1), label="coder-1")
    _row(project, "bbbbbb", ended=now - timedelta(hours=1), label="coder-2")
    clone = cloned / "scratch" / "repo"
    (clone / ".git").mkdir(parents=True)
    (clone / "README").write_text("work no ref may hold")
    locked = unread / "locked"
    locked.mkdir()
    locked.chmod(0o000)
    try:
        made = _tidy_plan(tmp_path)
        report = tidy.apply(made)
    finally:
        locked.chmod(0o700)

    assert _agent_items(made) == []
    kept = {k.path: k for k in made.kept if k.rule == tidy.AGENT_TMPDIR}
    assert set(kept) == {clone, unread}
    assert kept[clone].why == tidy.NEVER_A_REPOSITORY and (kept[clone].bytes or 0) > 0
    assert kept[unread].why == tidy.UNSEEN_THROUGH
    assert report.freed == [] and (clone / "README").exists() and locked.exists()
    assert agent_tmp.owner_path("aaaaaa").exists() and agent_tmp.owner_path("bbbbbb").exists()


@tidy_only_deletes_on_posix
def test_an_ended_agents_dir_counts_to_its_board_and_a_plan_without_sizes_walks_no_clone(
    project: ProjectInfo, processes: dict[int, str], tmp_path: Path
) -> None:
    """Where #57 meets #59's periodic job: each item counts to its agent's board (its fleet
    row's), so a pass that frees GBs of agent temp says so on that board; and the job's plan
    (``size_kept=False``) walks no clone it keeps, as no other rule's does."""
    now = datetime.now(UTC)
    ended, cloned = _dir("aaaaaa", pid=9999), _dir("bbbbbb", pid=9999)
    _row(project, "aaaaaa", ended=now - timedelta(hours=1), label="coder-1")
    _row(project, "bbbbbb", ended=now - timedelta(hours=1), label="coder-2")
    clone = cloned / "scratch" / "repo"
    (clone / ".git").mkdir(parents=True)
    (clone / "README").write_text("work no ref may hold")

    made = _tidy_plan(tmp_path)
    unsized = tidy.plan(size_kept=False)

    assert _agent_items(made) == [ended, agent_tmp.owner_path("aaaaaa")]
    assert {item.board for item in made.items if item.rule == tidy.AGENT_TMPDIR} == {project.id}
    [sized] = [k.bytes for k in made.kept if k.path == clone]
    assert sized is not None and sized > 0
    assert [k.bytes for k in unsized.kept if k.path == clone] == [None]
    report = tidy.PassReport(
        at=now, freed_bytes=2 * 10**9, freed={tidy.AGENT_TMPDIR: 2}, not_freed=0, kept=1
    )
    assert tidy.receipt_text(report) == "tidy freed 2.0 GB: 2 agent temp paths"


@tidy_only_deletes_on_posix
def test_tidy_asks_again_before_it_frees_and_skips_what_no_longer_holds(
    project: ProjectInfo, processes: dict[int, str], tmp_path: Path
) -> None:
    """Each item is re-checked just before it goes (review of #58, M-d): an agent whose process
    is back, or a dir a repository appeared in, is skipped and said so, never freed."""
    now = datetime.now(UTC)
    back, cloned = _dir("aaaaaa", pid=11), _dir("bbbbbb", pid=12)
    _row(project, "aaaaaa", ended=now - timedelta(hours=1), label="coder-1")
    _row(project, "bbbbbb", ended=now - timedelta(hours=1), label="coder-2")
    made = _tidy_plan(tmp_path)
    assert sorted(_agent_items(made)) == sorted(
        [back, agent_tmp.owner_path("aaaaaa"), cloned, agent_tmp.owner_path("bbbbbb")]
    )

    processes[11] = "t0"  # its agent's process runs again (a restart replays its key)
    (cloned / "repo" / ".git").mkdir(parents=True)
    report = tidy.apply(made)

    why = {item.path: reason for item, reason in report.not_freed}
    assert why[back] == "skipped: the agent is no longer ended"
    assert why[cloned] == "skipped: a repository is there now"
    assert back.exists() and cloned.exists() and report.freed == []
    assert agent_tmp.owner_path("aaaaaa").exists() and agent_tmp.owner_path("bbbbbb").exists()


def test_tidys_one_delete_takes_an_agents_dir_never_the_root_nor_through_a_link(
    tmp_path: Path,
) -> None:
    root = paths.agent_tmp_root()
    inside = _dir("aaaaaa")
    roots = tidy._roots([], [])

    assert roots.allows(inside) and roots.allows(agent_tmp.owner_path("aaaaaa"))
    assert not roots.allows(root), "the root itself is never deleted"
    assert not roots.allows(tmp_path / "elsewhere")
    if sys.platform != "win32":
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (root / "zzzzzz").symlink_to(elsewhere)
        with pytest.raises(tidy.Refused):
            tidy._remove(root / "zzzzzz", roots)
        assert elsewhere.exists()


def test_an_ended_agents_scratch_clone_with_unpushed_work_is_never_swept_and_tidy_names_it(
    tmux: FakeTmux, project: ProjectInfo, processes: dict[int, str], tmp_path: Path
) -> None:
    """Manager on #57: no path of rlx's deletes a git repository (#3585). An agent that cloned
    into its TMPDIR and committed there, pushing nowhere, ends: the sweep (reap, the watcher,
    every listing) keeps the whole directory and the commit in it, and ``rlx tidy`` names the
    clone with its size. The ended directory beside it, with no repository, goes."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git("init", "-q", "-b", "main", cwd=origin)
    (origin / "README").write_text("v1\n")
    _git("add", "README", cwd=origin)
    _git("commit", "-qm", "v1", cwd=origin)
    now = datetime.now(UTC)
    scratch, plain = (_dir(k, pid=9999, at=now - timedelta(hours=1)) for k in ("aaaaaa", "bbbbbb"))
    _row(project, "aaaaaa", ended=now - timedelta(hours=1), label="coder-1")
    _row(project, "bbbbbb", ended=now - timedelta(hours=1), label="coder-2")
    clone = scratch / "work"
    _git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    (clone / "README").write_text("v2, pushed nowhere\n")
    _git("commit", "-qam", "unpushed", cwd=clone)
    unpushed = _git("rev-parse", "HEAD", cwd=clone)
    assert _git("rev-parse", "origin/main", cwd=clone) != unpushed, "no ref outside has it"

    assert agent_tmp.ended_dirs(now=now) == [scratch, plain], "both agents ended"
    assert agent_tmp.sweep_ended(now=now) == [plain] and not plain.exists()
    assert fleet_service.reap(project).temp_dirs_removed == []

    assert _git("rev-parse", "HEAD", cwd=clone) == unpushed, "the unpushed commit is there"
    assert (clone / "README").read_text() == "v2, pushed nowhere\n"
    assert agent_tmp.owner_path("aaaaaa").exists()
    made = tidy.plan()
    named = [(k.path, k.why) for k in made.kept if k.rule == tidy.AGENT_TMPDIR]
    assert named == [(clone, tidy.NEVER_A_REPOSITORY)]
    assert all((k.bytes or 0) > 0 for k in made.kept if k.path == clone), "with its size"
    assert _agent_items(made) == [], "tidy frees nothing of it either"
