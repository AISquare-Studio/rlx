"""opencode's reader on the journals rlx's plugin wrote (``tests/fixtures/opencode/2.7.0/
journals/``, by ``tests/capture_opencode.py``), beyond the shared contract
(``tests/test_adapter_contract.py``): its sums against opencode's own, a session across two
processes, the page, a hand-over's questions, and lines no recording has."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter, opencode_transcript, opencode_usage
from aisquare.core.agent_adapters.opencode_transcript import OpencodeTranscript
from aisquare.core.agent_adapters.transcripts import YOU, Prompted, TranscriptTail, speaker_line
from aisquare.core.agent_adapters.types import AnswerKey
from aisquare.core.ledger import WAKE_MARKER
from aisquare.services import metrics, transcript

RECORDED = Path(__file__).parent / "fixtures" / "opencode" / "2.7.0"
JOURNALS = sorted((RECORDED / "journals").glob("*/*.jsonl"))
READER = OpencodeTranscript()
MODEL = "stand/native-fixture"
T0 = datetime(2026, 12, 30, 6, 0, tzinfo=UTC)


def _journal(case: str) -> Path:
    return RECORDED / "journals" / case / f"ses_{case}.jsonl"


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _write(path: Path, *records: Mapping[str, Any]) -> Path:
    """A journal of ``records``, a second apart from :data:`T0`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        json.dumps(
            {"timestamp": (T0 + timedelta(seconds=at)).isoformat(), **record},
            separators=(",", ":"),  # as JSON.stringify writes them
        )
        for at, record in enumerate(records)
    ]
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def _open(cwd: Path | str = "/work/repo", **more: Any) -> dict[str, Any]:
    return {"type": "open", "v": 1, "cwd": str(cwd), "pid": 1, "opencode": "2.7.0", **more}


def _step(ident: str, into: int = 1200, out: int = 30, **more: Any) -> dict[str, Any]:
    tokens = {"input": into, "output": out, "reasoning": 0, "cache_read": 0, "cache_write": 0}
    return {"type": "step", "id": ident, "model": MODEL, "tokens": tokens, "cost": 0.0015, **more}


def _tail(path: Path) -> TranscriptTail:
    tail = transcript.read_transcript_tail(path, agent="opencode")
    assert tail is not None
    return tail


def _page(path: Path) -> list[str]:
    lines = transcript.read_page(path, agent="opencode", width=70).lines
    return [_plain(line) for line in lines if line]


def _plain(line: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", line)


# --- what a session cost ------------------------------------------------------------------------


def _told(case: str) -> dict[str, tuple[int, int, float]]:
    """What opencode itself last said each session of ``case`` came to."""
    told: dict[str, tuple[int, int, float]] = {}
    for line in (RECORDED / "events" / f"{case}.jsonl").read_text("utf-8").splitlines():
        event = json.loads(line)["data"]
        if event.get("type") == "session.usage.updated":
            said = event["data"]
            tokens = said["tokens"]
            told[said["sessionID"]] = (tokens["input"], tokens["output"], said["cost"])
    return told


@pytest.mark.parametrize("case", ["asking", "talking", "failing", "steered", "working"])
def test_a_sessions_requests_come_to_opencodes_own_sum(case: str) -> None:
    """Its steps, its title and its summaries: opencode's sum has them all, and no figure of the
    journal's was read twice. The one that came back is held to what it had come to by then."""
    told = _told(case)
    if case == "working":
        told |= _told("again")
    assert told
    for session, (into, out, cost) in told.items():
        scan = READER.usage(RECORDED / "journals" / case / f"{session}.jsonl", None)
        spent = scan.delta.models[MODEL]
        assert (spent.input, spent.output) == (into, out), session
        assert spent.cost_usd == pytest.approx(cost), session


def test_every_kind_of_token_is_counted_once_where_it_is_billed(tmp_path: Path) -> None:
    tokens = {"input": 100, "output": 20, "reasoning": 7, "cache_read": 5000, "cache_write": 300}
    file = _write(tmp_path / "s.jsonl", _open(), {**_step("m1"), "tokens": tokens, "cost": 0.02})
    spent = READER.usage(file, None).delta.models[MODEL].as_dict()
    assert (spent["input"], spent["output"]) == (100, 27), "reasoning is paid as output"
    assert (spent["cache_read"], spent["cache_write_5m"]) == (5000, 300)
    assert spent["cost_usd"] == pytest.approx(0.02), "opencode's figure, not a list's"
    assert READER.context_tokens(file) == 5400


def test_a_step_written_twice_is_one_request(tmp_path: Path) -> None:
    file = _write(tmp_path / "s.jsonl", _open(), _step("m1"), _step("m1"), _step("m2"))
    spent = READER.usage(file, None).delta.models[MODEL]
    assert (spent.requests, spent.input) == (2, 2400)


def test_a_request_without_a_price_is_counted_and_unpriced(tmp_path: Path) -> None:
    """A free model, one of a plan, or one opencode's catalog has no price for."""
    file = _write(tmp_path / "s.jsonl", _open(), _step("m1", cost=0), _step("m2", cost=0))
    spent = READER.usage(file, None).delta.models[MODEL]
    assert (spent.requests, spent.input, spent.priced, spent.cost_usd) == (2, 2400, False, 0)


def test_opencodes_dollars_are_cited_as_its_own_and_no_other_lists() -> None:
    label = get_adapter("opencode").label
    claude = get_adapter("claude-code")
    assert claude.price_table is not None
    name = "claude-opus-5-5"
    cited = metrics.price_lists_with_cost({f"anthropic/{name}": 1.0, MODEL: 0.5, name: 2.0})
    assert [(said["agent"], cost) for said, cost in cited] == [(claude.label, 2.0), (label, 1.5)]
    assert metrics.price_lists_with_cost({name: 2.0}) == cited[:1]


def test_the_ledger_counts_a_sessions_turns_calls_and_compactions() -> None:
    row = READER.ledger(_journal("talking"), since=None, until=None)
    assert row.transcript_found
    records = _records(_journal("talking"))
    summaries = [r for r in records if r["type"] == "compaction" and r["state"] == "ended"]
    assert len(summaries) == 1
    everything = opencode_usage.read_ledger(_journal("asking"), since=None, until=None)
    none = opencode_usage.read_ledger(
        _journal("asking"), since=datetime(2100, 1, 1, tzinfo=UTC), until=None
    )
    assert everything != none and everything.baseline == none.baseline == 1200


def test_a_compaction_is_seen_from_its_own_time_on() -> None:
    [at] = [
        datetime.fromisoformat(record["timestamp"])
        for record in _records(_journal("talking"))
        if record["type"] == "compaction" and record["state"] == "ended"
    ]
    assert READER.compacted_since(_journal("talking"), at - timedelta(seconds=1))
    assert not READER.compacted_since(_journal("talking"), at + timedelta(seconds=1))
    assert not READER.compacted_since(_journal("asking"), T0 - timedelta(days=1))


# --- whose session, and its first words ---------------------------------------------------------


def test_an_accounts_sessions_are_its_journals_and_a_subagents_names_its_parent(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    shutil.copytree(RECORDED / "journals" / "working", home / "journals")
    (home / "journals" / "notes.jsonl").write_text("{}\n", encoding="utf-8")
    found = dict(READER.conversations(home))
    assert set(found) == {path.stem for path in JOURNALS if path.parent.name == "working"}
    parents = {session: READER.parent_session(file) for session, file in found.items()}
    assert parents["ses_working"] is None
    assert list(parents.values()).count("ses_working") == 1
    assert list(READER.conversations(tmp_path / "none")) == []
    assert READER.opening(found["ses_working"]) == (
        "/work/repo",
        "[[agent bash echo from-the-child]]",
    )


def test_first_prompts_are_of_sessions_begun_there_since(tmp_path: Path) -> None:
    home, here, there = tmp_path / "home", tmp_path / "here", tmp_path / "there"
    here.mkdir()
    there.mkdir()

    def session(name: str, cwd: Path, words: str, **more: Any) -> None:
        said = {"type": "prompt", "id": "p", "text": words}
        _write(home / "journals" / f"ses_{name}.jsonl", _open(cwd, **more), said)

    session("a", here, "the first here")
    session("b", there, "elsewhere")
    session("c", here, "a subagent's task", parent="ses_a")
    _write(home / "journals" / "ses_d.jsonl", _open(here))
    adapter = get_adapter("opencode")
    found = opencode_transcript.first_prompts(home, here, T0 - timedelta(minutes=1))
    assert found is not None and (found.prompts, found.own) == (("the first here",), False)
    late = opencode_transcript.first_prompts(home, here, T0 + timedelta(minutes=1))
    assert late is not None and late.prompts == ()
    assert adapter.transcript_reader is not None


# --- what waits, and on whom --------------------------------------------------------------------


def test_a_call_waits_until_its_result_its_turns_end_or_its_process_does(tmp_path: Path) -> None:
    call = {
        "type": "call",
        "id": "c1",
        "step": "m1",
        "name": "shell",
        "input": {"command": "make"},
    }
    asked = [_open(), {"type": "prompt", "id": "p", "text": "build it"}, call]
    file = tmp_path / "s.jsonl"
    assert [tool.summary for tool in _tail(_write(file, *asked)).pending] == ["shell(make)"]
    ends: list[dict[str, Any]] = [
        {"type": "result", "id": "c1", "ok": True, "text": "built"},
        {"type": "turn", "state": "interrupted", "reason": "user"},
        {"type": "closed"},
        _open(),  # a kill -9 leaves no ``closed``
    ]
    for end in ends:
        assert _tail(_write(file, *asked, end)).pending == (), end["type"]


def test_a_scripts_call_is_what_waits_not_its_script(tmp_path: Path) -> None:
    script = {"type": "call", "id": "x", "step": "m1", "name": "execute", "input": {"code": "…"}}
    inner = {
        "type": "call",
        "id": "c",
        "step": "m1",
        "name": "shell",
        "input": {"command": "rm a.txt"},
        "inside": "execute",
    }
    file = tmp_path / "s.jsonl"
    waits = _tail(_write(file, _open(), script, inner)).pending
    assert [(tool.name, READER.call_mark(tool)) for tool in waits] == [("shell", "rm a.txt")]
    # Refused before it ran, it has no result of its own (seen on 2.7.0): its script's ends it.
    over = {"type": "result", "id": "x", "ok": True, "text": "Error: Not run."}
    beside = {key: value for key, value in inner.items() if key != "inside"} | {"id": "d"}
    tail = _tail(_write(file, _open(), script, beside, inner, over))
    assert [tool.tool_use_id for tool in tail.pending] == ["d"]


def test_a_turn_its_provider_refused_ends_on_the_providers_words(tmp_path: Path) -> None:
    records = _records(_journal("failing"))
    second = [at for at, r in enumerate(records) if r["type"] == "turn" and r["state"] == "failed"]
    file = _write(tmp_path / "s.jsonl", *records[: second[1] + 1])
    tail = _tail(file)
    assert (tail.newest, tail.last_text) == (
        "assistant_text",
        "provider.quota: usage limit reached",
    )
    assert not READER.reply_since(file, None), "the agent said nothing"


def test_its_keys_are_the_ones_its_panels_take() -> None:
    assert READER.answer_keys("permission") == (
        AnswerKey("Allow once", ("Enter",)),
        AnswerKey("No", ("Escape",)),
    )
    keys = [key.keys for key in READER.answer_keys("question", 3)]
    assert keys == [("1",), ("2",), ("3",), ("Escape",)]


def test_words_rlx_added_are_not_the_newest_prompt() -> None:
    """The captain's reply is all since what the person said, a turn rlx kept going with it."""
    reply = READER.reply_since(_journal("steered"), None)
    assert reply == "native fixture done\nnative fixture heard you: ok"
    marked = [r for r in _records(_journal("steered")) if WAKE_MARKER in str(r.get("text"))]
    assert [record["type"] for record in marked] == ["note"]


# --- the page -----------------------------------------------------------------------------------


# --- who typed a message --------------------------------------------------------------------------


def _asked(journal: Path, seconds: float, size: int | None = 0) -> Prompted:
    return OpencodeTranscript().who_typed(journal, T0 + timedelta(seconds=seconds), size)


def _taken(ident: str, *, kind: str = "prompt", **more: Any) -> dict[str, Any]:
    item = {"kind": kind, "text": f"the words of {ident}", **more}
    return {"type": "queued", "id": ident, "item": item}


def _given(ident: str, kind: str = "prompt", **more: Any) -> dict[str, Any]:
    return {"type": kind, "id": ident, "text": f"the words of {ident}", **more}


BEGAN = {"type": "turn", "state": "began"}
HANDED: dict[str, Any] = {"metadata": {"rlx": "handed"}}


@pytest.mark.parametrize("known", [True, False], ids=["size", "no size"])
def test_opencode_wrote_down_what_a_person_typed(known: bool) -> None:
    """Of a recorded conversation: what begins a turn, what a running one takes in, and what its
    person sent after an interrupt."""
    journal = _journal("talking")
    lines = journal.read_bytes().splitlines(keepends=True)
    records = _records(journal)
    said = []
    for at, record in enumerate(records):
        if record["type"] == "queued" and record["item"]["kind"] == "prompt":
            ran = datetime.fromisoformat(record["timestamp"]) - timedelta(seconds=0.3)
            size = len(b"".join(lines[:at])) if known else None
            found = OpencodeTranscript().who_typed(journal, ran, size)
            read = next(r for r in records if r["type"] == "prompt" and r["id"] == record["id"])
            assert found.read_at == datetime.fromisoformat(read["timestamp"])
            assert found.by_a_person is True and not found.is_unread
            said.append((found.words, found.opened_a_turn))
    assert said == [("[[hold]]", True), ("a draft while it works", False), ("[[stall]]", True)]


@pytest.mark.parametrize(
    ("given", "theirs"),
    [
        ({}, True),
        ({"metadata": {"rlx": "first"}}, True),
        ({"metadata": {"rlx": "spawned"}}, False),
        (HANDED, False),
        ({"metadata": {"something": "new"}}, False),
    ],
    ids=["typed", "a launch's own", "an agent's spawn", "a tell", "unknown"],
)
def test_a_message_that_was_handed_over_was_not_typed(
    given: dict[str, Any], theirs: bool, tmp_path: Path
) -> None:
    journal = _write(tmp_path / "ses_a.jsonl", _open(), _taken("a", **given), BEGAN, _given("a"))
    assert _asked(journal, 0.5) == Prompted(theirs, True, T0 + timedelta(seconds=3))


def test_a_message_waits_until_the_agent_reads_it_or_it_is_taken_back(tmp_path: Path) -> None:
    sent = (_open(), BEGAN, _given("a"), _taken("b"))
    waits = _asked(_write(tmp_path / "ses_a.jsonl", *sent), 2.5)
    assert waits == Prompted(True, waits=True) and waits.words == "the words of b"
    note = _given("n", "note", metadata={"rlx": "again"})
    for then in ((BEGAN, note, _given("b")), (_given("b"),)):
        read = _asked(_write(tmp_path / "ses_b.jsonl", *sent, *then), 2.5)
        assert read == Prompted(True, False, T0 + timedelta(seconds=3 + len(then)))
    news = _given("n", "note", metadata={"rlx": "context"})
    opens = _asked(_write(tmp_path / "ses_c.jsonl", *sent, BEGAN, news, _given("b")), 2.5)
    assert opens.opened_a_turn is True, "the board's news goes ahead of it"
    back = _write(tmp_path / "ses_d.jsonl", *sent, {"type": "unqueued", "id": "b"})
    assert _asked(back, 2.5) == Prompted(True, False) and _asked(back, 2.5).is_unread


def test_of_two_messages_at_once_it_says_what_holds_for_both(tmp_path: Path) -> None:
    """Their hooks ran side by side, and the journal does not say which hook was whose."""

    def both(*pair: dict[str, Any], apart: float) -> Prompted:
        at = [T0 + timedelta(seconds=1), T0 + timedelta(seconds=1 + apart)]
        timed = [{**one, "timestamp": when.isoformat()} for one, when in zip(pair, at, strict=True)]
        return _asked(_write(tmp_path / "ses_a.jsonl", _open(), *timed), 0.5)

    assert both(_taken("a"), _taken("b"), apart=0.1).by_a_person is True
    assert both(_taken("a"), _taken("b", **HANDED), apart=0.1) == Prompted(None)
    assert both(_taken("a"), _taken("b", **HANDED), apart=2).by_a_person is True
    assert both(_taken("a"), _taken("b", kind="note", **HANDED), apart=0.1).by_a_person is True


def test_a_message_the_journal_does_not_hold_cannot_be_told(tmp_path: Path) -> None:
    journal = _write(tmp_path / "ses_a.jsonl", _open(), {**_taken("a"), "was": "ses_other"})
    late = _write(tmp_path / "ses_b.jsonl", *[_open()] * 40, _taken("a"))
    asked = [_asked(journal, 0.5), _asked(late, 0.5), _asked(tmp_path, 0.5), _asked(late, 50)]
    assert asked == [Prompted(None)] * 4
    assert OpencodeTranscript().who_typed(None, T0, 0) == Prompted(None)
    long = _write(tmp_path / "ses_c.jsonl", _open(), _taken("a", cut=70_000))
    assert _asked(long, 0.5).words is None, "a part of what was said is not what was said"


def test_the_page_tells_the_conversation_and_leaves_the_bookkeeping_out() -> None:
    page = _page(_journal("working"))
    assert page[0] == _plain(YOU) and page[2] == _plain(speaker_line("opencode"))
    assert page[1].strip() == "[[agent bash echo from-the-child]]"
    assert any("subagent finished: native fixture" in line for line in page)
    assert not any("background-result" in line or "ses_" in line for line in page)
    said = "\n".join(_page(_journal("talking")))
    for words in ("you ran: echo mine", "conversation compacted", "interrupted"):
        assert words in said
    steered = "\n".join(_page(_journal("steered")))
    assert "news" not in steered and "start pack" not in steered and "board update" not in steered
    failed = "\n".join(_page(_journal("failing")))
    assert "failed: provider.auth: Invalid API key" in failed


def test_a_question_is_paged_with_its_options() -> None:
    said = "\n".join(_page(_journal("asking")))
    assert "Which colour should the button be?" in said
    assert "declined" in said, "a refused permission ends the turn: no Esc of its own"


# --- damage -------------------------------------------------------------------------------------


@pytest.mark.parametrize("junk", ["", "null", "[]", "{", '"words"', '{"type":7}', "\x00" * 40])
def test_a_damaged_line_costs_that_line_alone(junk: str, tmp_path: Path) -> None:
    lines = _journal("asking").read_text(encoding="utf-8").splitlines()
    whole, file = _journal("asking"), tmp_path / "ses_x.jsonl"
    half = len(lines) // 2
    file.write_text("\n".join([*lines[:half], junk, *lines[half:]]) + "\n", encoding="utf-8")
    assert READER.usage(file, None).delta.to_dict() == READER.usage(whole, None).delta.to_dict()
    assert READER.facts(file, 0)[0] == READER.facts(whole, 0)[0]
    assert _page(file) == _page(whole)
    assert _tail(file).newest == _tail(whole).newest
    assert READER.background_work(file, None) == []


@pytest.mark.parametrize("journal", JOURNALS, ids=lambda path: f"{path.parent.name}-{path.stem}")
def test_a_journal_cut_anywhere_says_a_part_of_the_whole(journal: Path, tmp_path: Path) -> None:
    """As it is while its session goes on, its last line half written."""
    whole = READER.facts(journal, 0)[0]
    spent = READER.usage(journal, None).delta.totals().total
    asked = READER.opening(journal)
    before = 0
    lines = journal.read_text(encoding="utf-8").splitlines()
    file = tmp_path / "ses_x.jsonl"
    for count in range(len(lines) + 1):
        half = lines[count][: len(lines[count]) // 2] if count < len(lines) else ""
        file.write_text("".join(line + "\n" for line in lines[:count]) + half, encoding="utf-8")
        facts = READER.facts(file, 0)[0]
        assert facts == whole[: len(facts)]
        now = READER.usage(file, None).delta.totals().total
        assert before <= now <= spent
        before = now
        assert all(said in (None, asked[at]) for at, said in enumerate(READER.opening(file)))
        assert transcript.read_page(file, agent="opencode", width=60).lines or not facts
        tail = _tail(file)
        # A result is newest beside a call that waits where a script goes on after one of its own.
        assert not tail.pending or tail.newest in ("assistant_tool", "tool_result")
        assert set(READER.background_work(file, None)) <= {
            record["id"] for record in _records(journal) if record["type"] == "job"
        }
        assert READER.context_tokens(file) in (None, 1200)
    assert before == spent
