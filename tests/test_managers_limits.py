"""What one of several managers may not do to the others (MM1; MM0, 8 and D): every command that
acts on all agents, a stopped manager and its name, and the settings they share; and that a note
between them reaches someone, or says that it did not."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.store import SqliteStore, store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ProjectInfo
from aisquare.services import autostop, managers, power_saver
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import actions
from tests.test_fleet_service import FakeTmux
from tests.test_managers_add import _run, _starts_at_once, _turn_of, one
from tests.test_managers_fleet import (
    Pair,
    _resumable,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_heard import _close_docs, _third

__all__ = [
    "_starts_at_once",
    "claude_box",
    "claude_on_path",
    "one",
    "pair",
    "project",
    "repo",
    "tmux",
]

pytestmark = pytest.mark.usefixtures("claude_box")


def _as(pair: Pair, who: str, *command: str) -> tuple[int, str]:
    """``command`` in ``who``'s own window; ``a person``, at a shell of theirs."""
    with pair.monkeypatch.context() as inside:
        inside.delenv("AISQUARE_FLEET_AGENT", raising=False)  # one may write as another's runs
        if who != "a person":
            inside.setenv("AISQUARE_FLEET_AGENT", pair.now()[who].id)
        return _run(pair.project, inside, *command)


# --- what acts on every agent ------------------------------------------------------------------


def _park(pair: Pair, label: str) -> FleetAgent:
    """``label`` parked by auto-stop, with a claim on a task in review, as it parks one."""
    row = pair.now()[label]
    _resumable(row, Path(pair.project.root))
    task, _ = team_service.add_task(f"{label}'s", session_ref=row.session_id)
    team_service.claim_task(task.id, session_ref=row.session_id)
    team_service.review_task(task.id, session_ref=row.session_id)
    fleet_service.pause_agent(
        pair.project, label, agent_id=row.id, actor="auto-stop", finished="its task is in review"
    )
    with store_session() as store:
        assert row.id in fleet_service.auto_parked_ids(store)
    return row


def _parked(row: FleetAgent) -> bool:
    with store_session() as store:
        return row.id in fleet_service.auto_parked_ids(store)


@pytest.mark.parametrize(
    ("who", "words", "ended"),
    [
        ("manager", (), {"coder-1"}),
        ("docs", (), {"coder-2"}),
        ("a person", (), {"coder-1", "coder-2"}),
        ("a person", ("--all-managers",), {"coder-1", "coder-2"}),
    ],
)
def test_a_reap_ends_the_parks_of_ones_own_agents(
    who: str, words: tuple[str, ...], ended: set[str], pair: Pair
) -> None:
    rows = {label: _park(pair, label) for label in ("coder-1", "coder-2")}
    code, said = _as(pair, who, "fleet", "reap", *words)
    assert code == 0, said
    assert {label for label, row in rows.items() if not _parked(row)} == ended
    assert ("only the agents of" in said) is (len(ended) == 1), "it says whose"
    assert "--all-managers" not in said, "a person's word is not named to a manager"


@pytest.mark.parametrize("more", [(), ("--finished",), ("--finished", "--dry-run")], ids=" ".join)
@pytest.mark.parametrize("who", ["manager", "docs", "coder-2"])
def test_every_managers_agents_are_a_persons_to_reap(
    who: str, more: tuple[str, ...], pair: Pair
) -> None:
    """None can stop another's (MM0, D), a manager whose person has just written to it neither."""
    rows = [_park(pair, label) for label in ("coder-1", "coder-2")]
    _turn_of(pair.now()["manager"], "human:typed")
    code, said = _as(pair, who, "fleet", "reap", "--all-managers", *more)
    assert code != 0 and "a person's to do" in said, said
    assert all(_parked(row) for row in rows)


def test_a_reap_marks_ones_own_dead(pair: Pair) -> None:
    for label in ("coder-1", "coder-2"):
        pair.tmux.die(pair.now()[label].pane_id, 0)
    code, said = _as(pair, "docs", "fleet", "reap")
    assert code == 0 and "coder-2" in said and "coder-1" not in said, said


@pytest.mark.parametrize(
    ("who", "words", "seen"),
    [
        ("docs", (), {"coder-2"}),
        ("coder-1", (), {"coder-1"}),
        ("a person", (), {"coder-1", "coder-2"}),
        ("a person", ("--all-managers",), {"coder-1", "coder-2"}),
    ],
)
def test_reap_finished_looks_at_ones_own_agents(
    who: str, words: tuple[str, ...], seen: set[str], pair: Pair
) -> None:
    code, said = _as(pair, who, "fleet", "reap", "--finished", "--dry-run", *words)
    assert code == 0
    assert {label for label in ("coder-1", "coder-2") if f" {label}:" in said} == seen, said


def test_prune_leaves_the_other_managers_sessions(pair: Pair) -> None:
    long_ago = datetime.now(tz=UTC) - timedelta(hours=9)
    with store_session() as store:
        for row in (pair.coder, pair.writer):
            store._conn.execute(  # type: ignore[attr-defined]
                "UPDATE team_session SET last_seen_at = ? WHERE id = ?",
                (long_ago.isoformat(), row.session_id),
            )
        store._conn.commit()  # type: ignore[attr-defined]

    def there() -> set[str]:
        with store_session() as store:
            rows = store.team_sessions(pair.project.id)
        labels = {pair.coder.session_id: "coder-1", pair.writer.session_id: "coder-2"}
        return {labels[row.id] for row in rows if row.id in labels and row.ended_at is None}

    code, said = _as(pair, "docs", "team", "prune")
    assert code == 0 and there() == {"coder-1"}, said
    code, said = _as(pair, "a person", "team", "prune")
    assert code == 0 and there() == set(), said


@pytest.mark.parametrize(
    "command",
    [
        ("team", "signal", "fleet-paused", "on"),
        ("project", "fresh", "--yes"),
        ("fleet", "rename", "other-name"),
        ("project", "rename", "other-name"),
        ("persona", "attach", "skeptic", "--to", "coder-1"),
        ("fleet", "manager-policy", "manager_wake", "schedule"),
        ("fleet", "manager-policy", "manager_wake", "--clear"),
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("who", ["docs", "coder-2"])
def test_what_is_every_managers_is_a_persons_to_change(
    who: str, command: tuple[str, ...], pair: Pair
) -> None:
    with store_session() as store:
        before = store.get_project(pair.project.id)
    code, said = _as(pair, who, *command)
    assert code != 0 and "manager" in said, said
    assert all(row.ended_at is None for row in pair.now().values())
    with store_session() as store:
        assert store.get_project(pair.project.id) == before
        assert store.project_setting(pair.project.id, "manager_wake") is None
    assert not fleet_service.is_paused(pair.project)


def test_the_policy_is_read_by_anyone_and_set_by_a_person(pair: Pair) -> None:
    assert _as(pair, "docs", "fleet", "manager-policy")[0] == 0
    _turn_of(pair.docs, "human:typed")
    assert _as(pair, "docs", "fleet", "manager-policy", "manager_wake", "schedule")[0] != 0
    assert _as(pair, "a person", "fleet", "manager-policy", "manager_wake", "schedule")[0] == 0


def test_one_managers_agents_do_all_of_it_as_ever(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, tmux: FakeTmux
) -> None:
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", one.id)
    for command in (
        ("fleet", "manager-policy", "manager_wake", "schedule"),
        ("team", "signal", "fleet-paused", "on"),
        ("fleet", "rename", "other-name"),
        ("fleet", "reap"),
        ("team", "prune"),
    ):
        code, said = _run(project, monkeypatch, *command)
        assert code == 0 and "--all-managers" not in said, said


@pytest.mark.parametrize(
    "command",
    [
        ("task", "next", "--role", "coder", "--claim"),
        ("task", "claim", "1"),
        ("note", "hello", "--to", "coder-1"),
        ("fleet", "manager-policy", "manager_wake", "schedule"),
        ("fleet", "rename", "other-name"),
        ("fleet", "reap"),
        ("fleet", "pause"),
        ("team", "prune"),
        ("team", "signal", "fleet-paused", "on"),
        ("fleet", "spawn", "coder", "--no-worktree"),
        ("board",),
        ("team", "log"),
        ("task", "list"),
    ],
    ids=" ".join,
)
def test_with_one_manager_nobody_asks_who_runs_a_command(
    command: tuple[str, ...],
    one: FleetAgent,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing is read that 0.10.6 did not read, and nothing new can stop the command."""
    team_service.add_task("the parser", session_ref=one.session_id)
    monkeypatch.setattr(managers, "acting", lambda *_: pytest.fail("asked who runs it"))
    code, said = _run(project, monkeypatch, *command)
    assert code == 0, said


@pytest.mark.parametrize("how", ["claim", "next"])
def test_a_claim_stands_when_the_claimants_record_cannot_be_read(how: str, pair: Pair) -> None:
    def unread(*_: object) -> None:
        raise sqlite3.OperationalError("no such column: worktree")

    task, _ = team_service.add_task("chapter 3", cwd=pair.project.root)
    me = pair.writer.session_id
    with pair.monkeypatch.context() as inside:
        inside.setattr(SqliteStore, "last_fleet_agent_for_session", unread)
        if how == "claim":
            taken = team_service.claim_task(task.id, session_ref=me)
        else:
            found = team_service.next_task(claim=True, session_ref=me, task_ref=task.id)
            assert found is not None
            taken = found
    assert (taken.claimed_by, taken.manager) == (me, PROJECT_BOARD)


# --- a stopped manager -------------------------------------------------------------------------


@pytest.mark.parametrize("board", ["open", "closed"])
@pytest.mark.parametrize("command", [("restart", "docs"), ("spawn", "manager", "--label", "docs")])
@pytest.mark.parametrize(
    ("who", "origin", "may"),
    [
        ("manager", "agent:wake", False),
        ("manager", None, False),
        ("manager", "human:typed", True),
        ("coder-1", "human:typed", False),
        ("a person", None, True),
    ],
)
def test_a_stopped_manager_comes_back_on_a_persons_word(
    who: str, origin: str | None, may: bool, command: tuple[str, ...], board: str, pair: Pair
) -> None:
    """As one is added (MM0, 8): by a person, or a manager whose person asked for it."""
    _resumable(pair.now()["docs"], Path(pair.project.root))
    if board == "open":
        team_service.add_task("the guide", session_ref=pair.docs.session_id)
        fleet_service.stop(pair.project, "docs")
        assert managers.several(pair.project)
    else:
        _close_docs(pair)
        assert not managers.several(pair.project)
    if who != "a person":
        _turn_of(pair.now()[who], origin)
    code, said = _as(pair, who, "fleet", *command)
    assert (code == 0) is may, said
    assert may or "a person's decision" in said, said
    assert (pair.now()["docs"].ended_at is None) is may


def _captain_starts(pair: Pair, utterance: str) -> dict[str, object]:
    said = actions.spawn(
        pair.project.id, "manager", label="docs", confirm=True, utterance=utterance
    )
    found = json.loads(said)
    assert isinstance(found, dict)
    return found


@pytest.mark.parametrize("board", ["open", "closed"])
def test_the_captain_brings_one_back_on_the_owners_word(board: str, pair: Pair) -> None:
    """It speaks for the owner, and starts nothing the owner's own words did not ask for."""
    if board == "open":
        team_service.add_task("the guide", session_ref=pair.docs.session_id)
        fleet_service.stop(pair.project, "docs")
    else:
        _close_docs(pair)
    with pytest.raises(Exception, match=r"^Spawn a manager in"):
        _captain_starts(pair, "yes, go on")
    assert pair.now()["docs"].ended_at is not None
    _captain_starts(pair, "start docs again")
    assert pair.now()["docs"].ended_at is None


@pytest.mark.parametrize("command", [("stop", "--all"), ("restart", "--all"), ("pause",)])
@pytest.mark.parametrize(
    ("origin", "may"), [("human:typed", True), ("agent:wake", False), (None, False)]
)
def test_what_acts_on_every_agent_is_run_on_a_persons_word(
    origin: str | None, may: bool, command: tuple[str, ...], pair: Pair
) -> None:
    """As every other command that is a person's (MM0, 8)."""
    done: list[str] = []

    def acts(action: fleet_service.BulkAction, **_: object) -> fleet_service.BulkReport:
        done.append(action)
        return fleet_service.BulkReport(action, False, ())

    pair.monkeypatch.setattr(fleet_service, "bulk", acts)
    _turn_of(pair.docs, origin)
    code, said = _as(pair, "docs", "fleet", *command)
    assert (code == 0) is may, said
    assert done == ([command[0]] if may else [])
    assert may or "a person's to do" in said, said


@pytest.mark.parametrize("command", [("stop", "--all"), ("restart", "--all"), ("pause",)])
@pytest.mark.parametrize(("origin", "may"), [("human:typed", True), ("agent:wake", False)])
def test_a_hubs_manager_runs_it_on_a_persons_word_too(
    origin: str, may: bool, command: tuple[str, ...], pair: Pair
) -> None:
    """The manager of a hub, whose own project has no other, lost these commands as soon as one
    of its projects had two managers."""
    row = pair.start("coder")
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE fleet_agent SET project_id = 'prj_hub', role = 'manager', manager = NULL,"
            " label = 'manager' WHERE id = ?",
            (row.id,),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    done: list[str] = []

    def acts(action: fleet_service.BulkAction, **_: object) -> fleet_service.BulkReport:
        done.append(action)
        return fleet_service.BulkReport(action, False, ())

    pair.monkeypatch.setattr(fleet_service, "bulk", acts)
    _turn_of(row, origin)
    with pair.monkeypatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", row.id)
        code, said = _run(pair.project, inside, "fleet", *command)
    assert (code == 0) is may, said
    assert done == ([command[0]] if may else [])
    assert may or "none of its managers' agents" in said, said


def test_calling_oneself_the_captain_brings_none_back(pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    with pytest.raises(fleet_service.FleetError, match="a person's decision"):
        fleet_service.spawn(pair.project, "manager", label="docs", spawned_by="captain")
    assert pair.now()["docs"].ended_at is not None


def test_a_managers_own_agent_does_not_bring_it_back_either(pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    code, said = _as(pair, "coder-2", "fleet", "restart", "docs")
    assert code != 0 and "a person's decision" in said, said


def test_a_manager_starts_itself_again(pair: Pair) -> None:
    _resumable(pair.now()["docs"], Path(pair.project.root))
    code, said = _as(pair, "docs", "fleet", "restart", "docs")
    assert code == 0, said


def test_the_one_manager_of_a_project_is_started_again_by_any_agent(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, tmux: FakeTmux
) -> None:
    from tests.test_managers_fleet import _started

    coder = _started(project, tmux, monkeypatch, "coder")
    _resumable(one, Path(project.root))
    fleet_service.stop(project, "manager")
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", coder.id)
    code, said = _run(project, monkeypatch, "fleet", "restart", "manager")
    assert code == 0, said


def test_a_stopped_managers_name_stays_taken_while_its_board_is_open(pair: Pair) -> None:
    team_service.add_task("the guide", session_ref=pair.docs.session_id)
    fleet_service.stop(pair.project, "docs")
    row = fleet_service.spawn(pair.project, "coder", label="docs", worktree=False).agent
    assert row.label == "docs-2"
    renamed = fleet_service.relabel(pair.project, "coder-1", "docs")
    assert renamed.agent.label == "docs-3" and any("docs" in note for note in renamed.notes)
    assert pair.now()["docs"].role == "manager"


@pytest.mark.parametrize(
    "name",
    [
        "all-managers",
        "human",
        "everyone",
        "user",
        "owner",
        "managers",
        "you",
        "me",
        "self",
        "nobody",
        "everybody",
        "anyone",
        "someone",
        "hub",
        "board",
        "project-board",
    ],
)
def test_a_word_that_means_someone_else_names_no_manager(name: str) -> None:
    assert managers.name_refusal(name) is not None


def _close_manager(pair: Pair) -> None:
    for label in ("manager", "coder-1"):
        fleet_service.stop(pair.project, label)
    fleet_service.tend_managers()
    assert [board.name for board in managers.boards(pair.project)] == ["docs"]


@pytest.mark.parametrize(
    "command",
    [
        ("spawn", "manager", "--label", "manager"),
        ("spawn", "manager", "--label", "manager", "--work", "all but the docs"),
        ("restart", "manager"),
    ],
    ids=" ".join,
)
def test_the_first_manager_comes_back_under_its_name(command: tuple[str, ...], pair: Pair) -> None:
    _resumable(pair.now()["manager"], Path(pair.project.root))
    _close_manager(pair)
    code, said = _as(pair, "a person", "fleet", *command)
    assert code == 0, said
    back = pair.now()["manager"]
    assert (back.ended_at, back.role, back.manager) == (None, "manager", "manager")
    assert sorted(board.name for board in managers.boards(pair.project)) == ["docs", "manager"]


def test_a_refused_second_manager_names_the_one_that_can_come_back(pair: Pair) -> None:
    _close_manager(pair)
    code, said = _as(pair, "a person", "fleet", "spawn", "manager")
    assert code != 0 and "already has a manager called docs" in said, said
    assert " manager` starts 'manager' again" in said, said


def test_with_several_others_the_closed_one_is_among_those_to_start(pair: Pair) -> None:
    _third(pair)
    for label in ("manager", "coder-1"):
        fleet_service.stop(pair.project, label)
    fleet_service.tend_managers()
    code, said = _as(pair, "a person", "fleet", "spawn", "manager")
    assert code != 0 and "`--label` manager, docs, api" in said, said


def test_no_other_manager_is_ever_called_manager(pair: Pair) -> None:
    """Of a project whose first was given another name: `manager` is every one's word."""
    assert managers.name_refusal("manager") is not None


def test_of_two_adds_of_one_name_the_board_says_the_work_of_the_one_that_runs(pair: Pair) -> None:
    """Both were let; the second opens its board once the first runs."""
    opens = fleet_service._open_its_board
    runs: list[object] = []

    def after_another(project: ProjectInfo, added: fleet_service._Added) -> None:
        if not runs:
            runs.append(None)
            runs[0] = fleet_service.add_manager(pair.project, "api", "the API", brief="v2 only")
        opens(project, added)

    pair.monkeypatch.setattr(fleet_service, "_open_its_board", after_another)
    before = len(pair.tmux.killed)
    with pytest.raises(fleet_service.FleetError, match="api"):
        fleet_service.add_manager(pair.project, "api", "the tests")
    [board] = [one for one in managers.boards(pair.project) if one.name == "api"]
    assert board.work == "the API" and "v2 only" in (board.brief or "")
    assert len(pair.tmux.killed) == before + 1, "the refused one leaves no window behind"
    assert pair.now()["api"].pane_id not in pair.tmux.killed


def test_the_second_add_of_one_name_changes_nothing_before_the_first_is_recorded(
    pair: Pair,
) -> None:
    def adding(work: str) -> fleet_service._Added:
        part = managers.part_of(work)
        _, added = fleet_service._which_manager(pair.project, "api", part, "user", None)
        assert added is not None
        return added

    first, second = adding("the API"), adding("the tests")
    fleet_service._open_its_board(pair.project, first)
    with pytest.raises(fleet_service.FleetError, match="api"):
        fleet_service._open_its_board(pair.project, second)
    assert [one.work for one in managers.boards(pair.project) if one.name == "api"] == ["the API"]


@pytest.mark.parametrize("name", ["manager", "docs"])
def test_a_refusal_says_whose_it_is_plainly(name: str, pair: Pair) -> None:
    who, touches = ("docs", "coder-1") if name == "manager" else ("manager", "coder-2")
    code, said = _as(pair, who, "fleet", "stop", touches)
    assert code != 0 and f"{touches} belongs to '{name}', and you are '{who}'" in said, said


# --- a note between them ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "touches", "asks"),
    [
        ("coder-2", "coder-1", "docs"),
        ("coder-1", "coder-2", "manager"),
        ("docs", "coder-1", "manager"),
    ],
)
def test_a_refusal_says_whom_to_write_to_and_that_reaches_it(
    who: str, touches: str, asks: str, pair: Pair
) -> None:
    code, said = _as(pair, who, "fleet", "stop", touches)
    assert code != 0 and f"--to {asks}`" in said, said
    pair.read_all()
    code, said = _as(pair, who, "note", "please stop it", "--to", asks)
    assert code == 0, said
    assert pair.nudged() == [asks]


def test_a_note_to_a_session_id_reaches_whose_it_is(pair: Pair) -> None:
    for kind in ("note", "question"):
        for ref in ((pair.docs.session_id or ""), (pair.docs.session_id or "")[:8]):
            pair.read_all()
            event = team_service.add_note(
                "the API moved", kind=kind, session_ref=pair.manager.session_id, to_role=ref
            )
            assert (event.manager, event.to_role) == (PROJECT_BOARD, "docs")
            assert pair.nudged() == ["docs"]
    with pytest.raises(managers.NotYours):
        team_service.add_note(
            "do this", session_ref=pair.manager.session_id, to_role=pair.writer.session_id
        )
    ours = team_service.add_note(
        "do this", session_ref=pair.docs.session_id, to_role=pair.writer.session_id
    )
    assert ours.manager == "docs" and ours.to_role == pair.writer.session_id


@pytest.mark.parametrize("to", ["nobody-1", "runner"])
def test_a_note_that_reaches_nobody_says_so_and_names_who_is_there(to: str, pair: Pair) -> None:
    _third(pair)
    _close_docs(pair)
    code, said = _as(pair, "manager", "note", "hello", "--to", to)
    assert code == 0 and f"nobody here is called {to}" in said, said
    assert "api" in said and "coder-1" in said


def test_a_note_to_a_manager_that_is_down_says_when_it_is_read(pair: Pair) -> None:
    fleet_service.stop(pair.project, "docs")
    code, said = _as(pair, "manager", "note", "hello", "--to", "docs")
    assert code == 0 and "docs is not running" in said, said


@pytest.mark.parametrize("to", ["docs", "managers", "coder-1", "coder", "user", "captain"])
def test_a_note_that_reaches_someone_says_nothing_more(to: str, pair: Pair) -> None:
    code, said = _as(pair, "manager", "note", "hello", "--to", to)
    assert code == 0 and "nobody here" not in said and "not running" not in said, said


def test_with_one_manager_a_note_to_nobody_is_as_it_was(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(project, monkeypatch, "note", "hello", "--to", "nobody-1")
    assert code == 0 and "nobody here" not in said


# --- power saver -------------------------------------------------------------------------------


def test_power_saver_tells_every_manager(pair: Pair) -> None:
    did: list[str] = []
    rows = list(pair.now().values())
    assert power_saver._tell(power_saver.default_seams(), rows, "don't spawn", did) == []
    assert set(pair.nudged()) == {"manager", "docs"} and did == ["told 2 managers"]


def test_a_hold_power_saver_forgets_is_said_to_whom_it_held(pair: Pair) -> None:
    now = datetime.now(tz=UTC)
    hold = fleet_service.Hold(
        pair.project.id, now, now + timedelta(seconds=15), "rlx 81% CPU", saver=True,
        managers=("docs",),
    )  # fmt: skip
    with store_session() as store:
        store.set_meta(fleet_service._BUSY_HOLD_META + pair.project.id, hold.as_meta())
    fleet_service.stop(pair.project, "docs")
    pair.tmux.typed.clear()
    assert fleet_service.release_power_saver_holds() == 1
    with store_session() as store:
        lines = [e for e in store.recent_events(pair.project.id, limit=20) if e.kind == "watch"]
    said = [line for line in lines if line.manager == "docs"]
    live = [line for line in lines if line.manager == "manager"]
    assert len(said) == 1 and "carry on" in said[0].text, "it is down: it reads it when it is back"
    assert live == [], "whoever runs is told by power saver's own note"


def test_reap_finished_by_itself_looks_at_every_managers_agents(pair: Pair) -> None:
    looked = autostop.reap_finished([pair.project], dry_run=True, asked=True)
    assert {item.verdict.agent.label for item in looked} == {"coder-1", "coder-2"}


# --- found on the way through --------------------------------------------------------------------


@pytest.mark.parametrize("saver", [True, False])
def test_a_hold_stays_for_the_manager_that_is_still_held(
    saver: bool, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`manager`'s spawn is let in; `docs`, held by the same hold, is told by the watcher."""
    now = datetime.now(tz=UTC)
    hold = fleet_service.Hold(
        pair.project.id, now - timedelta(seconds=9), now + timedelta(minutes=4), "busy",
        saver=saver, managers=("manager", "docs"),
    )  # fmt: skip
    key = fleet_service._BUSY_HOLD_META + pair.project.id
    with store_session() as store:
        store.set_meta(key, hold.as_meta())
    monkeypatch.setattr(fleet_service, "_power_saver_busy", lambda: None)
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", pair.manager.id)
    fleet_service._let_in(pair.project, hold)
    (left,) = fleet_service.freed_holds()
    assert left.hold.managers == ("docs",)
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", pair.docs.id)
    fleet_service._let_in(pair.project, left.hold)
    assert fleet_service.holds() == []


def test_with_one_manager_a_spawn_let_in_forgets_the_hold(
    one: FleetAgent, project: ProjectInfo
) -> None:
    now = datetime.now(tz=UTC)
    hold = fleet_service.Hold(project.id, now, now + timedelta(minutes=4), "busy")
    with store_session() as store:
        store.set_meta(fleet_service._BUSY_HOLD_META + project.id, hold.as_meta())
    fleet_service._let_in(project, hold)
    assert fleet_service.holds() == []


def test_a_note_to_a_paused_agent_says_when_it_is_read(pair: Pair) -> None:
    _resumable(pair.now()["coder-2"], Path(pair.project.root))
    fleet_service.pause_agent(pair.project, "coder-2", actor="user")
    code, said = _as(pair, "docs", "note", "hello", "--to", "coder-2")
    assert code == 0 and "coder-2 is paused: it reads this when it is resumed" in said, said
    code, said = _as(pair, "manager", "note", "hello", "--to", "coder-2")
    assert code != 0 and "coder-2 belongs to 'docs'" in said, (
        "paused, it is still another manager's"
    )


def test_a_note_to_a_parked_agent_is_on_the_board_it_wakes_from(pair: Pair) -> None:
    _park(pair, "coder-2")
    code, said = _as(pair, "docs", "note", "one more thing", "--to", "coder-2")
    assert code == 0 and "paused" not in said and "nobody" not in said, said
    assert "coder-2" in {label for label, row in pair.now().items() if row.ended_at is None}


def test_an_agent_reaches_every_manager_or_one_by_its_session(pair: Pair) -> None:
    pair.read_all()
    team_service.add_note("news", session_ref=pair.writer.session_id, to_role="managers")
    assert set(pair.nudged()) == {"manager", "docs"}
    pair.read_all()
    event = team_service.add_note(
        "news", session_ref=pair.writer.session_id, to_role=pair.manager.session_id
    )
    assert (event.manager, event.to_role) == (PROJECT_BOARD, "manager")
    assert pair.nudged() == ["manager"]


def test_one_managers_reap_acts_on_another_project_as_ever(pair: Pair) -> None:
    with store_session() as store:
        only = managers.own_agents(store, pair.docs.session_id)
    assert only == managers.Own(pair.project.id, "docs")
    elsewhere = pair.coder.model_copy(update={"project_id": "prj_other"})
    assert only.has(pair.now()["coder-2"]) and only.has(pair.now()["docs"])
    assert only.has(elsewhere) and not only.has(pair.now()["coder-1"])


def test_the_last_manager_reaps_everything(pair: Pair) -> None:
    _close_docs(pair)
    pair.tmux.die(pair.now()["coder-1"].pane_id, 0)
    code, said = _as(pair, "manager", "fleet", "reap")
    assert code == 0 and "--all-managers" not in said, said
