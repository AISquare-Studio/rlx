"""Several managers in one project (MM1), driven as the fleet runs them: an agent keeps its
manager however it is started again, and news reaches the manager it is for, whatever that
manager is doing when it is written. A wake that goes nowhere is the worst thing this can do."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import paths
from aisquare.core.store import store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ManagerBoard, ProjectInfo, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import managers, needs, remote_needs
from aisquare.services import team as team_service
from tests import test_fleet_autostop as autostop_suite
from tests import test_fleet_autostop_done as done_suite
from tests import test_fleet_service as fleet_suite
from tests.test_first_prompt_delivery import _box
from tests.test_fleet_service import FakeTmux

tmux = fleet_suite.tmux
claude_on_path = fleet_suite.claude_on_path
claude_box = fleet_suite.claude_box
repo = fleet_suite.repo
project = fleet_suite.project
_read_up = done_suite._read_up
_resumable = done_suite._resumable

pytestmark = pytest.mark.usefixtures("claude_box")


def _at_rest(row: FleetAgent, tmux: FakeTmux) -> FleetAgent:
    """``row`` as one is that came up and has read the board: at its empty prompt, quiet."""
    tmux.pids[row.pane_id] = autostop_suite.AGENT_PID + 100 + len(tmux.pids)
    tmux.set_command(row.pane_id, "claude")
    tmux.screens[row.pane_id] = _box()
    tmux.output_at[row.pane_id] = datetime.now(tz=UTC) - timedelta(minutes=5)
    _read_up(row)
    return row


def _started(
    project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch, role: str, **kw: object
) -> FleetAgent:
    """An agent of ``role``, its session start heard and its board read."""
    kw.setdefault("worktree", False)
    row = fleet_service.spawn(project, role, **kw).agent  # type: ignore[arg-type]
    _hears_its_start(row, project, monkeypatch)
    return _at_rest(row, tmux)


def _hears_its_start(
    row: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, source: str = "startup"
) -> str:
    """``row``'s session start, in its own window's environment: what it is briefed with."""
    assert row.session_id is not None
    monkeypatch.setenv("AISQUARE_ROLE", row.role)
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", row.id)
    try:
        return team_service.hook_session_start(row.session_id, project.root, source)
    finally:
        monkeypatch.delenv("AISQUARE_ROLE")
        monkeypatch.delenv("AISQUARE_FLEET_AGENT")


def _open_docs(project: ProjectInfo) -> None:
    """`docs` added beside `manager`: both boards, and all there is given to `manager`."""
    now = datetime.now(tz=UTC)
    first, added = (
        ManagerBoard(project_id=project.id, name=name, board_id=project.id, added_at=now)
        for name in ("manager", "docs")
    )
    with store_session() as store:
        store.open_manager_boards(first, added)


class Pair:
    """A project with two managers, each with a coder of its own."""

    def __init__(
        self, project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.project, self.tmux, self.monkeypatch = project, tmux, monkeypatch
        self.manager = _started(project, tmux, monkeypatch, "manager")
        self.coder = self.start("coder", spawned_by=self.manager.session_id)
        _open_docs(project)
        self.docs = self.start("manager", label="docs", manager="docs")
        self.writer = self.start("coder", spawned_by=self.docs.session_id)
        self.read_all()

    def start(self, role: str, **kw: object) -> FleetAgent:
        return _started(self.project, self.tmux, self.monkeypatch, role, **kw)

    def read_all(self) -> None:
        for row in self.now().values():
            if row.ended_at is None:
                _read_up(row)
        self.tmux.typed.clear()

    def now(self) -> dict[str, FleetAgent]:
        """Each label's newest row."""
        with store_session() as store:
            return {row.label: row for row in store.fleet_agents(self.project.id, live_only=False)}

    def nudged(self) -> list[str]:
        """The labels of those whose pane a wake was typed into."""
        labels = {row.pane_id: row.label for row in self.now().values()}
        return [
            labels[pane] for pane, how, text in self.tmux.typed if text == fleet_service.NUDGE_TEXT
        ]


@pytest.fixture
def pair(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Pair:
    # Two writes in one test are apart, as two in a day are.
    monkeypatch.setattr(fleet_service, "NUDGE_DEBOUNCE", timedelta(0))
    # No agent runs here to take the line, and nothing is asked of whether one did.
    monkeypatch.setattr(fleet_service, "_NUDGE_RE_PRESS", ())
    monkeypatch.setattr(fleet_service, "_NUDGE_LAST_WAIT", 0.0)
    return Pair(project, tmux, monkeypatch)


# --- whose an agent is, however it is started again ------------------------------------------


def test_an_agent_is_the_managers_that_started_it(pair: Pair) -> None:
    owners = {label: row.manager for label, row in pair.now().items()}
    assert owners == {"manager": "manager", "coder-1": "manager", "docs": "docs", "coder-2": "docs"}


def _restarted(pair: Pair, label: str, tmp_path: Path) -> None:
    fleet_service.restart(pair.project, label)


def _restarted_fresh(pair: Pair, label: str, tmp_path: Path) -> None:
    fleet_service.restart(pair.project, label, fresh=True)


def _resumed(pair: Pair, label: str, tmp_path: Path) -> None:
    _resumable(pair.now()[label], tmp_path)
    fleet_service.restart(pair.project, label)


def _after_a_crash(pair: Pair, label: str, tmp_path: Path) -> None:
    pair.tmux.die(pair.now()[label].pane_id, 1)
    fleet_service.restart(pair.project, label)


def _paused_and_resumed(pair: Pair, label: str, tmp_path: Path) -> None:
    fleet_service.pause_agent(pair.project, label)
    assert fleet_service.restart(pair.project, label).started.label == label


def _by_another_hand(pair: Pair, label: str, tmp_path: Path) -> None:
    """Restarted fresh by the other manager's session: who starts it again says nothing."""
    other = pair.manager if pair.now()[label].manager == "docs" else pair.docs
    fleet_service.restart(pair.project, label, fresh=True, spawned_by=other.session_id or "")


@pytest.mark.parametrize("label", ["coder-2", "docs", "coder-1", "manager"])
@pytest.mark.parametrize(
    "again",
    [_restarted, _restarted_fresh, _resumed, _after_a_crash, _paused_and_resumed, _by_another_hand],
)
def test_started_again_it_is_the_same_managers(
    again: Callable[[Pair, str, Path], None], label: str, pair: Pair, tmp_path: Path
) -> None:
    before = pair.now()[label]
    again(pair, label, tmp_path)
    after = pair.now()[label]
    assert after.id != before.id and after.ended_at is None
    assert (after.label, after.manager, after.role) == (label, before.manager, before.role)
    assert sum(row.ended_at is None for row in pair.now().values()) == 4, "no other was touched"


def test_a_fork_is_its_sources_managers(pair: Pair) -> None:
    fork = fleet_service.hand_off(pair.project, "coder-2", fresh=True).started.agent
    assert fork.label != "coder-2" and fork.manager == "docs"


def test_a_second_of_the_same_name_is_refused_and_another_name_is_not(pair: Pair) -> None:
    with pytest.raises(fleet_service.FleetError, match="already has a manager"):
        fleet_service.spawn(pair.project, "manager", label="docs", manager="docs")
    with pytest.raises(fleet_service.FleetError, match="already has a manager"):
        fleet_service.spawn(pair.project, "manager")


# --- whom news wakes, whatever its manager is doing ------------------------------------------

Kind = tuple[str, str | None, dict[str, object] | None]
#: Every kind of news that wakes a manager, as its own agent writes it (or rlx, of its agent).
FOR_ITS_MANAGER: list[Kind] = [
    ("result", None, None),
    ("question", None, None),
    ("task_done", None, None),
    ("task_review", None, None),
    ("task_reopened", None, None),
    ("task_blocked", None, None),
    ("limited", None, None),
    ("handover_failed", None, None),
    ("prompt_unsent", None, None),
    ("note", "manager", None),
    ("note", "docs", None),
    ("agent_exited", None, {"status": 1, "released": 0}),
    ("agent_exited", None, {"status": 0, "released": 1}),
    ("watch", "manager", None),
]
#: What wakes nobody, as today.
FOR_NOBODY: list[Kind] = [
    ("note", None, None),
    ("decision", None, None),
    ("task_added", None, None),
    ("task_claimed", None, None),
    ("task_released", None, None),
    ("switched", None, None),
    ("restarted", None, None),
    ("agent_exited", None, {"status": 0, "released": 0}),
]


def _write(pair: Pair, kind: Kind, author: FleetAgent | None = None) -> TeamEvent:
    """One line by ``author`` (`docs`'s coder), then the wake each such write asks for."""
    name, to, meta = kind
    author = author or pair.writer
    with store_session() as store:
        event = team_service._emit(
            store,
            pair.project.id,
            name,
            f"{name} of coder-2",
            session_id=None if name == "watch" else author.session_id,
            to_role=to,
            meta=meta,
            manager=pair.now()[author.label].manager if name == "watch" else None,
        )
    fleet_service.nudge_manager(pair.project.id, reason=name, board=pair.project.id)
    return event


def _waits_for(pair: Pair, label: str) -> str | None:
    """The kind of the news that wakes the manager ``label``, by the one rule every door asks."""
    row = pair.now()[label]
    with store_session() as store:
        session = store.get_session(row.session_id or "")
        assert session is not None
        found = team_service.pending_wake(store, session).now
    return found.kind if found is not None else None


@pytest.mark.parametrize("kind", FOR_ITS_MANAGER, ids=lambda kind: f"{kind[0]}-{kind[1]}")
def test_news_of_an_agent_wakes_its_own_manager_alone(kind: Kind, pair: Pair) -> None:
    assert _write(pair, kind).manager == "docs"
    assert pair.nudged() == ["docs"]
    pair.read_all()
    _write(pair, kind, author=pair.coder)
    if kind[1] == "docs":
        assert pair.nudged() == ["docs"], "it names another manager than its writer's"
    else:
        assert pair.nudged() == ["manager"]


@pytest.mark.parametrize("kind", FOR_NOBODY, ids=lambda kind: f"{kind[0]}-{kind[1]}")
def test_what_wakes_nobody_with_one_manager_wakes_nobody_with_two(kind: Kind, pair: Pair) -> None:
    _write(pair, kind)
    assert pair.nudged() == []
    assert _waits_for(pair, "docs") is _waits_for(pair, "manager") is None


def _limited(pair: Pair) -> Callable[[], None]:
    session = pair.docs.session_id or ""
    with store_session() as store:
        store.mark_limited(session, datetime.now(tz=UTC) + timedelta(hours=1))

    def lifted() -> None:
        with store_session() as store:
            store.touch_session(session, state="waiting")

    return lifted


def _paused(pair: Pair) -> Callable[[], None]:
    _resumable(pair.now()["docs"], Path(pair.project.root))
    fleet_service.pause_agent(pair.project, "docs")
    return lambda: _back(pair)


def _stopped(pair: Pair) -> Callable[[], None]:
    _resumable(pair.now()["docs"], Path(pair.project.root))
    fleet_service.stop(pair.project, "docs")
    return lambda: _back(pair)


def _gone(pair: Pair) -> Callable[[], None]:
    _resumable(pair.now()["docs"], Path(pair.project.root))
    pair.tmux.die(pair.now()["docs"].pane_id, 1)
    fleet_service.list_agents(pair.project)  # what finds its pane dead
    return lambda: _back(pair)


def _back(pair: Pair) -> None:
    """`docs` started again, its conversation resumed, at its prompt with the board unread."""
    cursor = _cursor(pair)
    row = fleet_service.restart(pair.project, "docs").started
    _at_rest(row, pair.tmux)
    with store_session() as store:
        store.touch_session(row.session_id or "", state="waiting", cursor=cursor)
    pair.tmux.typed.clear()


def _cursor(pair: Pair) -> int:
    with store_session() as store:
        session = store.get_session(pair.now()["docs"].session_id or "")
    assert session is not None
    return session.cursor


@pytest.mark.parametrize("away", [_limited, _paused, _stopped, _gone])
@pytest.mark.parametrize("kind", FOR_ITS_MANAGER, ids=lambda kind: f"{kind[0]}-{kind[1]}")
def test_news_for_a_manager_that_is_away_waits_for_it_and_wakes_no_other(
    kind: Kind, away: Callable[[Pair], Callable[[], None]], pair: Pair
) -> None:
    comes_back = away(pair)
    _read_up(pair.manager)  # its going is on its own board; and what the other read is read
    with store_session() as store:
        store.touch_session(pair.docs.session_id or "", cursor=store.latest_seq(pair.project.id))
    pair.tmux.typed.clear()
    assert _write(pair, kind).manager == "docs", "its board, there or not"
    assert pair.nudged() == [], "it is not typed to, and nor is the other"
    assert _waits_for(pair, "manager") is None
    comes_back()
    assert _waits_for(pair, "docs") == kind[0], "unread, for it"
    fleet_service.tend_managers()
    assert pair.nudged() == ["docs"], "and the net sends the wake no write is there to send"


def test_a_wake_that_was_never_sent_is_sent_once_by_the_net(pair: Pair) -> None:
    with store_session() as store:  # as an older release writes it: no wake for `docs`
        team_service._emit(
            store, pair.project.id, "result", "done", session_id=pair.writer.session_id
        )
    assert pair.nudged() == []
    fleet_service.tend_managers()
    assert pair.nudged() == ["docs"]
    fleet_service.tend_managers()
    assert pair.nudged() == ["docs"], "sent since the news was written: not typed at every tick"


def test_a_project_board_post_wakes_whom_it_names(pair: Pair) -> None:
    team_service.add_note("the API moved", session_ref=pair.docs.session_id, to_role="manager")
    assert pair.nudged() == ["manager"]
    pair.read_all()
    team_service.add_note("all: rc is frozen", session_ref=pair.docs.session_id, to_role="managers")
    assert pair.nudged() == ["manager"], "all of them, less its writer"
    pair.read_all()
    note = team_service.add_note("lunch", cwd=pair.project.root)
    assert note.manager == PROJECT_BOARD and pair.nudged() == [], "a person's, naming nobody"
    note = team_service.add_note("stop the release", cwd=pair.project.root, to_role="docs")
    assert note.manager == PROJECT_BOARD and pair.nudged() == ["docs"]


def test_a_closed_task_tells_the_other_manager_whose_task_needed_it(pair: Pair) -> None:
    ours, _ = team_service.add_task("the API", session_ref=pair.manager.session_id)
    theirs, _ = team_service.add_task(
        "document the API", session_ref=pair.docs.session_id, needs=[ours.id]
    )
    assert (ours.manager, theirs.manager) == ("manager", "docs")
    pair.read_all()
    team_service.finish_task(ours.id, session_ref=pair.coder.session_id)
    assert set(pair.nudged()) == {"docs", "manager"}
    with store_session() as store:
        [told] = store.recent_events(pair.project.id, limit=1)
    assert (told.kind, told.manager) == ("watch", "docs")
    assert f"#{ours.number} is done" in told.text and f"#{theirs.number}" in told.text


@pytest.mark.parametrize("ends", ["its coder", "a person", "another manager"])
def test_a_task_that_is_no_managers_tells_whoever_waits_for_it(ends: str, pair: Pair) -> None:
    """A coder a person started added it, and docs has nothing but the task that needs it."""
    fleet_service.stop(pair.project, "coder-2")
    helper = pair.start("coder", label="helper")
    ours, _ = team_service.add_task("the API", session_ref=helper.session_id)
    theirs, _ = team_service.add_task(
        "document the API", session_ref=pair.docs.session_id, needs=[ours.id]
    )
    assert (ours.manager, theirs.manager) == (None, "docs")
    pair.read_all()
    who = {"its coder": helper, "a person": None, "another manager": pair.manager}[ends]
    team_service.finish_task(
        ours.id, session_ref=who.session_id if who else None, cwd=pair.project.root
    )
    assert "docs" in pair.nudged()
    with store_session() as store:
        told = [e for e in store.recent_events(pair.project.id, limit=5) if e.kind == "watch"]
    assert [e.manager for e in told] == ["docs"], "manager, which has work, read that it is done"


def test_one_of_the_project_board_tells_a_waiting_manager_too(pair: Pair) -> None:
    fleet_service.stop(pair.project, "coder-2")
    ours, _ = team_service.add_task("the API", cwd=pair.project.root)
    team_service.add_task("document it", session_ref=pair.docs.session_id, needs=[ours.id])
    assert ours.manager == PROJECT_BOARD
    pair.read_all()
    team_service.finish_task(ours.id, cwd=pair.project.root)
    assert "docs" in pair.nudged()


@pytest.mark.parametrize("whose", ["the project board's", "manager's"])
def test_whoever_ends_it_is_not_told_that_it_did(whose: str, pair: Pair) -> None:
    ours, _ = team_service.add_task("the API", cwd=pair.project.root)
    team_service.add_task("document it", session_ref=pair.docs.session_id, needs=[ours.id])
    if whose == "manager's":  # docs works on it all the same, and may finish it
        team_service.claim_task(ours.id, session_ref=pair.docs.session_id)
        with store_session() as store:
            store.set_task_manager(ours.id, "manager")
    pair.read_all()
    team_service.finish_task(ours.id, session_ref=pair.docs.session_id)
    with store_session() as store:
        assert [e for e in store.recent_events(pair.project.id, limit=5) if e.kind == "watch"] == []


# --- what each is told when it starts ---------------------------------------------------------


def _briefed(pair: Pair, label: str) -> str:
    return _hears_its_start(pair.now()[label], pair.project, pair.monkeypatch)


def test_each_is_briefed_on_its_own_board_and_the_projects(pair: Pair) -> None:
    team_service.add_task("fix the parser", session_ref=pair.manager.session_id)
    team_service.add_task("write the guide", session_ref=pair.docs.session_id)
    team_service.add_note("rc is frozen", kind="decision", cwd=pair.project.root)
    for label, own, other in (
        ("manager", "fix the parser", "write the guide"),
        ("coder-1", "fix the parser", "write the guide"),
        ("docs", "write the guide", "fix the parser"),
        ("coder-2", "write the guide", "fix the parser"),
    ):
        told = _briefed(pair, label)
        assert own in told and other not in told, label
        shown = "decisions for the whole project" in told and "rc is frozen" in told
        assert shown == (label in ("manager", "docs")), "each manager starts with it"
    assert "the other: manager" in _briefed(pair, "docs"), "it knows it is not alone"


def test_each_manager_has_a_state_file_of_its_own(pair: Pair) -> None:
    first, docs = (paths.manager_state_file(pair.project.id, name) for name in ("manager", "docs"))
    assert first == paths.manager_state_file(pair.project.id), "the first's is where it always was"
    assert first.parent not in docs.parents, "in no folder another may write"
    for file, text in ((first, "parser half done"), (docs, "guide at chapter 3")):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    for label, own, other in (
        ("manager", "parser half done", "guide at chapter 3"),
        ("docs", "guide at chapter 3", "parser half done"),
    ):
        told = _briefed(pair, label)
        assert own in told and other not in told, label


# --- a manager that is down is shown, whoever else is up ----------------------------------------


def test_a_live_manager_hides_no_other_that_is_down(pair: Pair) -> None:
    pair.tmux.die(pair.docs.pane_id, 1)
    rows = fleet_service.list_agents(pair.project)
    down = [need for need in needs.agent_needs(rows) if need.kind == needs.MANAGER_DOWN]
    assert [need.subject for need in down] == ["docs"]
    cards = remote_needs.scan_needs_you(
        remote_needs.live_needs_sources(), now=datetime.now(tz=UTC), dismissed=()
    )
    assert [(card.kind, card.agent) for card in cards] == [("manager_down", "docs")]
    # And what its agents ask is the person's while it is down; the other's agents' is not.
    for asker in (pair.writer, pair.coder):
        team_service.add_note("which?", kind="question", session_ref=asker.session_id)
        team_service.add_note(
            "which one?", kind="question", session_ref=asker.session_id, to_role="manager"
        )
    cards = remote_needs.scan_needs_you(
        remote_needs.live_needs_sources(), now=datetime.now(tz=UTC), dismissed=()
    )
    asked = [card.agent for card in cards if card.kind == "board_question"]
    assert "coder-2" in asked


# --- back to one -----------------------------------------------------------------------------


def test_a_stopped_manager_with_nothing_left_closes_its_board_and_opens_it_again(
    pair: Pair,
) -> None:
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    fleet_service.stop(pair.project, "docs")
    fleet_service.stop(pair.project, "coder-2")
    assert managers.several(pair.project), "a task of its is open"
    team_service.finish_task(task.id)
    assert [board.name for board in managers.boards(pair.project)] == ["manager"]
    row = fleet_service.restart(pair.project, "docs").started
    assert (row.label, row.manager) == ("docs", "docs")
    assert managers.several(pair.project), "started again, it is one of several"


@pytest.mark.parametrize("why", ["crashed", "paused", "its coder runs"])
def test_a_board_that_is_not_done_with_stays_open(why: str, pair: Pair) -> None:
    if why == "its coder runs":
        fleet_service.stop(pair.project, "docs")
    else:
        fleet_service.stop(pair.project, "coder-2")
        if why == "paused":
            fleet_service.pause_agent(pair.project, "docs")
        else:
            pair.tmux.die(pair.docs.pane_id, 1)
            fleet_service.list_agents(pair.project)
    fleet_service.tend_managers()
    assert managers.several(pair.project)
