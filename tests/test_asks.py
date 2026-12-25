from __future__ import annotations

import importlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.config import ExperimentalSettings
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo, TeamEvent, TeamSession
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import queue as captain_queue
from aisquare.services.delivery import TellResult
from aisquare.services.remote_needs import needs_from_board

CODER = "bbbb2222-0000-0000-0000-000000000000"
MANAGER = "aaaa1111-0000-0000-0000-000000000000"
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)

pytestmark = pytest.mark.usefixtures("project_capture")


@pytest.fixture(autouse=True)
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


@pytest.fixture(autouse=True)
def stored_coder(work_dir: Path) -> None:
    now = datetime.now(UTC)
    with store_session() as store:
        project = team_project(work_dir)
        store.ensure_project(project)
        store.upsert_session(
            TeamSession(
                id=CODER,
                project_id=project.id,
                role="coder",
                started_at=now,
                last_seen_at=now,
            )
        )


@pytest.fixture
def ask_service() -> Any:
    return importlib.import_module("aisquare.services.asks")


@pytest.fixture
def asks_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AISQUARE_EXPERIMENTAL_ASKS", "1")


@dataclass
class Deliveries:
    nudges: list[str] = field(default_factory=list)
    tells: list[tuple[str, str, bool]] = field(default_factory=list)


@pytest.fixture(autouse=True)
def delivery_fakes(monkeypatch: pytest.MonkeyPatch) -> Deliveries:
    calls = Deliveries()

    def nudge(project_id: str, *, reason: str, board: str) -> None:
        calls.nudges.append(reason)

    def tell(
        project: ProjectInfo,
        label: str,
        text: str,
        *,
        sender: str | None = None,
        agent_id: str | None = None,
        note: bool = True,
    ) -> TellResult:
        calls.tells.append((label, text, note))
        return TellResult("no", "the agent is working")

    monkeypatch.setattr(team_service, "_nudge_manager", nudge)
    monkeypatch.setattr(fleet_service, "tell", tell)
    return calls


def _start(runner: CliRunner, work: Path, session_id: str = CODER, role: str = "coder") -> None:
    monkey_role = pytest.MonkeyPatch()
    monkey_role.setenv("AISQUARE_ROLE", role)
    try:
        result = runner.invoke(
            app,
            ["hook", "session-start"],
            input=json.dumps({"cwd": str(work), "session_id": session_id, "source": "startup"}),
        )
    finally:
        monkey_role.undo()
    assert result.exit_code == 0, result.output


def _question(work: Path, text: str, *, to: str = "owner") -> TeamEvent:
    return team_service.add_note(text, session_ref=CODER, to_role=to, kind="question", cwd=work)


def _event(
    seq: int,
    text: str,
    *,
    kind: str = "question",
    session_id: str | None = CODER,
    to_role: str | None = "owner",
    at: datetime = NOW,
    meta: dict[str, object] | None = None,
) -> TeamEvent:
    return TeamEvent(
        seq=seq,
        id=f"evt_ask_{seq}",
        project_id="prj_test",
        session_id=session_id,
        kind=kind,
        text=text,
        to_role=to_role,
        created_at=at,
        meta=meta,
    )


def _sessions(project_id: str = "prj_test") -> list[TeamSession]:
    return [
        TeamSession(
            id=CODER,
            project_id=project_id,
            role="coder",
            label="coder-1",
            started_at=NOW - timedelta(hours=2),
            last_seen_at=NOW,
        ),
        TeamSession(
            id=MANAGER,
            project_id=project_id,
            role="manager",
            label="manager",
            started_at=NOW - timedelta(hours=2),
            last_seen_at=NOW,
        ),
    ]


def test_each_question_stays_open_until_its_own_linked_close(
    ask_service: Any, asks_on: None, work_dir: Path
) -> None:
    first = _question(work_dir, "Which port?")
    second = _question(work_dir, "Which branch?")
    project_id = team_project(work_dir).id

    rows = ask_service.list_asks(project_id)
    assert [(row.event.id, row.state) for row in rows] == [
        (first.id, "open"),
        (second.id, "open"),
    ]

    written = ask_service.write_move(second.id, move="answered", text="the release branch")
    assert written.event.meta == {
        "reply_to": second.id,
        "move": "answered",
    }
    rows = ask_service.list_asks(project_id)
    assert [(row.event.id, row.state) for row in rows] == [
        (first.id, "open"),
        (second.id, "answered"),
    ]
    assert rows[1].as_dict()["answer"] == "the release branch"


def test_only_a_linked_move_changes_the_manager_and_phone_readers(
    ask_service: Any, asks_on: None
) -> None:
    first = _event(1, "first", meta={"ask": {}})
    second = _event(2, "second", meta={"ask": {}})
    unrelated = _event(3, "still working", kind="note", to_role=None)
    answer = _event(
        4,
        "second answer",
        kind="note",
        session_id=None,
        to_role="coder-1",
        meta={"reply_to": second.id, "move": "answered"},
    )
    authors = {CODER: "coder-1", MANAGER: "manager"}

    events = [first, second, unrelated]
    assert team_service._unanswered(events, authors) == [first, second]
    board = needs_from_board(
        events,
        _sessions(),
        [],
        project=ProjectInfo(id="prj_test", root=Path("/tmp/test")),
        now=NOW,
        manager_live=True,
    )
    assert [item.excerpt for item in board] == ["second", "first"]

    events.append(answer)
    assert team_service._unanswered(events, authors) == [first]
    board = needs_from_board(
        events,
        _sessions(),
        [],
        project=ProjectInfo(id="prj_test", root=Path("/tmp/test")),
        now=NOW,
        manager_live=True,
    )
    assert [item.excerpt for item in board] == ["first"]


def test_historical_questions_keep_the_legacy_read(ask_service: Any, asks_on: None) -> None:
    old_first = _event(1, "old first")
    old_second = _event(2, "old second")
    new_first = _event(3, "new first", session_id=MANAGER, meta={"ask": {}})
    new_second = _event(4, "new second", session_id=MANAGER, meta={"ask": {}})
    authors = {CODER: "coder-1", MANAGER: "manager"}

    opened = ask_service.open_questions(
        [old_first, old_second, new_first, new_second], authors, now=NOW
    )
    assert opened == [old_second, new_first, new_second]
    assert ask_service.read_asks([old_first, old_second, new_first], now=NOW) == [
        ask_service.read_asks([new_first], now=NOW)[0]
    ]


def test_an_explicit_question_survives_age_and_unrelated_replies(
    ask_service: Any, asks_on: None
) -> None:
    asked = _event(1, "Still waiting?", at=NOW - timedelta(hours=25), meta={"ask": {}})
    reply = _event(2, "unrelated", kind="note", session_id=None, to_role="coder-1")
    events = [asked, reply]
    project = ProjectInfo(id="prj_test", root=Path("/tmp/test"))

    assert ask_service.open_ids(events, now=NOW) == {asked.id}
    assert [
        item.excerpt
        for item in needs_from_board(
            events, _sessions(), [], project=project, now=NOW, manager_live=True
        )
    ] == ["Still waiting?"]


def test_owner_and_manager_questions_have_counted_wakes(
    ask_service: Any, asks_on: None, work_dir: Path, delivery_fakes: Deliveries
) -> None:
    for index in range(20):
        owner_ask = _question(work_dir, f"owner question {index}")
    assert delivery_fakes.nudges == []
    manager = _sessions(team_project(work_dir).id)[1]
    assert team_service.wake_class(owner_ask, manager) == "info"

    manager_ask = _question(work_dir, "manager question", to="manager")
    assert delivery_fakes.nudges == ["question"]
    assert team_service.wake_class(manager_ask, manager) == "wake"
    assert len(ask_service.list_asks(team_project(work_dir).id)) == 21

    _question(work_dir, "a handle question", to="@someone")
    assert delivery_fakes.nudges == ["question"]
    team_service.add_note(
        "delegated question",
        session_ref=CODER,
        to_role="owner",
        kind="question",
        ask={"delegate": "coder-2"},
        cwd=work_dir,
    )
    assert delivery_fakes.nudges == ["question", "question"]


def test_a_manager_question_without_an_addressee_belongs_to_the_owner(
    ask_service: Any, asks_on: None
) -> None:
    asked = _event(1, "Choose one", session_id=MANAGER, to_role=None, meta={"ask": {}})
    other = _event(2, "For a teammate", to_role="coder-2", meta={"ask": {}})
    rows = ask_service.read_asks(
        [asked, other], roles={MANAGER: "manager", CODER: "coder"}, now=NOW
    )
    assert [row.owner for row in rows] == ["owner", "coder-2"]
    assert [row.event.id for row in rows if row.owner == "owner" and row.open] == [asked.id]


def test_deferral_expires_and_handover_changes_the_owner(
    ask_service: Any, asks_on: None, work_dir: Path
) -> None:
    deferred = _question(work_dir, "Later?")
    handed = _question(work_dir, "Whose?")
    project_id = team_project(work_dir).id

    ask_service.write_move(deferred.id, move="deferred", until=NOW + timedelta(hours=1))
    ask_service.write_move(handed.id, move="handed", owner="coder-2")
    rows = {row.event.id: row for row in ask_service.list_asks(project_id, now=NOW)}
    assert rows[deferred.id].state == "deferred"
    assert not rows[deferred.id].open
    assert rows[handed.id].state == "open"
    assert rows[handed.id].owner == "coder-2"

    rows = {
        row.event.id: row for row in ask_service.list_asks(project_id, now=NOW + timedelta(hours=2))
    }
    assert rows[deferred.id].state == "open"
    assert rows[deferred.id].open


def test_closing_is_final_and_names_the_first_answer(
    ask_service: Any, asks_on: None, work_dir: Path
) -> None:
    asked = _question(work_dir, "Pick one")
    first = ask_service.write_move(asked.id, move="answered", text="first answer")

    with pytest.raises(ask_service.AskClosedError) as caught:
        ask_service.write_move(asked.id, move="dropped", text="second close")
    assert caught.value.first.id == first.event.id
    assert "first answer" in str(caught.value)
    assert len(ask_service.list_asks(team_project(work_dir).id)[0].moves) == 1


def test_an_idle_agent_is_typed_to_after_the_answer_is_stored(
    ask_service: Any,
    asks_on: None,
    work_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _question(work_dir, "Which port?")
    seen: list[str] = []

    def tell(project: ProjectInfo, label: str, text: str, **kwargs: Any) -> TellResult:
        with store_session() as store:
            linked = [
                event
                for event in store.recent_events(project.id, limit=20)
                if (event.meta or {}).get("reply_to") == asked.id
            ]
        assert len(linked) == 1
        assert kwargs["note"] is False
        assert "\n" not in text
        assert "8750" in text
        seen.append(label)
        return TellResult("yes", "typed")

    monkeypatch.setattr(fleet_service, "tell", tell)
    result = ask_service.write_move(asked.id, move="answered", text="8750")
    assert result.delivered
    assert seen == ["coder"]


def test_a_working_agent_receives_the_stored_answer_at_turn_end(
    ask_service: Any,
    asks_on: None,
    runner: CliRunner,
    work_dir: Path,
) -> None:
    _start(runner, work_dir)
    prompt = runner.invoke(
        app,
        ["hook", "user-prompt-submit"],
        input=json.dumps({"cwd": str(work_dir), "session_id": CODER, "prompt": "work"}),
    )
    assert prompt.exit_code == 0, prompt.output
    asked = _question(work_dir, "Which branch?")

    result = ask_service.write_move(asked.id, move="answered", text="release")
    assert not result.delivered
    decision = team_service.hook_stop(CODER, work_dir)
    assert decision is not None
    assert "release" in decision.reason
    assert result.event.to_role == "coder"


def test_note_flags_and_the_json_list_preserve_safe_text(
    ask_service: Any,
    asks_on: None,
    runner: CliRunner,
    work_dir: Path,
) -> None:
    long_text = "pick [/dev] or [b]8750[/b]?\n" + "x" * 5_000
    written = runner.invoke(
        app,
        [
            "note",
            long_text,
            "--kind",
            "question",
            "--to",
            "owner",
            "--option",
            "Tab",
            "--option",
            "Web",
            "--stops",
            "the build",
            "--source",
            "https://example.test/ask/1",
            "--from",
            "external-fleet",
            "--delegate",
            "coder-2",
            "--maybe",
        ],
    )
    assert written.exit_code == 0, written.output
    duplicate = runner.invoke(
        app,
        ["note", "a duplicate", "--kind", "question", "--source", "https://example.test/ask/1"],
    )
    assert duplicate.exit_code == 0, duplicate.output

    listed = runner.invoke(app, ["asks", "--json"])
    assert listed.exit_code == 0, listed.output
    rows = json.loads(listed.stdout)
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "pick [/dev] or [b]8750[/b]?"
    assert row["options"] == ["Tab", "Web"]
    assert row["stops"] == "the build"
    assert row["source"] == "https://example.test/ask/1"
    assert row["from"] == "external-fleet"
    assert row["delegate"] == "coder-2"
    assert row["maybe"] is True
    assert row["kind"] == "decision"
    with store_session() as store:
        stored = store.get_event(row["event_id"])
        assert stored is not None and stored.text == long_text


def test_answer_option_and_all_move_flags_work_at_the_command_line(
    ask_service: Any,
    asks_on: None,
    runner: CliRunner,
    work_dir: Path,
) -> None:
    for text in ("Choose", "Drop it", "Later", "Hand it"):
        result = runner.invoke(app, ["note", text, "--kind", "question", "--to", "owner"])
        assert result.exit_code == 0, result.output
    chosen = runner.invoke(
        app,
        ["note", "Choose with options", "--kind", "question", "--option", "Tab", "--option", "Web"],
    )
    assert chosen.exit_code == 0, chosen.output
    rows = json.loads(runner.invoke(app, ["asks", "--json"]).stdout)
    by_title = {row["title"]: row for row in rows}

    answered = runner.invoke(app, ["answer", by_title["Choose with options"]["id"], "1"])
    assert answered.exit_code == 0, answered.output
    dropped = runner.invoke(app, ["answer", by_title["Drop it"]["id"], "not needed", "--drop"])
    assert dropped.exit_code == 0, dropped.output
    later = runner.invoke(app, ["answer", by_title["Later"]["id"], "--later", "1h"])
    assert later.exit_code == 0, later.output
    handed = runner.invoke(app, ["answer", by_title["Hand it"]["id"], "--hand", "coder-2"])
    assert handed.exit_code == 0, handed.output

    rows = json.loads(runner.invoke(app, ["asks", "--json"]).stdout)
    by_title = {row["title"]: row for row in rows}
    assert by_title["Choose with options"]["state"] == "answered"
    assert by_title["Choose with options"]["option"] == 1
    with store_session() as store:
        answer_event = store.get_event(by_title["Choose with options"]["answer_event_id"])
        assert answer_event is not None and answer_event.kind == "decision"
    assert by_title["Drop it"]["state"] == "dropped"
    assert by_title["Later"]["state"] == "deferred"
    assert by_title["Hand it"]["state"] == "open"
    assert by_title["Hand it"]["owner"] == "coder-2"

    again = runner.invoke(app, ["answer", by_title["Choose with options"]["id"], "2"])
    assert again.exit_code != 0
    assert "Tab" in again.output


def test_the_switch_is_off_by_default_and_off_writes_stay_legacy(
    ask_service: Any,
    runner: CliRunner,
    work_dir: Path,
    delivery_fakes: Deliveries,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert ExperimentalSettings().asks is False
    refused = runner.invoke(app, ["asks", "--json"])
    assert refused.exit_code != 0
    flagged = runner.invoke(
        app, ["note", "not enabled", "--kind", "question", "--option", "one", "--option", "two"]
    )
    assert flagged.exit_code != 0

    event = _question(work_dir, "legacy behaviour")
    assert event.meta is None or "ask" not in event.meta
    assert delivery_fakes.nudges == ["question"]

    monkeypatch.setenv("AISQUARE_EXPERIMENTAL_ASKS", "1")
    typed = _question(work_dir, "new behaviour")
    assert [row.event.id for row in ask_service.list_asks(team_project(work_dir).id)] == [typed.id]
    assert delivery_fakes.nudges == ["question"]


class QueueSources:
    def __init__(self, project: ProjectInfo, session: TeamSession) -> None:
        self.project = project
        self.session = session
        self.stored_events: list[TeamEvent] = []

    def projects(self) -> list[ProjectInfo]:
        return [self.project]

    def agents(self, project: ProjectInfo) -> list[Any]:
        return []

    def tasks(self, project_id: str) -> list[Any]:
        return []

    def events(self, project_id: str, *, since_seq: int) -> list[TeamEvent]:
        return [event for event in self.stored_events if event.seq > since_seq]

    def recent_events(self, project_id: str, *, limit: int) -> list[TeamEvent]:
        return self.stored_events[-limit:]

    def events_about(self, project_id: str, task_id: str, *, since: datetime) -> list[TeamEvent]:
        return []

    def latest_seq(self, project_id: str) -> int:
        return self.stored_events[-1].seq if self.stored_events else 0

    def sessions(self, project_id: str) -> list[TeamSession]:
        return [self.session]

    def standing_by(self, *args: Any, **kwargs: Any) -> frozenset[str]:
        return frozenset()

    def pane_tail(self, status: Any) -> list[str]:
        return []

    def pull_requests(self, project: ProjectInfo) -> list[Any]:
        return []


def test_a_linked_close_resolves_the_captains_existing_row(
    ask_service: Any, asks_on: None, tmp_path: Path
) -> None:
    project = ProjectInfo(id="prj_test", root=tmp_path)
    manager = _sessions()[1].model_copy(update={"project_id": project.id})
    sources = QueueSources(project, manager)
    asked = _event(1, "Captain question", session_id=MANAGER, to_role=None, meta={"ask": {}})
    sources.stored_events.append(asked)
    queue = captain_queue.AttentionQueue(
        tmp_path / "queue.json", sources=sources, clock=lambda: NOW
    )

    queue.refresh()
    (row,) = queue.items()
    assert row.status == "open"

    sources.stored_events.append(
        _event(
            2,
            "answered",
            kind="note",
            session_id=None,
            to_role="manager",
            meta={"reply_to": asked.id, "move": "answered"},
        )
    )
    queue.refresh()
    assert queue.get(row.id).status == "resolved"
