"""Remote's needs-you scan and Transcript tab for a Kimi Code CLI fleet agent, its journal
named by its own hooks (#854's blocker 1, tester report issuecomment-7437190402).

Kimi Code 2.9.0's ``SessionStart`` and ``UserPromptSubmit`` carry no ``transcript_path``; only
its ``Stop`` does. The board session's ``transcript_path``, which Remote's Transcript tab, the
needs-you scan and ``metrics ledger`` read, was set from the start and the prompt alone, so a
real Kimi fleet agent's stayed empty: a question open on its screen read ``working`` with no
card, and its Transcript tab was blank. Now its hooks name the session's ``wire.jsonl`` by its
id (``agent_events._with_transcript``, the reader's ``conversations``), a prompt fills a session
that names none, and the ``Stop``'s path reaches the board session too
(``team.hook_transcript``).

Each test drives the hooks through ``agent_events.handle`` with 2.9.0's own payloads
(``tests/fixtures/agent_events/kimi.json``), over the journal a real fleet coder's TUI session
wrote (``tests/fixtures/kimi_wire/tui``), cut where its question was open on screen.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import agents
from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.kimi_transcript import TRANSCRIPT
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_events, remote_needs, token_ledger
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.remote_needs import needs_agent_now, scan_needs_you
from aisquare.services.remote_server import _live_transcript as live_transcript
from tests.test_remote_needs import FakeTmux, _rooted

KIMI = get_adapter("kimi")
FIXTURES = Path(__file__).parent / "fixtures"
EVENTS = json.loads((FIXTURES / "agent_events" / "kimi.json").read_text(encoding="utf-8"))
TUI = FIXTURES / "kimi_wire" / "tui"
MOMENTS = json.loads((TUI / "moments.json").read_text(encoding="utf-8"))
SESSION = "session_4ce5c614-2c8a-4dec-9e61-e405f80e2c1c"
QUESTION = "Which way shall we go?"
LABEL = "coder-1"


def _payload(event: str, cwd: Path, **changes: Any) -> dict[str, Any]:
    payload: dict[str, Any] = copy.deepcopy(EVENTS["events"][event]["payload"])
    payload["session_id"] = SESSION
    payload["cwd"] = str(cwd)
    payload.update(changes)
    return payload


def _journal(home: Path, moment: str, newest: datetime) -> Path:
    """The TUI session's main journal as it stood at ``moment``, under ``home`` where Kimi
    Code keeps it (``sessions/<workspace>/<session id>/agents/main/wire.jsonl``), its times
    moved by the one distance that makes its newest ``newest``."""
    lines = (TUI / "agents" / "main" / "wire.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines[: MOMENTS[moment]]]
    stamps = [r.get("time", r.get("created_at")) for r in records]
    by = int(newest.timestamp() * 1000) - max(s for s in stamps if isinstance(s, int))
    for record in records:
        for key in ("time", "created_at"):
            if isinstance(record.get(key), int):
                record[key] += by
    wire = home / "sessions" / "wd_w_0123456789ab" / SESSION / "agents" / "main" / "wire.jsonl"
    wire.parent.mkdir(parents=True, exist_ok=True)
    wire.write_text(
        "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records), encoding="utf-8"
    )
    return wire


@pytest.fixture
def board(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, project_capture: None) -> Path:
    """A tracked project with the team on, its coder's hooks run from it."""
    root = tmp_path / "alpha"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setattr(agents, "_home", lambda: tmp_path)
    monkeypatch.setenv("AISQUARE_HARNESS_PROBE", "0")
    monkeypatch.setenv("AISQUARE_TEAM", "1")
    monkeypatch.setenv("AISQUARE_ROLE", "coder")
    with store_session() as store:  # as `asq init` registers it: the phone's scan reads it
        store.onboard_project(_rooted(root))
    assert team_project(root).id == _rooted(root).id
    return root


@pytest.fixture
def tmux(monkeypatch: pytest.MonkeyPatch) -> FakeTmux:
    """Kimi Code's pane, quiet while its question waits."""
    pane = FakeTmux(command="kimi", quiet_for=120)
    monkeypatch.setattr(fleet_service, "server_for", lambda socket, config=None: pane)
    return pane


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Path]:
    yield tmp_path / "kimi-home"


def _project(board: Path) -> ProjectInfo:
    return team_project(board)


def _row(project: ProjectInfo, home: Path) -> None:
    """The fleet row a spawn wrote, bound to the session its hooks name."""
    session_id = agent_events.session_key(KIMI, home, SESSION)
    with store_session() as store:
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_kimi", project_id=project.id, label=LABEL, role="coder", agent="kimi",
                binary="kimi", pane_id="%1", session_id=session_id, cwd=project.root,
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )  # fmt: skip


def _recorded(home: Path) -> str | None:
    with store_session() as store:
        session = store.get_session(agent_events.session_key(KIMI, home, SESSION))
    assert session is not None, "the hooks' board session"
    return session.transcript_path


def _hooks(board: Path, home: Path, *, named_by: str, now: datetime) -> Path:
    """Its hooks as 2.9.0 fires them, its journal named by ``named_by``: the start (the journal
    there already, listed by its id), the prompt (the journal written after the start), or a
    ``Stop`` (nothing listed: the Stop's own ``transcript_path``). Returns the journal, cut
    where the turn's question is open."""
    if named_by == "its start":
        wire = _journal(home, "question", now - timedelta(seconds=30))
    agent_events.handle(KIMI, _payload("SessionStart", board), home)
    if named_by == "its first prompt":
        wire = _journal(home, "question", now - timedelta(seconds=30))
    if named_by == "its Stop":
        wire = _journal(home, "refused", now - timedelta(minutes=1))
        agent_events.handle(KIMI, _payload("UserPromptSubmit", board), home)
        assert _recorded(home) is None, "named by nothing but its Stop"
        agent_events.handle(KIMI, _payload("Stop", board, transcript_path=str(wire)), home)
        wire = _journal(home, "question", now - timedelta(seconds=30))
    prompt = {"hook_event_name": "UserPromptSubmit", "is_steer": False}
    prompt["prompt"] = [{"type": "text", "text": f"[[ask {QUESTION}]]"}]
    agent_events.handle(KIMI, _payload("UserPromptSubmit", board, **prompt), home)
    return wire


@pytest.mark.parametrize("named_by", ["its start", "its first prompt", "its Stop"])
def test_a_kimi_agents_open_question_is_a_card_and_its_transcript_a_page(
    board: Path,
    home: Path,
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
    named_by: str,
) -> None:
    """The board session names the journal its hooks named, whichever did, and Remote reads it:
    the question open on screen is a question card with Kimi Code's own keys (its options on
    their digits, Esc to cancel), the snapshot the actions guard reads holds it pending, and
    the Transcript tab's page shows the conversation down to it, and ``metrics ledger`` counts
    its requests. Before, the row read ``working`` with no card, an empty page, and a ledger
    row of ``(no transcript)``."""
    if named_by == "its Stop":  # nothing listed: the Stop's own path alone names it
        monkeypatch.setattr(type(TRANSCRIPT), "conversations", lambda self, home: iter(()))
    project = _project(board)
    now = datetime.now(UTC)
    wire = _hooks(board, home, named_by=named_by, now=now)
    _row(project, home)

    assert _recorded(home) == str(wire)
    snap = needs_agent_now(project, LABEL, now=now)
    assert snap.tail is not None
    assert [call.name for call in snap.tail.pending] == ["AskUserQuestion"]
    assert remote_needs.needs_tool_pending(snap)
    assert [(item.kind, item.reason) for item in snap.items] == [
        ("question", f"{LABEL} asks you a question")
    ]
    (card,) = scan_needs_you(remote_needs.live_needs_sources(), now=now, dismissed=())
    assert (card.kind, card.reason) == ("question", f"{LABEL} asks you a question")
    assert QUESTION in card.excerpt
    keys = [answer.keys for answer in card.answers]
    assert keys[-1] == ("Escape",) and keys[0] == ("1",), keys
    page = live_transcript(LABEL, project.id, 200, None, 60)
    shown = page["lines"]
    assert isinstance(shown, list)
    lines = [str(line) for line in shown]
    assert any(QUESTION in line for line in lines), lines
    with store_session() as store:  # `metrics ledger`, off the same board session
        session = store.get_session(agent_events.session_key(KIMI, home, SESSION))
    assert session is not None
    (row,) = token_ledger.ledger([session])
    assert row.transcript_found and row.requests > 0, row


def test_knocked_out_a_kimi_agents_board_session_names_no_journal_and_remote_reads_nothing(
    board: Path, home: Path, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tester's repro: with the journal named by none of its hooks (the lookup, the
    prompt's fill and the Stop's path all out), the board session names no transcript, the
    question open on screen is no card and the Transcript tab's page is empty."""
    monkeypatch.setattr(agent_events, "_with_transcript", lambda adapter, event, home: event)
    monkeypatch.setattr(team_service, "hook_transcript", lambda *_: False)
    project = _project(board)
    now = datetime.now(UTC)
    _hooks(board, home, named_by="its start", now=now)
    _row(project, home)

    assert _recorded(home) is None
    assert scan_needs_you(remote_needs.live_needs_sources(), now=now, dismissed=()) == []
    assert live_transcript(LABEL, project.id, 200, None, 60)["lines"] == []


def test_a_stop_never_moves_a_board_session_off_a_journal_it_names_on_disk(
    board: Path, home: Path, tmp_path: Path
) -> None:
    """``team.hook_transcript`` fills a session that names none, or one whose file is gone;
    a session naming a journal on disk keeps it, and an unknown session is no write."""
    now = datetime.now(UTC)
    wire = _journal(home, "question", now)
    agent_events.handle(KIMI, _payload("SessionStart", board), home)
    session_id = agent_events.session_key(KIMI, home, SESSION)
    assert _recorded(home) == str(wire)
    other = tmp_path / "elsewhere.jsonl"
    other.write_text("{}\n", encoding="utf-8")
    assert team_service.hook_transcript(session_id, str(other)) is False
    assert _recorded(home) == str(wire)
    assert team_service.hook_transcript("no-such-session", str(other)) is False
    assert team_service.hook_transcript(session_id, None) is False
    wire.unlink()
    assert team_service.hook_transcript(session_id, str(other)) is True
    assert _recorded(home) == str(other)
