"""Kimi Code CLI's transcript reader on its recorded journals (KB2, #111): where a session's
journal is, its tokens with its subagent's, what each name of a model stood for, its dialogs,
pages, facts, ledger and failure, its prices and the models it claims.

The journals are Kimi Code 2.9.0's own, recorded by ``tests/test_kimi_native_wire.py``
(``tests/fixtures/kimi_wire/``: ``print/``, four ``kimi -p`` turns and a subagent; ``tui/``,
a fleet coder's TUI session, ``moments.json`` its line count at each moment).
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import pricing
from aisquare.core.agent_adapters import get_adapter, kimi_transcript, kimi_usage, model_owner
from aisquare.core.agent_adapters.kimi import PRICE_TABLE
from aisquare.core.agent_adapters.kimi_transcript import TRANSCRIPT, last_failure
from aisquare.core.agent_adapters.transcripts import YOU, TranscriptTail, speaker_line
from aisquare.core.usage import Usage

FIXTURES = Path(__file__).parent / "fixtures" / "kimi_wire"
SESSION = "session_0123abcd-0000-4000-8000-00000000beef"
ENV_MODEL = "__kimi_env_model__"
MOMENTS: dict[str, int] = json.loads((FIXTURES / "tui" / "moments.json").read_text("utf-8"))


def _home(tmp_path: Path, recorded: str = "print") -> tuple[Path, Path]:
    """A Kimi home holding the recorded session ``recorded`` as Kimi lays one out, and its
    main journal."""
    home = tmp_path / "kimi-home"
    session = home / "sessions" / "wd_w_0123456789ab" / SESSION
    shutil.copytree(FIXTURES / recorded, session, ignore=shutil.ignore_patterns("moments.json"))
    return home, session / "agents" / "main" / "wire.jsonl"


def _lines(recorded: str, agent: str = "main") -> list[str]:
    path = FIXTURES / recorded / "agents" / agent / "wire.jsonl"
    return path.read_text(encoding="utf-8").splitlines()


def _cut(tmp_path: Path, count: int, recorded: str = "tui") -> Path:
    """The main journal as it stood after its first ``count`` lines."""
    path = tmp_path / "session.jsonl"
    path.write_text("".join(line + "\n" for line in _lines(recorded)[:count]), encoding="utf-8")
    return path


def _tail(path: Path) -> TranscriptTail:
    return TRANSCRIPT.tail_facts(path, path.stat().st_size, 524_288, datetime.now(UTC))


# --- where a session's journal is ---------------------------------------------------------------


def test_a_homes_sessions_are_its_main_journals_each_by_its_id(tmp_path: Path) -> None:
    """``conversations``: each session's main journal by the session's id, which a hook's
    missing ``transcript_path`` is found by (``services.agent_events``), and only a folder
    named as Kimi names a session; its subagent's journal is the session's
    (``related_files``), no conversation of its own."""
    home, wire = _home(tmp_path)
    assert list(TRANSCRIPT.conversations(home)) == [(SESSION, wire)]
    # Each a name Windows takes too (no ``*``): a glob's class, an empty id, words.
    for named in ("..", "session_[0f]", "session_", "not-a-session", "session_xyz"):
        stray = home / "sessions" / "wd_w_0123456789ab" / named / "agents" / "main"
        stray.mkdir(parents=True, exist_ok=True)
        (stray / "wire.jsonl").write_text("{}\n", encoding="utf-8")
    assert list(TRANSCRIPT.conversations(home)) == [(SESSION, wire)]
    assert list(TRANSCRIPT.conversations(tmp_path / "no-home")) == []
    subagent = wire.parent.parent / "agent-0" / "wire.jsonl"
    assert TRANSCRIPT.related_files(wire) == (subagent,)
    assert TRANSCRIPT.related_files(subagent) == ()
    assert TRANSCRIPT.parent_session(subagent) is None
    assert get_adapter("kimi").transcript_reader is TRANSCRIPT


def test_the_opening_is_the_sessions_folder_and_the_first_prompt_typed(tmp_path: Path) -> None:
    _, wire = _home(tmp_path)
    assert TRANSCRIPT.opening(wire) == (
        "/var/tmp/asq-kimi-fixture/w",
        "first [[bash echo kimi-wire-ok]]",
    )
    alone = _cut(tmp_path, 12, "print")  # no state.json beside it: the head's disclosure
    assert TRANSCRIPT.opening(alone)[0] == "/var/tmp/asq-kimi-fixture/w"


# --- tokens ----------------------------------------------------------------------------------


def test_a_sessions_tokens_are_its_journals_and_its_subagents_each_counted_once(
    tmp_path: Path,
) -> None:
    """Seven requests: five of the main agent's, two of its subagent's journal beside it. The
    first turn's two are counted under the name the journal gives the environment's model,
    every later one under ``k3.1-pro``, the model the first turn's end showed it to be;
    included in the Kimi plan, never priced. A second scan adds nothing."""
    _, wire = _home(tmp_path)
    scan = TRANSCRIPT.usage(wire, None)
    by_model = {name: usage.requests for name, usage in scan.delta.models.items()}
    assert by_model == {ENV_MODEL: 2, "k3.1-pro": 5}
    whole = scan.delta.totals()
    assert (whole.input, whole.cache_read, whole.cache_write_5m, whole.output) == (
        8400,
        2100,
        280,
        210,
    )
    assert not whole.priced and whole.cost_usd == 0
    assert scan.delta.tools == {"Bash": 2, "Agent": 1}
    assert TRANSCRIPT.usage(wire, scan.state).delta.is_empty()
    turns = TRANSCRIPT.turns(wire, None, lambda stamp: stamp[:10])
    assert [chunk.usage.requests for chunk in turns.turns] == [2, 4, 1]


def _written_by(lines: list[str], moment: int) -> list[str]:
    """The journal's lines written by ``moment`` (epoch ms): the longest prefix no later."""
    kept: list[str] = []
    for line in lines:
        record = json.loads(line)
        if record.get("time", record.get("created_at", 0)) > moment:
            break
        kept.append(line)
    return kept


def test_what_a_name_stood_for_is_the_same_however_the_reads_are_cut(tmp_path: Path) -> None:
    """A Stop's scan ends before its turn's end is written: a name is read as the model a turn
    already read showed it to be, never one ahead, so a scan at any moment of the session (both
    journals as they stood then) and one after it add up to one scan of the whole."""
    _, wire = _home(tmp_path)
    sub = wire.parent.parent / "agent-0" / "wire.jsonl"
    main_lines, sub_lines = _lines("print"), _lines("print", "agent-0")
    expected = TRANSCRIPT.usage(wire, None).delta.to_dict()
    moments = sorted({json.loads(line).get("time", 0) for line in (*main_lines, *sub_lines)} - {0})
    assert len(moments) > 50
    for moment in moments:
        wire.write_text("".join(x + "\n" for x in _written_by(main_lines, moment)), "utf-8")
        sub.write_text("".join(x + "\n" for x in _written_by(sub_lines, moment)), "utf-8")
        first = TRANSCRIPT.usage(wire, None)
        wire.write_text("".join(x + "\n" for x in main_lines), encoding="utf-8")
        sub.write_text("".join(x + "\n" for x in sub_lines), encoding="utf-8")
        total = Usage()
        total.add(first.delta)
        total.add(TRANSCRIPT.usage(wire, first.state).delta)
        assert total.to_dict() == expected, moment


def test_a_login_alias_is_priced_as_its_kimi_model_and_a_foreign_one_stays_unpriced() -> None:
    """``kimi-code/k3.1-pro`` (what ``kimi login`` names a model) is ``k3.1-pro`` to the
    table, whose cost reads ``included in the Kimi plan``; Kimi Code's table prices nothing,
    and a model of another provider configured in it is plain unpriced."""
    assert PRICE_TABLE.canonical("kimi-code/K3.1-Pro[1m]") == "k3.1-pro"
    assert PRICE_TABLE.included_note("kimi-code/k3.1-pro") == "included in the Kimi plan"
    assert pricing.included_in_plan("k3.1-pro") == "included in the Kimi plan"
    assert PRICE_TABLE.included_note("native-fixture") is None
    assert PRICE_TABLE.cost_usd("k3.1-pro", pricing.RequestTokens(input=1)) is None


def test_kimi_models_are_kimis_by_the_one_predicate_and_no_other_agents_are() -> None:
    """``claims_model`` is ``claude_kimi.is_kimi_model``. Claude Code claims a Kimi model too
    (it runs one on a Kimi-backed slot), so ``model_owner`` names neither and the Kimi rung
    places it (decision 105, ``test_a_kimi_model_stays_on_a_kimi_capable_agent.py``); Claude
    Code's and Codex's own models keep their owners."""
    kimi = get_adapter("kimi")
    for model in ("k3.1-pro", "kimi-code/k3.1-pro", "k3.1-pro[1m]", "kimi-for-coding"):
        assert kimi.claims_model(model) and model_owner(model) is None, model
    for model in ("claude-opus-5-5", "opus", "gpt-6.1-sol", "", "native-fixture"):
        assert not kimi.claims_model(model), model
    assert model_owner("claude-opus-5-5") == "claude-code"


def test_the_ledger_and_the_context_read_the_main_journals_requests(tmp_path: Path) -> None:
    _, wire = _home(tmp_path)
    row = TRANSCRIPT.ledger(wire, since=None, until=None)
    assert (row.requests, row.input_fresh, row.input_cache_read, row.input_cache_write) == (
        5,
        6000,
        1500,
        200,
    )
    assert row.baseline == row.latest_context == 1540 and row.tool_calls == {"Agent": 1, "Bash": 1}
    assert TRANSCRIPT.context_tokens(wire) == 1540
    late = datetime(2100, 1, 1, tzinfo=UTC)
    assert TRANSCRIPT.ledger(wire, since=late, until=None).requests == 0
    assert TRANSCRIPT.compacted_since(wire, datetime(2000, 1, 1, tzinfo=UTC)) is False
    stamp = int(datetime.now(UTC).timestamp() * 1000)
    compaction = {"type": "context.apply_compaction", "agentId": "main", "time": stamp}
    with wire.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(compaction) + "\n")
    assert TRANSCRIPT.compacted_since(wire, datetime.now(UTC) - timedelta(minutes=1)) is True
    assert TRANSCRIPT.ledger(wire, since=None, until=None).compactions == 1


# --- a turn's failure (coder-kimi-fleet's limit fallback) -------------------------------------


def test_the_newest_turns_failure_is_its_error_class_message_and_status(tmp_path: Path) -> None:
    _, wire = _home(tmp_path)
    failed = last_failure(wire)
    assert failed is not None
    assert (failed.kind, failed.message, failed.status) == (
        "APIStatusError",
        "native fixture refusal",
        400,
    )
    assert failed.at is not None and failed.at.tzinfo is not None
    assert last_failure(_cut(tmp_path, len(_lines("tui")))) is None, "its newest turn completed"
    quota = {
        "type": "turn.ended",
        "agentId": "main",
        "turnId": 9,
        "reason": "failed",
        "error": {"name": "APIProviderQuotaExhaustedError", "message": "quota", "details": {}},
        "time": 1796460600000,
    }
    with wire.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(quota) + "\n")
    found = last_failure(wire)
    assert found is not None and (found.kind, found.status) == (
        "APIProviderQuotaExhaustedError",
        None,
    )
    assert last_failure(tmp_path / "gone.jsonl") is None


# --- Remote: the tail, the dialogs, the page -----------------------------------------------------


def test_a_dialog_is_pending_from_its_request_until_it_is_answered(tmp_path: Path) -> None:
    """Kimi Code writes a call that waits on the human as an ``interaction.request``, before
    the call itself: the approval's command, the question's words; answered, nothing
    waits."""
    permission = _tail(_cut(tmp_path, MOMENTS["permission"]))
    [call] = permission.pending
    assert (permission.newest, call.name, TRANSCRIPT.call_asks(call)) == (
        "assistant_tool",
        "Bash",
        "tool",
    )
    assert TRANSCRIPT.call_mark(call) == "touch /var/tmp/asq-kimi-fixture/w/refused.txt"
    assert call.summary == "Bash(touch /var/tmp/asq-kimi-fixture/w/refused.txt)"
    question = _tail(_cut(tmp_path, MOMENTS["question"]))
    [asked] = question.pending
    assert (asked.name, TRANSCRIPT.call_asks(asked)) == ("AskUserQuestion", "question")
    assert TRANSCRIPT.call_mark(asked) == "Which way shall we go?"
    for answered in ("refused", "question_answered", "edited", "background"):
        tail = _tail(_cut(tmp_path, MOMENTS[answered]))
        assert tail.pending == () and tail.newest == "assistant_text", answered
    assert _tail(_cut(tmp_path, MOMENTS["interrupted"])).newest == "interrupted"


def test_the_quick_answers_are_kimi_codes_own_keys() -> None:
    """Its approval's ``1. Approve once`` and ``2. Approve for this session``, Esc to reject;
    a question's options by digit, then Esc (measured: a ``1`` approved and answered)."""
    permission = TRANSCRIPT.answer_keys("permission")
    assert [(key.label, key.keys) for key in permission] == [
        ("1", ("1",)),
        ("2", ("2",)),
        ("No", ("Escape",)),
    ]
    question = TRANSCRIPT.answer_keys("question", 2)
    assert [key.keys for key in question] == [("1",), ("2",), ("Escape",)]
    assert TRANSCRIPT.answer_keys("plan") == ()


def test_a_failed_turn_ends_on_its_error_as_the_agents_last_words(tmp_path: Path) -> None:
    _, wire = _home(tmp_path)
    tail = _tail(wire)
    assert tail.newest == "assistant_text" and tail.pending == ()
    assert tail.last_text == "APIStatusError: native fixture refusal"
    from aisquare.services import transcript

    page = "\n".join(transcript.read_page(wire, agent="kimi", width=100, limit=400).lines)
    assert "failed: native fixture refusal" in page
    [sub] = [json.loads(line) for line in _lines("print", "agent-0") if '"turn.prompt"' in line]
    assert sub["agentId"] != "main" and TRANSCRIPT.page_lines(sub, 100) == [], "the subagent's"


def test_the_page_shows_the_human_the_agent_its_calls_its_dialogs_and_its_stops(
    tmp_path: Path,
) -> None:
    from aisquare.services import transcript

    path = _cut(tmp_path, len(_lines("tui")))
    lines = transcript.read_page(path, agent="kimi", width=100, limit=400).lines
    text = "\n".join(lines)
    assert YOU in lines and speaker_line("kimi") in lines
    assert "asks: Running: touch /var/tmp/asq-kimi-fixture/w/refused.txt" in text
    assert "? Fixture: Which way shall we go?" in text and "1. Yes — go on" in text
    assert "Write(/var/tmp/asq-kimi-fixture/w/kimi-edit.txt)" in text
    assert "interrupted" in text and "native fixture heard you: Shall I go on?" in text
    assert "<aisquare-team" not in text, "Kimi's own context is no conversation"
    assert text.count("? Fixture: Which way shall we go?") == 1, "the question once, asked"


def test_the_reply_since_the_newest_prompt_is_the_agents_words(tmp_path: Path) -> None:
    path = _cut(tmp_path, MOMENTS["asked"])
    assert TRANSCRIPT.reply_since(path, None) == "native fixture heard you: Shall I go on?"
    assert TRANSCRIPT.reply_since(path, datetime(2100, 1, 1, tzinfo=UTC)) is None
    prompt_only = _cut(tmp_path, MOMENTS["asked"] - 9)
    assert TRANSCRIPT.reply_since(prompt_only, None) is None, "nothing of the agent's yet"


# --- who steered, and a turn's end ---------------------------------------------------------------


def test_the_facts_are_the_humans_prompts_its_refusal_edit_and_esc(tmp_path: Path) -> None:
    path = _cut(tmp_path, len(_lines("tui")))
    facts, end = TRANSCRIPT.facts(path, 0)
    kinds = [(fact.kind, fact.detail) for fact in facts]
    assert kinds.count(("p", "text")) == 8
    assert [kind for kind in kinds if kind[0] != "p"] == [
        ("d", ""),
        ("e", "/var/tmp/asq-kimi-fixture/w/kimi-edit.txt"),
        ("i", ""),
    ]
    assert end == path.stat().st_size
    whole = path.read_bytes()
    path.write_bytes(whole[:-1])  # its last line still being written
    partial, reached = TRANSCRIPT.facts(path, 0)
    assert reached == whole.rfind(b"\n", 0, len(whole) - 1) + 1 and partial == facts[: len(partial)]
    assert TRANSCRIPT.facts(tmp_path / "gone.jsonl", 7) == ([], 7)
    sub = tmp_path / "agent-0.jsonl"
    sub.write_text("".join(x + "\n" for x in _lines("print", "agent-0")), encoding="utf-8")
    assert TRANSCRIPT.facts(sub, 0)[0] == [], "a subagent's prompt is no human's"


def test_a_background_command_runs_until_its_task_ends(tmp_path: Path) -> None:
    running = _cut(tmp_path, MOMENTS["background"])
    assert TRANSCRIPT.background_work(running, None) == ["bash-yjvaoo7o"]
    size = running.stat().st_size
    assert TRANSCRIPT.activity_since(running, size) is False
    begun = _cut(tmp_path, MOMENTS["begun"])
    assert TRANSCRIPT.activity_since(begun, size) is True
    ended = _cut(tmp_path, len(_lines("tui")))
    assert TRANSCRIPT.background_work(ended, None) == []
    with pytest.raises(OSError):
        TRANSCRIPT.background_work(tmp_path / "gone.jsonl", None)


def test_every_record_gets_a_timestamp_from_its_time_and_the_reader_never_raises() -> None:
    record = kimi_transcript.parse(b'{"type":"x","time":1796460554517}')
    assert record == {"type": "x", "time": 1796460554517, "timestamp": "2026-12-05T08:49:14.517Z"}
    assert kimi_transcript.parse(b'{"type":"x","time":true}') == {"type": "x", "time": True}
    assert kimi_transcript.parse(b"[1]") is None and kimi_transcript.parse(b"{") is None
    assert kimi_usage.record_tokens({"type": "usage.record", "usage": "x"}) is None


# --- shapes the recordings do not hold, in Kimi Code's records -----------------------------------


class Journal:
    """A main journal written a record at a time, each stamped a second after the last."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.time = 1796460554000
        path.write_text('{"type":"metadata","protocol_version":"1.5"}\n', encoding="utf-8")

    def add(self, kind: str, *, agent: str = "main", **fields: object) -> None:
        self.time += 1000
        record = {"type": kind, "agentId": agent, **fields, "time": self.time}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, separators=(",", ":")) + "\n")  # as Kimi does

    def event(self, kind: str, **fields: object) -> None:
        self.add("context.append_loop_event", event={"type": kind, **fields})

    def prompt(self, text: str, origin: object = None) -> None:
        self.add(
            "turn.prompt",
            input=[{"type": "text", "text": text}],
            origin=origin if origin is not None else {"kind": "user"},
        )

    def request(self, model: str = "kimi-code/k3.1-pro", **usage: int) -> None:
        tokens = {"inputOther": 100, "output": 5, "inputCacheRead": 0, "inputCacheCreation": 0}
        self.add("usage.record", model=model, usage={**tokens, **usage}, usageScope="turn")


def test_a_running_call_is_pending_until_its_result_even_one_too_long_to_parse(
    tmp_path: Path,
) -> None:
    """A call that runs with no dialog (Ask When Needed) is written as it starts: pending
    until its result, which a line past ``MAX_LINE`` still answers by its id (and the usage
    scan, which reads it whole, counts). A call given only as ``argsRaw`` reads the same."""
    from aisquare.core.agent_adapters.transcripts import MAX_LINE

    journal = Journal(tmp_path / "session.jsonl")
    journal.prompt("run the suite")
    journal.event("step.begin", stepUuid="s1")
    journal.request()
    journal.event("tool.call", toolCallId="t1", name="Bash", args={"command": "sleep 600"})
    journal.event("tool.call", toolCallId="t2", name="Read", argsRaw='{"path": "/w/a/b.txt"}')
    [running, reading] = _tail(journal.path).pending
    assert TRANSCRIPT.call_mark(running) == "sleep 600" and TRANSCRIPT.call_mark(reading) == "b.txt"
    assert _tail(journal.path).newest == "assistant_tool"
    journal.event("tool.result", toolCallId="t1", result={"output": "x" * (MAX_LINE + 10)})
    journal.event("tool.result", toolCallId="t2", result={"output": "fine"})
    tail = _tail(journal.path)
    assert tail.pending == () and tail.newest == "tool_result"
    assert kimi_usage.usage(journal.path, None).delta.tool_result_chars == MAX_LINE + 10 + 4


def test_thinking_a_compaction_and_a_blocked_turn_are_no_words(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "session.jsonl")
    journal.prompt("think")
    journal.event("step.begin", stepUuid="s1")
    journal.event("content.part", stepUuid="s1", part={"type": "text", "text": "said"})
    journal.event("content.part", stepUuid="s1", part={"type": "think", "think": "hmm"})
    journal.add("turn.ended", turnId=0, reason="blocked")
    journal.add("context.apply_compaction", count=3)
    tail = _tail(journal.path)
    assert (tail.newest, tail.under_own, tail.last_text) == ("own", "assistant_text", "said")
    page = [
        line
        for _, record in TRANSCRIPT.records(
            (0, raw) for raw in journal.path.read_bytes().splitlines()
        )
        if record is not None
        for line in TRANSCRIPT.page_lines(record, 60)
    ]
    assert "hmm" not in "".join(page) and "conversation compacted" in "".join(page)
    assert TRANSCRIPT.compacted_since(journal.path, datetime(2000, 1, 1, tzinfo=UTC))
    assert TRANSCRIPT.tail_facts(tmp_path / "session.jsonl", 0, 1, datetime.now(UTC)).empty


def test_a_stop_hooks_block_continues_and_the_fleets_nudge_is_a_wake(tmp_path: Path) -> None:
    """A Stop hook's block is a turn of Kimi's own (``system_trigger`` ``stop_hook``), its copy
    in the context beside it: one continuation, no prompt. A scheduled job's turn is a
    ``notice``, a slash command a person typed a ``command``, a skill the model chose none.
    The fleet's nudge typed is a ``wake``; the ledger opens a wake's window at its marker."""
    from aisquare.core import ledger, prompt_origin

    journal = Journal(tmp_path / "session.jsonl")
    journal.prompt(prompt_origin.WAKE_TEXT)
    reason = {"kind": "system_trigger", "name": "stop_hook"}
    journal.prompt("go on", origin=reason)  # queued by its `loop.notify`: a turn of its own
    journal.add(
        "context.append_message",
        message={"role": "user", "content": [{"type": "text", "text": "go on"}], "origin": reason},
    )
    journal.prompt("<notification>cron</notification>", origin={"kind": "cron_job"})
    journal.prompt("/review", origin={"kind": "skill_activation", "trigger": "user-slash"})
    journal.prompt("/plugin x", origin={"kind": "plugin_command"})
    journal.prompt("a skill it chose", origin={"kind": "skill_activation", "trigger": "model"})
    journal.prompt(f"{ledger.WAKE_MARKER}: read it")
    facts, _ = TRANSCRIPT.facts(journal.path, 0)
    assert [(fact.kind, fact.detail) for fact in facts] == [
        ("p", "wake"),
        ("c", ""),
        ("p", "notice"),
        ("p", "command"),
        ("p", "command"),
        ("p", "text"),
    ]
    assert TRANSCRIPT.ledger(journal.path, since=None, until=None).wakes == 1


def test_lookups_and_aisquares_context_are_counted_where_they_reach_the_model(
    tmp_path: Path,
) -> None:
    journal = Journal(tmp_path / "session.jsonl")
    journal.prompt("<aisquare-context>typed</aisquare-context>")
    context = "<aisquare-team>the team</aisquare-team>"
    journal.add(
        "context.append_message",
        message={
            "role": "user",
            "content": [{"type": "text", "text": context}],
            "origin": {"kind": "injection", "variant": "hook"},
        },
    )
    journal.request()
    journal.event("tool.call", toolCallId="m1", name="mcp__aisquare__task_list", args={})
    journal.event("tool.call", toolCallId="b1", name="Bash", args={"command": "aisquare repo map"})
    found = kimi_usage.usage(journal.path, None).delta
    assert found.lookup_calls == 2 and found.injected_chars == len(context)
    assert found.aisquare_traces == [
        "aisquare context in a user message",
        "aisquare context in a message of Kimi Code's own",
        "aisquare MCP tool called: mcp__aisquare__task_list",
    ]
    assert {name: usage.requests for name, usage in found.models.items()} == {"k3.1-pro": 1}


def test_what_a_turn_says_and_what_runs_are_read_off_any_shape_it_may_take(
    tmp_path: Path,
) -> None:
    """A turn's model from its last step where it names no reply; a task older than the
    process asked about is not its; a rewritten journal, or a line too long to read after the
    offset, has begun a turn; a folder that is no session's is no conversation; a subagent's
    call and a plan by what they wait for."""
    from aisquare.core.agent_adapters.transcripts import MAX_LINE, PendingTool

    steps = [{"role": "step", "model": "k3"}, {"role": "subagent", "model": "x"}]
    assert kimi_usage.replied_model({"modelSteps": steps}) == "k3"
    assert kimi_usage.replied_model({"modelSteps": "none"}) is None
    journal = Journal(tmp_path / "session.jsonl")
    journal.add("task.started", info={"taskId": "bash-old"})
    journal.add("task.started", info={"taskId": ""})
    after = datetime.now(UTC)
    assert TRANSCRIPT.background_work(journal.path, None) == ["bash-old"]
    assert TRANSCRIPT.background_work(journal.path, after) == []
    size = journal.path.stat().st_size
    assert TRANSCRIPT.activity_since(journal.path, size + 1) is True
    with journal.path.open("ab") as handle:
        handle.write(b'{"type":"x","pad":"' + b"y" * MAX_LINE + b'"}\n')
    assert TRANSCRIPT.activity_since(journal.path, size) is True
    home = tmp_path / "home"
    (home / "sessions" / "wd_x" / "not-a-session" / "agents" / "main").mkdir(parents=True)
    (home / "sessions" / "wd_x" / "not-a-session" / "agents" / "main" / "wire.jsonl").touch()
    assert list(TRANSCRIPT.conversations(home)) == []

    def call(name: str, **given: object) -> PendingTool:
        return PendingTool("t", name, name, given, None)

    assert TRANSCRIPT.call_asks(call("Agent")) == "subagent"
    assert TRANSCRIPT.call_asks(call("ExitPlanMode", plan="do it")) == "plan"
    assert TRANSCRIPT.call_asks(call("ExitPlanMode")) == "tool"
    assert TRANSCRIPT.call_mark(call("TodoList")) is None
    assert TRANSCRIPT.held_open(["kimi"]) is None and TRANSCRIPT.server_note(["kimi"]) == ""
    assert kimi_transcript.iso_time(10**20) is None and kimi_transcript.iso_time("1") is None


def test_a_background_subagent_runs_until_it_ends_and_a_foreground_one_never_counts(
    tmp_path: Path,
) -> None:
    """``background_work``: a subagent run in the background is work an ``/exit`` would end,
    by its task's id, until it completes, fails or is cancelled; one in the foreground ends
    within its turn."""
    journal = Journal(tmp_path / "session.jsonl")
    spawned = {"subagentName": "coder", "parentAgentId": "main"}
    journal.add("subagent.spawned", subagentId="agent-0", runInBackground=False, **spawned)
    journal.add(
        "subagent.spawned",
        subagentId="agent-1",
        runInBackground=True,
        taskId="agent-vvbu3pvt",
        **spawned,
    )
    journal.add("subagent.spawned", subagentId="agent-2", runInBackground=True, **spawned)
    assert TRANSCRIPT.background_work(journal.path, None) == ["agent-vvbu3pvt", "agent:agent-2"]
    journal.add("subagent.completed", subagentId="agent-1")
    journal.add("subagent.cancelled", subagentId="agent-2")
    assert TRANSCRIPT.background_work(journal.path, None) == []


DRAFT = FIXTURES / "fleet-draft-wire.jsonl"
"""coder-kimi-fleet's recording of a fleet coder's TUI session on Kimi Code 2.9.0 (their
draft, ``81c490b``; its time zone scrubbed to UTC): an approval refused, a question, an Esc,
a Write, a subagent, a background command stopped by ``TaskStop`` and its news, ``/compact``,
and a monthly quota's 429."""


def test_a_second_recording_reads_its_quota_its_compaction_and_its_tasks_news(
    tmp_path: Path,
) -> None:
    lines = DRAFT.read_text(encoding="utf-8").splitlines()
    path = tmp_path / "session.jsonl"
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    failed = last_failure(path)
    assert failed is not None and (failed.kind, failed.status) == (
        "APIProviderQuotaExhaustedError",
        429,
    )
    assert "monthly usage limit" in failed.message
    tail = _tail(path)
    assert tail.newest == "assistant_text" and tail.last_text is not None
    assert tail.last_text.startswith("APIProviderQuotaExhaustedError: You've reached")
    facts, _ = TRANSCRIPT.facts(path, 0)
    kinds = [(fact.kind, fact.detail) for fact in facts]
    assert kinds.count(("p", "text")) == 10 and kinds.count(("p", "notice")) == 1
    assert [kind for kind in kinds if kind[0] != "p"] == [("d", ""), ("i", ""), ("e", "hello.txt")]
    assert TRANSCRIPT.compacted_since(path, datetime(2000, 1, 1, tzinfo=UTC))
    row = TRANSCRIPT.ledger(path, since=None, until=None)
    assert (row.requests, row.compactions) == (15, 1)
    scan = TRANSCRIPT.usage(path, None).delta
    assert sum(usage.requests for usage in scan.models.values()) == 15
    assert scan.tools == {"Bash": 2, "AskUserQuestion": 1, "Write": 1, "Agent": 1, "TaskStop": 1}
    # The background command: running at its turn's end (line 136), ended by TaskStop (149).
    path.write_text("".join(line + "\n" for line in lines[:136]), encoding="utf-8")
    assert TRANSCRIPT.background_work(path, None) == ["bash-ypkwz6ai"]
    path.write_text("".join(line + "\n" for line in lines[:149]), encoding="utf-8")
    assert TRANSCRIPT.background_work(path, None) == []
