"""What the installed Kimi Code CLI writes to its transcript, read as rlx reads it (KB2, #111).

Run ``AISQUARE_TEST_KIMI=1 pytest tests/test_kimi_native_wire.py`` (``tests/run_kimi_native.py``
runs it with the rest of the native Kimi suite, as CI's ``kimi`` job does). The model is the
native suite's loopback stub (``tests.test_claude_native.Stub``) under a Kimi model's id, with a
fake key: no account, no login, no spend. The home, the user's home and the workspace are a
``mkdtemp`` of the test's own under ``/var/tmp``, removed after it.

Two sessions, each read by rlx's reader (``kimi_transcript``, ``kimi_usage``) as the fleet
reads it. The first is four prompts, each a ``kimi -p`` on it (``-S``): a Bash call, a
subagent that runs one of its own (``Agent``), plain words, and a turn the model's API
refuses; every reply brings a cache read and a cache write. The second is a fleet coder's in
its TUI, in a slot rlx made, which asks before a tool: a command refused at its dialog, a
question, its words, a write approved, an Esc while it works and a command left running in
the background.

``RLX_RECORD_KIMI_WIRE=<folder>`` copies each session there (``print/`` and ``tui/``, its
temporary paths, time zone and the tool schemas and system prompt no reader reads scrubbed,
:func:`scrubbed`) with the TUI's moments (``moments.json``: the main journal's line count at
each), what ``tests/fixtures/kimi_wire/`` and ``tests/fixtures/agent_transcripts/kimi.json``
hold.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import tests.test_claude_native as native
from aisquare.core.agent_adapters import kimi_transcript
from aisquare.core.agent_adapters.kimi_transcript import TRANSCRIPT, last_failure
from aisquare.services import fleet, remote_needs, team
from aisquare.services.remote_server import _live_transcript as live_transcript
from tests.test_claude_native import DONE, Stub
from tests.test_kimi_native import AGENT, FAKE_KEY, Kit, env_model, kimi_kit, model_env

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("AISQUARE_TEST_KIMI") != "1", reason="opt-in native Kimi Code test"
    ),
    pytest.mark.usefixtures("real_kimi"),  # conftest hides `kimi` from every other test (107)
]

MODEL = "k3.1-pro"
"""A Kimi model's id, as the model the stub answers as: what a turn's end records."""
ENV_MODEL = "__kimi_env_model__"
"""What Kimi Code names the model of its ``KIMI_MODEL_*`` variables in a ``usage.record``."""
CACHE_READ = 300
CACHE_WRITE = 40
PROMPTS = (
    "first [[bash echo kimi-wire-ok]]",
    "[[agent bash echo kimi-sub-ok]]",
    "plain words, no tool",
    "[[fail]] this one",
)
RECORD_TO = os.environ.get("RLX_RECORD_KIMI_WIRE")
"""A folder to copy the sessions to (``tests/fixtures/kimi_wire/`` refreshed by hand)."""
FIXTURE_ROOT = "/var/tmp/asq-kimi-fixture"
"""What a recorded session's temporary folder reads as in the fixtures."""
_UNREAD = {"tools.settled", "tool_select.initialized", "llm.tools_snapshot"}
"""Records no reader reads whose ``tools`` are 47 KB of schema each: kept, emptied."""


def scrubbed(line: str, root: Path) -> str:
    """One journal line as the fixtures keep it: the test's temporary folder as
    :data:`FIXTURE_ROOT`, the tool schemas of :data:`_UNREAD` and a ``profile.bind``'s system
    prompt emptied. The line count, and so every moment, is the recording's; its time zone
    is UTC (``TZ``, :func:`utc`)."""
    if not line.strip():
        return line
    record = json.loads(line.replace(str(root), FIXTURE_ROOT))
    if record.get("type") in _UNREAD and isinstance(record.get("tools"), list):
        record["tools"] = []
    if record.get("type") == "profile.bind" and isinstance(record.get("systemPrompt"), str):
        record["systemPrompt"] = ""
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kimi Code tells its model the machine's time zone, which a recording keeps: UTC."""
    monkeypatch.setenv("TZ", "UTC")


def record_session(session: Path, root: Path, name: str) -> Path | None:
    """The session's ``state.json`` and journals copied under :data:`RECORD_TO` as ``name``,
    scrubbed; neither the fake key nor a machine's time zone is in any of it."""
    if not RECORD_TO:
        return None
    target = Path(RECORD_TO) / name
    if target.exists():
        shutil.rmtree(target)
    for source in sorted(session.rglob("*")):
        kept = source.name == kimi_transcript.WIRE or source == session / kimi_transcript.STATE
        if not source.is_file() or not kept:
            continue
        text = source.read_text(encoding="utf-8")
        assert FAKE_KEY not in text, f"the key in {source}"
        assert "timezone (UTC)" in text or "timezone (" not in text, f"a time zone in {source}"
        if source.suffix == ".jsonl":
            text = "".join(scrubbed(line, root) + "\n" for line in text.splitlines())
        else:
            text = text.replace(str(root), FIXTURE_ROOT)
        out = target / source.relative_to(session)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    return target


@dataclass
class Recorded:
    home: Path
    workspace: Path
    session: Path
    """``sessions/<workspace id>/<session id>/``."""
    runs: list[subprocess.CompletedProcess[str]]
    stub: Stub

    @property
    def wire(self) -> Path:
        return self.session / "agents" / "main" / "wire.jsonl"


def _usage(input_tokens: int, output_tokens: int) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": CACHE_WRITE,
        "cache_read_input_tokens": CACHE_READ,
    }


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> Iterator[Recorded]:
    """The four prompts run on one session of the installed ``kimi``."""
    binary = shutil.which("kimi")
    assert binary, "AISQUARE_TEST_KIMI requires an installed Kimi Code CLI"
    monkeypatch.setattr(native, "_usage", _usage)  # a cache read and write in every reply
    utc(monkeypatch)
    root = Path(tempfile.mkdtemp(prefix="asq-kimi-wire-", dir="/var/tmp")).resolve()
    try:
        home, workspace = root / "k", root / "w"
        home.mkdir()
        workspace.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=workspace, check=True)
        with Stub() as stub:
            env = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith(("KIMI_", "ANTHROPIC_"))
            }
            env.update(model_env(stub))
            env.update(env_model(stub))  # `kimi -p` run here, not by rlx: its own variables
            env.update(KIMI_CODE_HOME=str(home), KIMI_MODEL_NAME=MODEL)
            runs: list[subprocess.CompletedProcess[str]] = []
            session_id: str | None = None
            for prompt in PROMPTS:
                resume = ["-S", session_id] if session_id else []
                runs.append(
                    subprocess.run(
                        [binary, *resume, "-p", prompt],
                        env=env,
                        cwd=workspace,
                        capture_output=True,
                        text=True,
                        timeout=180,
                    )
                )
                if session_id is None:
                    listed = home / "session_index.jsonl"
                    last = runs[-1]
                    said = (last.returncode, last.stdout[-600:], last.stderr[-900:])
                    assert listed.is_file(), said
                    index = listed.read_text(encoding="utf-8")
                    session_id = json.loads(index.splitlines()[-1])["sessionId"]
            found = list((home / "sessions").glob(f"*/{session_id}"))
            assert len(found) == 1, found
            made = Recorded(home, workspace, found[0], runs, stub)
            record_session(made.session, root, "print")
            yield made
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_the_reader_counts_a_print_sessions_turns_its_subagent_and_its_refused_turn(
    recorded: Recorded,
) -> None:
    """Four ``kimi -p`` turns on one session, read by rlx's reader: each request's tokens once,
    the subagent's with them; the journal names the environment's model ``__kimi_env_model__``
    and the first turn's end shows it is ``k3.1-pro``, under which every later request is
    counted, included in the Kimi plan; the Bash and Agent calls; three turns; the refused
    turn's error, its class and status; the human's four prompts; the opening; the
    context."""
    assert [run.returncode for run in recorded.runs[:3]] == [0, 0, 0], [
        (run.returncode, run.stderr[-400:]) for run in recorded.runs
    ]
    wire = recorded.wire
    assert TRANSCRIPT.related_files(wire) == (recorded.session / "agents/agent-0/wire.jsonl",)
    assert list(TRANSCRIPT.conversations(recorded.home)) == [(recorded.session.name, wire)]
    assert TRANSCRIPT.opening(wire) == (str(recorded.workspace), PROMPTS[0])

    scan = TRANSCRIPT.usage(wire, None)
    by_model = {name: usage.requests for name, usage in scan.delta.models.items()}
    assert by_model == {ENV_MODEL: 2, MODEL: 5}, "the first turn's two, then the rest"
    model = scan.delta.totals()
    requests = model.requests
    assert requests == 7, "five of the main agent's, two of its subagent's"
    assert (model.input, model.cache_read, model.cache_write_5m, model.output) == (
        Stub.INPUT_TOKENS * requests,
        CACHE_READ * requests,
        CACHE_WRITE * requests,
        Stub.OUTPUT_TOKENS * requests,
    )
    assert not model.priced and model.cost_usd == 0
    from aisquare.core import pricing

    assert pricing.included_in_plan(MODEL) == "included in the Kimi plan"
    assert scan.delta.tools == {"Bash": 2, "Agent": 1}
    assert TRANSCRIPT.usage(wire, scan.state).delta.is_empty(), "read twice, counted once"
    turns = TRANSCRIPT.turns(wire, None, lambda stamp: stamp[:10])
    assert [chunk.usage.requests for chunk in turns.turns] == [2, 4, 1]
    assert TRANSCRIPT.context_tokens(wire) == Stub.INPUT_TOKENS + CACHE_READ + CACHE_WRITE

    failed = last_failure(wire)
    assert failed is not None, "the refused turn"
    assert (failed.kind, failed.message, failed.status) == (
        "APIStatusError",
        "native fixture refusal",
        400,
    )
    facts, end = TRANSCRIPT.facts(wire, 0)
    assert [(fact.kind, fact.detail) for fact in facts] == [("p", "text")] * 4
    assert end == wire.stat().st_size
    assert FAKE_KEY.encode() not in wire.read_bytes()


@pytest.fixture
def stub() -> Iterator[Stub]:
    with Stub() as running:
        yield running


def _lines(file: Path) -> int:
    return len(file.read_bytes().splitlines())


def _answer(kit: Kit, pane: str, done: Callable[[], bool], key: str) -> None:
    """``key`` at its dialog, again while it stays up (a key it may drop, #847)."""
    deadline = time.monotonic() + 60
    while not done():
        assert time.monotonic() < deadline, kit.screen(pane)
        kit.srv.run("send-keys", "-t", pane, key)
        time.sleep(2)


def test_a_fleet_kimis_tui_session_reads_as_each_moment_the_remote_classifies(
    stub: Stub, keychain_fake_for_children: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A coder on a task in a slot rlx made, asked before each tool, read at each moment the
    needs scan and ``[accounts] before_limit`` classify: a command waiting on its approval
    (pending, its command the mark), refused with Esc; a question waiting on its answer;
    its words ending in a question; a write approved; an Esc while it works; a command left
    running in the background at a turn's end, then the next turn begun."""
    from aisquare.core import claude_accounts as slots

    utc(monkeypatch)
    with kimi_kit(stub, monkeypatch) as kit:

        def made(home: Any, agent: Any = None) -> int | None:
            return 2 if agent == AGENT and Path(home) == kit.home else None

        monkeypatch.setattr(slots, "managed_slot", made)
        task, _ = team.add_task("native fixture task: record a session", role="coder")
        receipt = fleet.spawn(
            kit.project, "coder", agent=AGENT, permission_mode="workspace:ask", task_id=task.id
        )
        row = receipt.agent
        pane = row.pane_id
        sid = kit.until(lambda: kit.row(row.label).session_id, 120, "its session id", pane)
        kit.until(lambda: kit.state(sid) == "waiting", 120, "idle after the kickoff", pane)
        session = kit.session(sid)
        assert session is not None and session.native_session_id
        wire = dict(TRANSCRIPT.conversations(kit.home)).get(session.native_session_id)
        assert wire is not None, "its journal"
        # Named by its own hooks (#854's blocker 1): what Remote and `metrics ledger` read.
        written = session.transcript_path
        assert written is not None and Path(written).resolve() == wire.resolve(), written
        moments: dict[str, int] = {}

        def tail() -> Any:
            return TRANSCRIPT.tail_facts(wire, wire.stat().st_size, 524_288, datetime.now(UTC))

        def waits(word: str) -> None:
            kit.until(lambda: kit.state(sid) == word, 120, f"{word}", pane)

        # A command asked for: the call pending, a permission's, its command the mark.
        probe = kit.workspace / "refused.txt"
        fleet.tell(kit.project, row.label, f"[[bash touch {probe}]]")
        waits("attention")
        kit.until(lambda: tail().pending, 60, "the command's call", pane)
        moments["permission"] = _lines(wire)
        pending = tail().pending
        assert [(c.name, TRANSCRIPT.call_asks(c)) for c in pending] == [("Bash", "tool")]
        assert TRANSCRIPT.call_mark(pending[0]) == f"touch {probe}"
        kit.srv.run("send-keys", "-t", pane, "Escape")
        waits("waiting")
        moments["refused"] = _lines(wire)
        assert not probe.exists()

        # A question: the call pending, a question's.
        fleet.tell(kit.project, row.label, "[[ask Which way shall we go?]]")
        kit.until(lambda: "Which way shall we go?" in kit.screen(pane), 120, "the question", pane)
        kit.until(lambda: tail().pending, 60, "the question's call", pane)
        moments["question"] = _lines(wire)
        pending = tail().pending
        assert [(call.name, TRANSCRIPT.call_asks(call)) for call in pending] == [
            ("AskUserQuestion", "question")
        ]
        # Remote, off the board session its hooks named: a question card while it is open,
        # and the Transcript tab's page down to it.
        snap = remote_needs.needs_agent_now(kit.project, row.label)
        assert [(item.kind, item.reason) for item in snap.items] == [
            ("question", f"{row.label} asks you a question")
        ], snap.items
        assert "Which way shall we go?" in (snap.items[0].excerpt or "")
        page = live_transcript(row.label, kit.project.id, 200, None, 60)
        shown = page["lines"]
        assert isinstance(shown, list)
        assert any("Which way shall we go?" in str(line) for line in shown), shown
        _answer(kit, pane, lambda: not tail().pending, "1")  # its first option, chosen
        waits("waiting")
        moments["question_answered"] = _lines(wire)
        assert any("Yes" in "".join(turn.tool_results) for turn in kit.turns()), "its answer"

        # Its words, ending in a question.
        fleet.tell(kit.project, row.label, "[[say Shall I go on?]]")
        kit.until(lambda: "Shall I go on?" in (tail().last_text or ""), 120, "its words", pane)
        waits("waiting")
        moments["asked"] = _lines(wire)
        assert tail().newest == "assistant_text"

        # A write, approved: an edit.
        target = kit.workspace / "kimi-edit.txt"
        fleet.tell(
            kit.project,
            row.label,
            f'[[call Write {{"path": "{target}", "content": "native fixture"}}]]',
        )
        waits("attention")
        _answer(kit, pane, lambda: kit.state(sid) != "attention", "1")  # Approve once
        kit.until(target.exists, 60, "the write", pane)
        waits("waiting")
        moments["edited"] = _lines(wire)

        # An Esc while it works: the turn cancelled.
        fleet.tell(kit.project, row.label, "[[hold]]")
        kit.until(stub.holding.is_set, 120, "the held turn", pane)
        kit.srv.run("send-keys", "-t", pane, "Escape")
        waits("waiting")
        stub.release()
        moments["interrupted"] = _lines(wire)
        assert tail().newest == "interrupted" and not tail().pending

        # A command left running in the background at the turn's end; then a turn begun.
        background = (
            '[[call Bash {"command": "sleep 120", "run_in_background": true, '
            '"description": "native fixture"}]]'
        )
        fleet.tell(kit.project, row.label, background)
        waits("attention")
        _answer(kit, pane, lambda: kit.state(sid) != "attention", "Enter")  # its first option
        kit.until(lambda: DONE in kit.screen(pane), 120, "its answer", pane)
        waits("waiting")
        moments["background"] = _lines(wire)
        running = TRANSCRIPT.background_work(wire, None)
        assert len(running) == 1, running
        size = wire.stat().st_size
        assert TRANSCRIPT.activity_since(wire, size) is False
        fleet.tell(kit.project, row.label, "[[say next]]")
        kit.until(lambda: TRANSCRIPT.activity_since(wire, size), 120, "the next turn", pane)
        waits("waiting")
        moments["begun"] = _lines(wire)

        facts, _ = TRANSCRIPT.facts(wire, 0)
        kinds = [(fact.kind, fact.detail) for fact in facts]
        assert ("e", str(target)) in kinds, kinds
        assert ("i", "") in kinds and ("d", "") in kinds, kinds
        assert FAKE_KEY.encode() not in wire.read_bytes()
        fleet.stop(kit.project, row.label)
        kit.until(
            lambda: (s := kit.session(sid)) is not None and s.ended_at is not None,
            60,
            "its SessionEnd",
            pane,
        )
        saved = record_session(wire.parent.parent.parent, kit.home.parent, "tui")
        if saved is not None:
            (saved / "moments.json").write_text(json.dumps(moments, indent=1) + "\n")
