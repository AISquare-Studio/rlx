"""#91, acceptance 3: ``fleet ls --follow`` is quiet and cheap over a fleet where nothing changes.

rlx.app's whole budget while visible is 1% of a core. With ``--every-project --follow`` over 15
agents in 3 projects, and ``--follow`` over one project's 5, nothing changing, each follower
prints only its start batch (with ``synced``). Its quiet minute is measured inside the one
process, from its start batch to 60 s later, its own CPU and its waited-for children's (its tmux
clients): from ``/proc/<pid>/stat`` (utime, stime, cutime, cstime) on Linux, and elsewhere from
the lines the follower writes when ``RLX_TEST_FOLLOW_CPU_FILE`` names a file
(``fleet_follow.cpu_mark``). The start, which a long history makes dearer, is no part of it.

Asserted on CI, and where ``RLX_TEST_FOLLOW_BUDGET=1`` asks (:data:`BUDGET_ENV`), the one
check generous enough for a shared runner:

- a quiet minute, with and without 500 ended rows beside the 15 live ones, costs less than ONE
  cold ``rlx --json fleet ls --all``, measured in the same test on the same machine: rlx.app's
  yardstick, as polling is 30 of those a minute.

Asserted only where ``RLX_TEST_FOLLOW_BUDGET=1`` asks:

- the minute with history costs at most 1.6 times the minute without, plus 0.05 s. Each ended
  row is derived once, so history does not grow a tick; what it may add is the store's half
  read again every 30 s, O(n) in the rows. A shared runner's minute swings more than that
  (run 49121438178: 0.49 s, then 0.87 s with history, 1.78 times, beside a cold ``ls`` of
  2.0 s), so CI does not ask it. Whether history grows a tick is held deterministically, on
  every OS, by tests/test_fleet_ls_follow.py's count of derivations across reads (F9);
- off CI (whose cores are slower), the absolute budget, 0.6 s in the minute, 1% of a core.

A developer's Mac can run the follower's whole tree slower for a while, its own CPU and its
tmux clients' alike about 2.5 times, while a CPU-bound cold ``ls`` is not: the same code read
0.65 to 0.74 s for twenty minutes, and 0.24 s alone and 0.26 s in this test either side (#91's
profile: 0.12 s its own, 0.12 s its 30 tmux listings a minute; its 240 polls about 0.02 s).
So none of the checks is sprung on a local suite: they are asked for. Every run says its numbers as
a :class:`FollowCost` warning, which pytest's summary shows, CI's too.

On the suite's REAL tmux, on the test's private socket (``tests/conftest.py``'s
``no_real_fleet``: every ``-L`` name resolves under a ``TMUX_TMPDIR`` of the test's own, never
the owner's ``asq``). The agents are real ``fleet spawn``s of a stand-in ``claude`` that prints
one line and waits. Skipped where tmux is missing (CI's Linux test job installs it) and on
Windows.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import warnings
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet_follow
from tests.live_fleet import (
    LIVE,
    FollowerProcess,
    child_env,
    follower_argv,
    hook,
    reap_within,
    rlx,
    settle,
    spawned_fleet,
)

pytestmark = [LIVE, pytest.mark.usefixtures("keychain_fake_for_children")]

QUIET_SECONDS = 60.0
BUDGET_SECONDS = 0.6
"""1% of a core over :data:`QUIET_SECONDS`: asserted off CI where :data:`BUDGET_ENV` asks."""
BUDGET_ENV = "RLX_TEST_FOLLOW_BUDGET"
"""``RLX_TEST_FOLLOW_BUDGET=1``: assert the cold-``ls`` yardstick (CI always does), the history
ratio and, off CI, the absolute budget, on this machine as it is now."""
PROJECTS = 3
AGENTS_PER_PROJECT = 5
HISTORY = 500
"""Ended rows added across the projects for the second minute (the manager's history check):
``--all`` lists them all, and each is derived once (``fleet._statuses``'s ``settled``)."""
HISTORY_SCALE = 1.6
HISTORY_SLACK = 0.05
"""The second minute's bound where :data:`BUDGET_ENV` asks: at most :data:`HISTORY_SCALE` times
the first, plus this. 1.6, not 1.25: run 49088595570's Linux runners spent 0.46 and 0.47 s with
history beside 0.32 s without, the store's re-read every 30 s on their slower disks; a row
derived on every read costs far more (F9: 0.906 s beside 0.295 s here). Not on CI by itself:
run 49121438178 read 1.78 times with nothing wrong."""
ON_CI = bool(os.environ.get("CI"))
ASKED = os.environ.get(BUDGET_ENV) == "1"

Made = list[tuple[ProjectInfo, Path, list[FleetAgent]]]


class FollowCost(UserWarning):
    """The numbers this check measured, said on every run."""


@pytest.fixture
def fleet(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Made:
    """15 agents in 3 projects on the test's own tmux server, nothing changing."""
    return spawned_fleet(tmp_path, monkeypatch, PROJECTS, AGENTS_PER_PROJECT)


def _proc_cpu(pid: int) -> float:
    """``pid``'s CPU seconds so far, its own and its waited-for children's (Linux's ``/proc``)."""
    if sys.platform != "linux":  # the callers ask on Linux only; this says so to mypy
        raise NotImplementedError("/proc is Linux's")
    stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    fields = stat[stat.rindex(")") + 2 :].split()  # from field 3, state: past a name with spaces
    utime, stime, cutime, cstime = (int(fields[n]) for n in (11, 12, 13, 14))  # fields 14-17
    return (utime + stime + cutime + cstime) / os.sysconf("SC_CLK_TCK")


def _marks(file: Path) -> dict[str, float]:
    """The follower's CPU lines (``fleet_follow.cpu_mark``): each mark's own plus children's."""
    if not file.exists():
        return {}
    lines = [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]
    return {line["mark"]: line["own"] + line["children"] for line in lines}


class Measured:
    """One follower, its quiet cost measured from its start batch."""

    def __init__(self, folder: Path, name: str, *words: str, start_lines: int) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.file = folder / f"cpu-{name}.jsonl"
        self.follower = FollowerProcess(
            *words, env={**child_env(), fleet_follow.CPU_FILE_ENV: str(self.file)}
        )
        self.start_lines = start_lines
        self.at_start = 0.0

    def _cpu(self) -> float:
        return _proc_cpu(self.follower.process.pid)

    def begin(self) -> None:
        """Waits for its start batch and its start mark; its CPU then."""
        self.follower.wait_for(self.start_lines, seconds=180)
        deadline = time.monotonic() + 30
        while "synced" not in _marks(self.file):
            assert time.monotonic() < deadline, ("no start mark", self.follower.argv)
            time.sleep(0.05)
        self.at_start = self._cpu() if sys.platform == "linux" else _marks(self.file)["synced"]

    def finish(self) -> float:
        """Ends it; its CPU since its start batch."""
        at_end = self._cpu() if sys.platform == "linux" else None
        self.follower.end()
        if at_end is None:
            at_end = _marks(self.file)["end"]
        return at_end - self.at_start


def _quiet_minute(folder: Path, one: ProjectInfo) -> tuple[dict[str, float], dict[str, list[str]]]:
    """Each follower's minute with nothing changing, and the lines each printed."""
    every = Measured(folder, "every", "--every-project", "--follow", start_lines=PROJECTS + 1)
    single = Measured(folder, "single", "-P", one.id, "--follow", start_lines=1)
    every.begin()
    single.begin()
    time.sleep(QUIET_SECONDS)
    spent = {"every": every.finish(), "single": single.finish()}
    return spent, {"every": every.follower.lines, "single": single.follower.lines}


def _cold_ls(project: ProjectInfo) -> float:
    """One cold ``rlx --json fleet ls --all -P <project>``: its CPU and its children's."""
    process = subprocess.Popen(
        follower_argv("-P", project.id),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=child_env(),
    )
    code, spent = reap_within(process.pid, 120)
    process.returncode = code
    assert code == 0, code
    return spent


def _add_history(made: Made) -> None:
    """:data:`HISTORY` ended rows of earlier agents, spread over the projects."""
    now = datetime.now(UTC)
    with store_session() as store:
        for n in range(HISTORY):
            project, root, _ = made[n % PROJECTS]
            began = now - timedelta(days=2, minutes=n)
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_history_{n:04d}",
                    project_id=project.id,
                    label=f"history-{n}",
                    role="coder",
                    pane_id=f"%{10_000 + n}",
                    cwd=root,
                    created_at=began,
                    ended_at=began + timedelta(minutes=30),
                    exit_status=0,
                )
            )


def test_a_quiet_minute_costs_less_than_one_cold_ls_and_history_does_not_grow_it(
    fleet: Made, tmp_path: Path
) -> None:
    one = fleet[0][0]
    cold = min(_cold_ls(one) for _ in range(2))  # the cheaper: the yardstick at its strictest
    live, live_lines = _quiet_minute(tmp_path / "live", one)
    _add_history(fleet)
    history, history_lines = _quiet_minute(tmp_path / "history", one)
    said = (
        f"one cold fleet ls --all: {cold:.3f} s; a quiet {QUIET_SECONDS:.0f} s, 15 live rows: "
        f"{live}; with {HISTORY} ended rows too: {history}; CI: {ON_CI}; {BUDGET_ENV}: {ASKED}"
    )
    warnings.warn(said, FollowCost, stacklevel=1)

    for lines in (live_lines, history_lines):
        assert len(lines["every"]) == PROJECTS + 1, lines  # the start batch, then synced
        assert '"synced": true' in lines["every"][-1], lines
        assert len(lines["single"]) == 1, lines
    for name in ("every", "single"):
        if ON_CI or ASKED:
            assert live[name] < cold, (name, said)
            assert history[name] < cold, (name, said)
        if ASKED:
            assert history[name] <= HISTORY_SCALE * live[name] + HISTORY_SLACK, (name, said)
        if ASKED and not ON_CI:
            assert live[name] < BUDGET_SECONDS, (name, said)
            assert history[name] < BUDGET_SECONDS, (name, said)


# --- #88: agents on rlxd in the mix ---------------------------------------------------------

ON_RLXD_PER_PROJECT = 2
"""Of each project's :data:`AGENTS_PER_PROJECT`, the agents started on rlxd; the rest on tmux."""


def _mixed_fleet(tmp_path: Path, home: Path) -> Made:
    """:data:`PROJECTS` projects of :data:`AGENTS_PER_PROJECT` agents, :data:`ON_RLXD_PER_PROJECT`
    of each on rlxd, read until nothing changes. The stand-in ``claude`` ends in ``exec sleep``,
    so its process reads as a program of its own (``sleep``), as Claude Code's (``claude``,
    ``node``) does, and not as a shell, which a PTY's name read would never settle on."""
    from aisquare.core.orchestrator import team_project
    from aisquare.services import fleet as fleet_service
    from tests import fakebin

    bin_dir = tmp_path / "bin"
    fakebin.executable_fake(
        bin_dir, "claude", windows="", posix='echo "fake claude: $*"\nexec sleep 86400'
    )
    os.environ["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
    (home / "config.toml").write_text(
        'api_url = "http://127.0.0.1:9"\n\n[sharing]\nactive_ping = false\n\n'
        "[fleet]\nmax_agents_per_project = 10\nmin_free_mb = 0\nmax_agents_total = 0\n",
        encoding="utf-8",
    )
    made: Made = []
    for n in range(PROJECTS):
        root = tmp_path / f"mixed-{n}"
        root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        os.chdir(root)
        rlx("team", "on")
        info = team_project(root)
        with store_session() as store:
            store.onboard_project(info)
        agents = []
        for m in range(AGENTS_PER_PROJECT):
            rlx("config", "set", "fleet.host", "rlxd" if m < ON_RLXD_PER_PROJECT else "tmux")
            agent = fleet_service.spawn(info, "coder", worktree=False).agent
            hook(agent, root, "SessionStart", "session-start")
            hook(agent, root, "Stop", "stop")
            agents.append(agent)
        made.append((info, root, agents))
    settle([info for info, _, _ in made])
    return made


@pytest.mark.rlxd_interop
def test_a_quiet_minute_with_agents_on_rlxd_in_the_mix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#88's measure of #91's quiet minute with a third of the fleet on rlxd (the real rlxd
    ``RLXD_BIN`` names, in a home with a short path): each read lists rlxd's PTYs once
    (``rlxd call pty.list``) beside tmux's listing, and reads no process table once each PTY's
    program has settled. Said as a :class:`FollowCost` warning; held to one cold ``fleet ls``
    and to the budget as the tmux-only minute is (:data:`BUDGET_ENV`)."""
    import contextlib
    import shutil
    import tempfile

    from aisquare.services import upgrade_daemons
    from tests.real_rlxd import _rlxd, rlx_program

    binary = _rlxd()
    home = Path(tempfile.mkdtemp(prefix="fc-"))
    tools = home / "tools"
    tools.mkdir()
    (tools / "rlxd").symlink_to(binary)
    for name, value in (
        ("AISQUARE_HOME", str(home)),
        ("RLX_HOME", str(home)),
        ("UV_TOOL_BIN_DIR", str(tools)),
        ("RLXD_CLAUDE_BIN", str(home / "no-claude")),
        ("RLXD_RLX_BIN", rlx_program()),
    ):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.chdir(tmp_path)
    try:
        made = _mixed_fleet(tmp_path, home)
        hosts = {agent.host for _, _, agents in made for agent in agents}
        assert hosts == {"tmux", "rlxd"}, hosts
        one = made[0][0]
        cold = min(_cold_ls(one) for _ in range(2))
        spent, lines = _quiet_minute(tmp_path / "mixed", one)
        said = (
            f"one cold fleet ls --all: {cold:.3f} s; a quiet {QUIET_SECONDS:.0f} s, 15 live rows, "
            f"{PROJECTS * ON_RLXD_PER_PROJECT} on rlxd: {spent}; CI: {ON_CI}; {BUDGET_ENV}: {ASKED}"
        )
        warnings.warn(said, FollowCost, stacklevel=1)
        assert len(lines["every"]) == PROJECTS + 1, lines
        assert len(lines["single"]) == 1, lines
        for name in ("every", "single"):
            if ON_CI or ASKED:
                assert spent[name] < cold, (name, said)
            if ASKED and not ON_CI:
                assert spent[name] < BUDGET_SECONDS, (name, said)
    finally:
        with contextlib.suppress(upgrade_daemons.RlxdError):
            upgrade_daemons.Rlxd((str(binary),)).stop()
        shutil.rmtree(home, ignore_errors=True)
