"""#91: ``fleet ls --follow`` and ``--every-project``'s loop (``services.fleet_follow``), in
this process, on a scripted fleet and a fake clock: when it reads, what it prints, how it ends.

The fleet each read returns is scripted (:class:`Script`), and time is a fake clock its sleeps
advance (:class:`Clock`), so every check is exact and quick. tests/test_fleet_ls_follow_live.py
runs the real thing on a real tmux; tests/test_fleet_ls_follow_cost.py measures its cost.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.models import FleetAgent, FleetAgentStatus, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import fleet_follow
from aisquare.services.fleet_follow import Follower
from tests.test_fleet_service import FakeTmux, tmux  # noqa: F401 - the fixture, by name

START = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _project(name: str, codename: str | None = None) -> ProjectInfo:
    return ProjectInfo(id=f"prj_{name}", root=Path(f"/work/{name}"), codename=codename)


def _status(project: ProjectInfo, label: str, state: str, detail: str | None = None) -> Any:
    agent = FleetAgent(
        id=f"agt_{project.id}_{label}",
        project_id=project.id,
        label=label,
        role="coder",
        pane_id="%1",
        cwd=project.root,
        created_at=START,
    )
    return FleetAgentStatus(agent=agent, state=state, detail=detail)


def _render(project: ProjectInfo, statuses: list[FleetAgentStatus]) -> dict[str, Any]:
    return {
        "project": {"id": project.id},
        "codename": project.codename,
        "agents": [
            {"label": s.agent.label, "state": s.state, "detail": s.detail} for s in statuses
        ],
    }


@dataclass
class Clock:
    """Monotonic seconds and the wall clock, both moved by :meth:`sleep` alone; ``at`` runs
    each event once the clock reaches its second."""

    now: float = 0.0
    events: list[tuple[float, Callable[[], None]]] = field(default_factory=list)
    sleeps: int = 0

    def at(self, second: float, event: Callable[[], None]) -> None:
        self.events.append((second, event))
        self.events.sort(key=lambda pair: pair[0])

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> datetime:
        return START + timedelta(seconds=self.now)

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now = round(self.now + seconds, 6)
        while self.events and self.events[0][0] <= self.now:
            self.events.pop(0)[1]()


@dataclass
class Script:
    """The fleet each read returns: the projects listed and each one's agents, changed by the
    test as it goes; every read is logged with whether it reused the store's half."""

    projects: list[ProjectInfo]
    agents: dict[str, list[Any]]
    clock: Clock
    errors: dict[str, Exception] = field(default_factory=dict)
    reads: list[bool] = field(default_factory=list)
    """Each read: ``True`` when it read the store (no ``reuse``)."""
    stale_at: datetime | None = None

    def read(
        self, choose: Any, *, live_only: bool, reuse: Any = None, settled: Any = None
    ) -> fleet_service.FleetRead:
        self.reads.append(reuse is None)
        agents = {p.id: list(self.agents.get(p.id, [])) for p in self.projects}
        for project_id in self.errors:
            agents.pop(project_id, None)
        read_at = self.clock.wall() if reuse is None else reuse.read_at
        return fleet_service.FleetRead(
            list(self.projects),
            fleet_service.ManyAgents(agents, dict(self.errors)),
            [],
            {},
            read_at,
            self.stale_at,
        )


@dataclass
class Flag:
    """A watch that says ``value`` (the store's ``changed`` clears it once read)."""

    value: bool = False
    clears: bool = False

    def changed(self) -> bool:
        said, self.value = self.value, self.value and not self.clears
        return said

    def gone(self) -> bool:
        return self.value

    def closed(self) -> bool:
        return self.value

    def close(self) -> None:
        return None


def _follower(script: Script, clock: Clock, *, every: bool = True, **watches: Any) -> Follower:
    lines: list[dict[str, Any]] = []
    follower = Follower(
        choose=lambda store: [],
        render=_render,
        write=lines.append,
        every=every,
        clock=clock.monotonic,
        sleep=clock.sleep,
        read=script.read,
        wall=clock.wall,
        **watches,
    )
    follower.lines = lines  # type: ignore[attr-defined]
    return follower


def _lines(follower: Follower) -> list[dict[str, Any]]:
    lines: list[dict[str, Any]] = follower.lines  # type: ignore[attr-defined]
    return lines


def _stop_at(clock: Clock, follower: Follower, second: float) -> None:
    clock.at(second, lambda: setattr(follower, "stop", True))


@pytest.fixture
def three() -> tuple[list[ProjectInfo], Clock]:
    return [_project("a", "amber"), _project("b", "birch"), _project("c")], Clock()


def test_the_start_batch_then_synced_and_nothing_while_nothing_changes(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    script = Script(projects, {p.id: [_status(p, "coder-1", "waiting")] for p in projects}, clock)
    follower = _follower(script, clock, store=Flag(clears=True))
    _stop_at(clock, follower, 60)

    follower.run()

    lines = _lines(follower)
    assert [line.get("project", {}).get("id") for line in lines[:3]] == [p.id for p in projects]
    assert lines[3:] == [{"synced": True, "projects": 3}]
    # The start, then one read each 2 s (asq's cadence) up to the stop at 60 s: nothing else.
    assert len(script.reads) == 60 // 2, script.reads


def test_a_change_in_one_project_prints_that_project_alone(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    script = Script(projects, {p.id: [_status(p, "coder-1", "waiting")] for p in projects}, clock)
    store = Flag(clears=True)
    follower = _follower(script, clock, store=store)

    def hook_moves_b() -> None:
        script.agents["prj_b"] = [_status(projects[1], "coder-1", "working")]
        store.value = True  # the hook's commit

    clock.at(5.0, hook_moves_b)
    _stop_at(clock, follower, 20)

    follower.run()

    after = _lines(follower)[4:]
    assert after == [_render(projects[1], script.agents["prj_b"])]


def test_a_hooks_change_is_printed_within_a_second(three: tuple[list[ProjectInfo], Clock]) -> None:
    projects, clock = three
    script = Script(projects, {p.id: [_status(p, "coder-1", "waiting")] for p in projects}, clock)
    store = Flag(clears=True)
    follower = _follower(script, clock, store=store)
    seen: list[float] = []
    follower.write = lambda line: (seen.append(clock.now), _lines(follower).append(line))  # type: ignore[assignment,func-returns-value]

    def commit() -> None:
        script.agents["prj_a"] = [_status(projects[0], "coder-1", "working")]
        store.value = True

    clock.at(7.1, commit)
    _stop_at(clock, follower, 12)

    follower.run()

    assert len(seen) == 5 and seen[-1] - 7.1 <= 1.0, seen


def test_an_added_project_prints_its_snapshot_and_a_removed_one_its_removed_line(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    script = Script(projects, {p.id: [] for p in projects}, clock)
    store = Flag(clears=True)
    follower = _follower(script, clock, store=store)
    added = _project("d", "dune")

    def add() -> None:
        script.projects.append(added)
        store.value = True

    def remove() -> None:
        script.projects.remove(projects[0])
        store.value = True

    clock.at(5.0, add)
    clock.at(9.0, remove)
    _stop_at(clock, follower, 15)

    follower.run()

    assert _lines(follower)[4:] == [
        _render(added, []),
        {"project": {"id": "prj_a"}, "codename": "amber", "removed": True},
    ]


def test_reads_are_half_a_second_apart_however_often_the_store_changes(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    project = projects[0]
    script = Script([project], {project.id: [_status(project, "coder-1", "waiting")]}, clock)
    store = Flag(value=False, clears=False)  # a commit before every look
    follower = _follower(script, clock, every=False, store=store)
    seen: list[float] = []
    turn = iter(range(10**6))

    def write(line: dict[str, Any]) -> None:
        seen.append(clock.now)
        # every read finds a new state: what limits the lines is the coalescing alone
        script.agents[project.id] = [_status(project, "coder-1", "working", f"turn {next(turn)}")]

    follower.write = write
    clock.at(1.0, lambda: setattr(store, "value", True))
    _stop_at(clock, follower, 6)

    follower.run()

    gaps = [later - earlier for earlier, later in itertools.pairwise(seen)]
    assert gaps and min(gaps) >= fleet_follow.COALESCE, seen
    assert len(seen) <= 1 + 5 / fleet_follow.COALESCE + 1, seen


def test_a_change_that_comes_with_time_alone_is_read_on_the_timer(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    """A board row going stale, recent output ending: nothing commits, and the 2 s timer reads
    it within 2 s."""
    projects, clock = three
    project = projects[0]
    script = Script([project], {project.id: [_status(project, "coder-1", "working")]}, clock)
    follower = _follower(script, clock, every=False, store=Flag(clears=True))
    seen: list[float] = []
    follower.write = lambda line: seen.append(clock.now)
    clock.at(
        10.3,
        lambda: script.agents.__setitem__(project.id, [_status(project, "coder-1", "waiting")]),
    )
    _stop_at(clock, follower, 20)

    follower.run()

    assert len(seen) == 2 and seen[1] - 10.3 <= fleet_follow.TICK, seen


def test_the_store_is_read_again_on_a_commit_at_most_30_s_apart_and_at_a_window_end(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    script = Script(projects[:1], {}, clock)
    store = Flag(clears=True)
    follower = _follower(script, clock, every=False, store=store)
    clock.at(4.0, lambda: setattr(store, "value", True))
    _stop_at(clock, follower, 40)

    follower.run()

    fresh = [n for n, read in enumerate(script.reads) if read]
    # the start; the commit's read; then the store's half reused until 30 s after that read
    assert fresh[:2] == [0, 2], script.reads
    assert len(fresh) == 3, script.reads
    script.reads.clear()
    script.stale_at = clock.wall() + timedelta(seconds=3)
    follower.stop = False
    _stop_at(clock, follower, clock.now + 10)
    follower.run(follow=True)
    assert script.reads[0] is True  # the run's own start
    assert script.reads[1:3] == [False, True], script.reads  # read again at the window's end


def test_a_limited_agents_countdown_alone_prints_no_line_and_its_clock_time_does(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    project = projects[0]

    def limited(detail: str) -> list[Any]:
        return [_status(project, "coder-1", "limited", detail)]

    script = Script([project], {project.id: limited("limit resets in 2h 10m (14:30)")}, clock)
    follower = _follower(script, clock, every=False, store=Flag(clears=True))
    clock.at(
        3.0, lambda: script.agents.__setitem__(project.id, limited("limit resets in 2h 9m (14:30)"))
    )
    clock.at(5.0, lambda: script.agents.__setitem__(project.id, limited("limit resets in 59m")))
    clock.at(
        9.0, lambda: script.agents.__setitem__(project.id, limited("limit resets in 3h (15:40)"))
    )
    _stop_at(clock, follower, 14)

    follower.run()

    assert [line["agents"][0]["detail"] for line in _lines(follower)] == [
        "limit resets in 2h 10m (14:30)",
        "limit resets in 59m",
        "limit resets in 3h (15:40)",
    ]


@pytest.mark.parametrize("watch", ["parent", "reader"])
def test_a_gone_parent_or_a_closed_reader_ends_it_within_a_poll(
    watch: str, three: tuple[list[ProjectInfo], Clock]
) -> None:
    projects, clock = three
    script = Script(projects[:1], {}, clock)
    flag = Flag()
    follower = _follower(script, clock, every=False, **{watch: flag})
    clock.at(3.0, lambda: setattr(flag, "value", True))
    _stop_at(clock, follower, 60)

    follower.run()

    assert 3.0 <= clock.now <= 3.0 + fleet_follow.POLL, clock.now


def test_a_start_failure_is_fleet_ls_own_error_and_a_later_one_keeps_the_last_line(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    project = projects[0]
    script = Script([project], {}, clock, errors={project.id: fleet_service.FleetError("down")})
    with pytest.raises(fleet_service.FleetError):
        _follower(script, clock, every=False).run()
    script.errors.clear()
    follower = _follower(script, clock, every=False, store=Flag(clears=True))
    clock.at(3.0, lambda: script.errors.__setitem__(project.id, fleet_service.FleetError("x")))
    _stop_at(clock, follower, clock.now + 8)

    follower.run()

    assert len(_lines(follower)) == 1


def test_every_project_without_follow_prints_one_batch_and_no_synced_line(
    three: tuple[list[ProjectInfo], Clock],
) -> None:
    projects, clock = three
    script = Script(projects, {}, clock)
    follower = _follower(script, clock)

    follower.run(follow=False)

    assert len(_lines(follower)) == 3 and all("synced" not in line for line in _lines(follower))
    assert script.reads == [True]


# --- the command line --------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["fleet", "ls", "--follow"],
        ["fleet", "ls", "--every-project"],
        ["--json", "fleet", "ls", "--every-project", "-P", "x"],
    ],
    ids=["follow without --json", "every-project without --json", "every-project and a project"],
)
def test_its_usage_errors_exit_2(argv: list[str]) -> None:
    assert CliRunner().invoke(app, argv).exit_code == 2


def test_every_project_without_follow_prints_what_fleet_ls_prints_for_each_project(
    tmp_path: Path,
) -> None:
    from aisquare.core.orchestrator import team_project
    from aisquare.core.store import store_session

    roots = []
    for name in ("one", "two"):
        root = tmp_path / name
        (root / ".git").mkdir(parents=True)
        roots.append(root)
        with store_session() as store:
            store.onboard_project(team_project(root))

    result = CliRunner().invoke(app, ["--json", "fleet", "ls", "--all", "--every-project"])

    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert len(lines) == 2
    for line in lines:
        project = json.loads(line)["project"]["id"]
        alone = CliRunner().invoke(app, ["--json", "fleet", "ls", "--all", "-P", project])
        assert alone.stdout == line + "\n"


# --- F9 (#91), on any OS: an ended row is derived once, however many reads --------------------

READS = 8
"""Reads of one project's history, as a follower's ticks make them."""


def test_an_ended_row_is_derived_once_however_many_reads_follow(
    tmux: FakeTmux,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A long history costs a follower once (#91's F9, which the live cost check caught only by
    timing): each ended row is derived at the first read and taken from ``settled`` at every
    read after, whether the read takes the store's half again (``reuse``, nothing committed)
    or reads the store anew (a commit woke it). On the fleet's fake tmux, so on every OS."""
    from collections import Counter

    from aisquare.core.orchestrator import team_project
    from aisquare.core.store import store_session

    root = tmp_path / "history"
    root.mkdir()
    history = team_project(root)
    with store_session() as store:
        store.onboard_project(history)
    now = datetime.now(UTC)
    ended = [f"agt_old_{n}" for n in range(4)]
    with store_session() as store:
        for n, row in enumerate(ended):
            store.upsert_fleet_agent(
                FleetAgent(
                    id=row,
                    project_id=history.id,
                    label=f"old-{n}",
                    role="coder",
                    pane_id=f"%{900 + n}",
                    cwd=root,
                    created_at=now - timedelta(days=3),
                    ended_at=now - timedelta(days=2, hours=n),
                    exit_status=n % 2,
                )
            )
    derived: Counter[str] = Counter()
    real_status = fleet_service._status

    def counted(placement: Any, *args: Any) -> Any:
        derived[placement.row.id] += 1
        return real_status(placement, *args)

    monkeypatch.setattr(fleet_service, "_status", counted)
    settled: dict[str, Any] = {}
    read: fleet_service.FleetRead | None = None
    for n in range(READS):
        read = fleet_service.read_fleet(
            lambda store: [history],
            live_only=False,
            reuse=read if n % 2 else None,  # the store's half taken again, then read anew
            settled=settled,
        )
    assert read is not None
    assert {row: derived[row] for row in ended} == dict.fromkeys(ended, 1), derived
    listed = [status.agent.id for status in read.many.agents[history.id]]
    assert sorted(row for row in listed if row in ended) == ended, "each still listed"
