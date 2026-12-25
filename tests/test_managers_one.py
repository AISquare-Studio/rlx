"""A day of a project with ONE manager, as rlx 0.10.6 runs it (MM1): what is written on the
board, whom it wakes, what each agent is told and what the commands print are the same, though a
project may have several managers now.

``tests/fixtures/one_manager_day.json`` is that day as 0.10.6's own code ran it (commit
``e7e519f05``): this file, run there with ``RECORD_ONE_MANAGER_DAY=1``. A change to a line rlx
writes on purpose is recorded again by hand: the diff of the fixture is then the change."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_fleet_autostop as autostop_suite
from tests import test_fleet_service as fleet_suite
from tests.test_first_prompt_delivery import _box
from tests.test_fleet_service import FakeTmux

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
claude_box = fleet_suite.claude_box
repo = fleet_suite.repo
project = fleet_suite.project

pytestmark = pytest.mark.usefixtures("claude_box")

LIGHT = str.maketrans("┏━┳┓┃┡╇┩", "┌─┬┐│├┼┤")

DAY = Path(__file__).parent / "fixtures" / "one_manager_day.json"


class Day:
    """The day as it goes: :meth:`say` keeps what one step showed, its ids and times masked."""

    def __init__(
        self, project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.project, self.tmux, self.monkeypatch = project, tmux, monkeypatch
        self.shown: list[list[object]] = []
        self.names: dict[str, str] = {}
        self.seq = 0

    def name(self, found: str, name: str) -> None:
        self.names[found] = name

    def mask(self, text: str) -> str:
        text = text.replace(str(self.project.root), "<root>")
        for found in sorted(self.names, key=len, reverse=True):
            text = text.replace(found, f"<{self.names[found]}>")
        # Windows writes the same path with its own separator.
        text = re.sub(
            r"\S*[\\/]aisquare-home([\\/][\w.<>\\/-]*)",
            lambda found: "<home>" + found[1].replace("\\", "/"),
            text,
        )
        text = re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+(\+00:00|Z)?", "<time>", text)
        text = re.sub(r"\b(agt|evt|prj|tsk)_[0-9a-z]{10,}", r"<\1>", text)
        text = re.sub(r"\b[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", "<session>", text)
        text = re.sub(r"\b\d+[smh](\d+m)? ago", "<ago>", text)
        text = re.sub(r"\b\d\d:\d\d\b", "<clock>", text)
        return text.translate(LIGHT)  # an old Windows console draws a table's head light

    def say(self, step: str, what: object) -> None:
        text = what if isinstance(what, str) else json.dumps(what, default=str, sort_keys=True)
        self.shown.append([self.mask(step), *self.mask(text).splitlines()])

    def started(self, row: FleetAgent, source: str = "startup") -> FleetAgent:
        """``row``'s window came up: its session start as its own process runs it."""
        assert row.session_id is not None
        self.name(row.session_id, f"{row.label}'s session")
        self.name(row.session_id[:8], f"{row.label}'s id")
        self.name(row.id, f"{row.label}'s row")
        with store_session() as store:
            found = store.get_project(self.project.id)
        assert found is not None and found.codename is not None
        self.name(found.codename, "codename")
        with self.inside(row):
            told = team_service.hook_session_start(row.session_id, self.project.root, source)
        self.say(f"{row.label} is told", told)
        self.tmux.pids[row.pane_id] = autostop_suite.AGENT_PID + 100 + len(self.tmux.pids)
        self.tmux.set_command(row.pane_id, "claude")
        self.tmux.screens[row.pane_id] = _box()
        self.tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - timedelta(minutes=5)
        self.reads(row)
        return row

    def reads(self, row: FleetAgent) -> None:
        with store_session() as store:
            store.touch_session(
                row.session_id or "", state="waiting", cursor=store.latest_seq(self.project.id)
            )

    def inside(self, row: FleetAgent) -> _inside:
        return _inside(row, self.monkeypatch)

    def after(self, step: str) -> None:
        """What ``step`` put on the board and typed into which pane."""
        with store_session() as store:
            events = store.events_since(self.project.id, self.seq, limit=500)
            rows = store.fleet_agents(self.project.id, live_only=False)
        self.seq = events[-1].seq if events else self.seq
        for event in events:
            line = event.as_envelope().model_dump(mode="json")
            self.say(f"{step}: on the board", {k: v for k, v in line.items() if k != "seq"})
        panes = {row.pane_id: row.label for row in rows}
        for pane, how, text in self.tmux.typed:
            self.say(f"{step}: typed", f"{panes.get(pane)} {how} {text}")
        self.tmux.typed.clear()

    def runs(self, *args: str) -> None:
        self.monkeypatch.chdir(self.project.root)
        result = CliRunner().invoke(app, list(args), env={"COLUMNS": "160"})
        printed = result.output
        if args[0] == "--json":  # its fields: the values are the machine's, and the text's above
            printed = "\n".join(sorted(_fields(json.loads(printed))))
        self.say("rlx " + " ".join(args), f"{result.exit_code}\n{printed}")


def _fields(value: object, path: str = "") -> set[str]:
    """Every field of a JSON answer, by its path in it."""
    if isinstance(value, dict):
        held = {f"{path}.{key}" for key in value}
        return held.union(*(_fields(item, f"{path}.{key}") for key, item in value.items()))
    if isinstance(value, list):
        return set().union(*(_fields(item, f"{path}[]") for item in value))
    return set()


class _inside:
    """The environment of ``row``'s own window."""

    def __init__(self, row: FleetAgent, monkeypatch: pytest.MonkeyPatch) -> None:
        self.row, self.monkeypatch = row, monkeypatch

    def __enter__(self) -> None:
        self.monkeypatch.setenv("AISQUARE_ROLE", self.row.role)
        self.monkeypatch.setenv("AISQUARE_FLEET_AGENT", self.row.id)

    def __exit__(self, *_: object) -> None:
        self.monkeypatch.delenv("AISQUARE_ROLE")
        self.monkeypatch.delenv("AISQUARE_FLEET_AGENT")


@pytest.fixture
def day(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Day]:
    monkeypatch.setattr(fleet_service, "NUDGE_DEBOUNCE", timedelta(0))
    monkeypatch.setattr(fleet_service, "_NUDGE_RE_PRESS", ())
    monkeypatch.setattr(fleet_service, "_NUDGE_LAST_WAIT", 0.0)
    yield Day(project, tmux, monkeypatch)


def _goes_by(day: Day) -> None:
    project = day.project
    manager = day.started(fleet_service.spawn(project, "manager", worktree=False).agent)
    boss = manager.session_id
    api, _ = team_service.add_task("the API", session_ref=boss, role="coder", detail="objective: x")
    guide, _ = team_service.add_task("the guide", session_ref=boss, needs=[api.id], role="coder")
    mine, _ = team_service.add_task("a person's own", cwd=project.root)
    for n, task in enumerate((api, guide, mine), 1):
        day.name(task.id, f"task {n}")
    day.after("tasks are added")
    first = day.started(
        fleet_service.spawn(
            project,
            "coder",
            label="coder-1",
            worktree=False,
            task_id=api.id,
            spawned_by=boss or "",
        ).agent
    )
    second = day.started(
        fleet_service.spawn(
            project, "coder", label="coder-2", worktree=False, spawned_by=boss or ""
        ).agent
    )
    day.after("two coders start")
    coder, other = first.session_id, second.session_id

    def step(name: str) -> None:
        day.after(name)
        for row in (manager, first, second):
            day.reads(row)

    team_service.claim_task(api.id, session_ref=coder)
    step("a claim")
    for kind in ("note", "decision", "question", "result"):
        team_service.add_note(f"a {kind}", kind=kind, session_ref=coder)
        step(f"a {kind}")
        team_service.add_note(f"a {kind}", kind=kind, session_ref=coder, to_role="manager")
        step(f"a {kind} to the manager")
    team_service.add_note("over to you", session_ref=boss, to_role="coder-2")
    step("the manager writes to an agent")
    team_service.add_note("lunch", cwd=project.root)
    step("a person's note")
    team_service.add_note("stop", cwd=project.root, to_role="manager")
    step("a person's note to the manager")
    team_service.review_task(api.id, note="look", session_ref=coder)
    step("a review")
    team_service.reopen_task(api.id, reason="again", session_ref=boss)
    step("a reopen")
    team_service.claim_task(api.id, session_ref=coder)
    team_service.block_task(api.id, reason="no key", session_ref=coder)
    step("a block")
    team_service.claim_task(mine.id, session_ref=other)
    team_service.release_task(mine.id, session_ref=other)
    step("a release")
    team_service.finish_task(api.id, session_ref=coder)
    step("a finish")
    taken = team_service.next_task(role="coder", session_ref=other)
    day.say("the next task", taken.title if taken else "none")
    team_service.claim_task(guide.id, session_ref=other)
    step("the next claim")
    team_service.watch_event(project.id, "checks failed on #7", urgent=False, project_id=project.id)
    team_service._nudge_manager(project.id, reason="watch", board=project.id)
    step("a line of watch's")
    day.tmux.die(second.pane_id, 1)
    fleet_service.list_agents(project)
    step("a crash with a claim open")
    second = day.started(fleet_service.restart(project, "coder-2", fresh=True).started)
    step("its restart")
    team_service.drop_task(mine.id, session_ref=boss)
    step("a drop")
    fleet_service.pause_agent(project, "coder-1")
    step("a pause")
    first = day.started(fleet_service.restart(project, "coder-1").started)
    step("its resume")
    fleet_service.stop(project, "coder-1")
    step("a stop")
    manager = day.started(fleet_service.restart(project, "manager", fresh=True).started)
    step("the manager's restart")
    fleet_service.retry_deferred_nudges()
    step("a tick of the app's")
    for command in (
        ["board"],
        ["--json", "board"],
        ["task", "list"],
        ["--json", "task", "list"],
        ["--json", "task", "show", api.id],
        ["team", "log", "-n", "100"],
        ["--json", "team", "log", "-n", "100"],
        ["fleet", "ls"],
        ["--json", "fleet", "ls"],
    ):
        day.runs(*command)
    fleet_service.stop(project, "manager")
    step("the manager stopped")


@pytest.mark.parametrize(
    "path", ["/tmp/t0/aisquare-home/projects/state.md", r"C:\t0\aisquare-home\projects\state.md"]
)
def test_a_path_in_the_day_reads_the_same_on_windows(path: str, day: Day) -> None:
    assert day.mask(f"state in {path}; rewrite") == "state in <home>/projects/state.md; rewrite"


def test_a_day_with_one_manager_is_as_it_was(day: Day) -> None:
    _goes_by(day)
    if os.environ.get("RECORD_ONE_MANAGER_DAY"):
        text = json.dumps(day.shown, indent=1, ensure_ascii=False)
        DAY.write_text(text + "\n", encoding="utf-8")
    then = json.loads(DAY.read_text(encoding="utf-8").translate(LIGHT))
    for was, now in zip(then, day.shown, strict=False):
        assert now == was
    assert len(then) == len(day.shown)
    with store_session() as store:
        assert store.manager_boards(day.project.id) == []
