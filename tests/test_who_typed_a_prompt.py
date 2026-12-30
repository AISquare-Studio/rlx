"""Whether a person typed a prompt that reads as typed (MM1): an agent's own schedule starts a
turn with the same words, and only its transcript tells the two apart. The record shapes are
Claude Code 2.1.358's, measured, and Kimi Code 2.9.0's, read from its code; the words are made up.
A prompt is found by its hook's time: nothing of its words is kept."""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.agent_adapters.transcripts import Prompted
from aisquare.core.agent_adapters.types import AgentTranscript
from tests.claude_talk import (
    By,
    ends,
    fires,
    leaves,
    next_up,
    stamp,
    started,
    taken_back,
    taken_in,
    waits,
)

TEXT = "Look whether the build is green."
AT = datetime(2026, 12, 25, 4, 43, 0, 600_000, tzinfo=UTC)
"""When the prompt's hook ran."""

CLAUDE = "claude-code"
KIMI = "kimi"
CODEX = "codex"


def _at(seconds: float) -> datetime:
    return AT + timedelta(seconds=seconds)


def _user(text: object, after: float = -0.2, **more: Any) -> dict[str, Any]:
    return {**started(text, "older", _at(after)), **more}


def _typed(text: object = TEXT, after: float = -0.2) -> dict[str, Any]:
    return started(text, "typed", _at(after))


def _scheduled(text: object = TEXT, after: float = -0.2) -> dict[str, Any]:
    return started(text, "schedule", _at(after))


def _fires(text: str = TEXT, after: float = -0.2) -> dict[str, Any]:
    return fires(text, _at(after))


def _says(text: str, after: float) -> dict[str, Any]:
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "message": message, "timestamp": stamp(_at(after))}


def _asked(
    tmp_path: Path, agent: str, before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> Prompted:
    """What ``agent``'s reader says of :data:`TEXT`, ``before`` on disk as its hook ran."""
    file = tmp_path / "talk.jsonl"
    lines = ["".join(json.dumps(record) + "\n" for record in part) for part in (before, after)]
    file.write_text("".join(lines), encoding="utf-8")
    return _ask(file, agent, len(lines[0].encode()))


def _ask(file: Path | None, agent: str, size: int | None) -> Prompted:
    return reader_of(agent).who_typed(file, AT, size)


def reader_of(agent: str) -> AgentTranscript:
    reader = get_adapter(agent).transcript_reader
    assert reader is not None
    return reader


# --- Claude Code -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after", "theirs"),
    [
        ([], [_typed()], True),
        ([_fires()], [_scheduled()], False),
        ([], [_user(TEXT, turnOrigin="peer")], False),
        ([], [_user(TEXT, turnOrigin="something_new")], False),
        ([], [_user(TEXT, origin={"kind": "task-notification"})], False),
        ([], [_user(TEXT, promptSource="system")], False),
        ([], [_typed([{"type": "text", "text": TEXT}])], True),
    ],
    ids=["typed", "schedule", "peer", "new", "notice", "system", "blocks"],
)
def test_claude_code_says_who_started_a_turn(
    before: list[dict[str, Any]], after: list[dict[str, Any]], theirs: bool, tmp_path: Path
) -> None:
    found = _asked(tmp_path, CLAUDE, before, after)
    assert (found.by_a_person, found.opened_a_turn) == (theirs, True)


@pytest.mark.parametrize(
    ("by", "theirs"), [("typed", True), ("older", True), ("peer", False), ("notice", False)]
)
def test_what_a_running_turn_takes_in_opens_none(by: By, theirs: bool, tmp_path: Path) -> None:
    """It bears the time it was sent, and may have waited for a while. A person's hook runs as
    they send it, a notice's as the turn takes it."""
    hook = 0.0 if theirs else 42.0
    in_order = [waits(TEXT, _at(0.1 - hook)), _says("Looking.", 20 - hook)]
    taken = taken_in(TEXT, by, _at(-0.4 - hook))
    read = _at(42.1 - hook)
    found = _asked(tmp_path, CLAUDE, [], [*in_order, leaves(TEXT, read), taken])
    assert found == Prompted(theirs, False, read)
    alone = _asked(tmp_path, CLAUDE, [], [taken_in(TEXT, by, _at(-0.4))])
    assert (alone.by_a_person, alone.opened_a_turn) == (theirs, False)


def test_an_older_claude_code_that_does_not_say_counts_as_typed(tmp_path: Path) -> None:
    plain = _user(TEXT)
    assert _asked(tmp_path, CLAUDE, [], [plain]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [_fires()], [plain]).by_a_person is False
    assert _asked(tmp_path, CLAUDE, [_fires()], []).by_a_person is None


def test_one_that_is_not_in_it_cannot_be_told(tmp_path: Path) -> None:
    """More was written since than is read, or the file is another by now."""
    assert _asked(tmp_path, CLAUDE, [], [_says("Hello.", 1)]).by_a_person is None
    assert _asked(tmp_path, CLAUDE, [], [_typed(after=7)]).by_a_person is None, "sent later"
    file = tmp_path / "long.jsonl"
    with file.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(_scheduled()) + "\n")
        handle.writelines([json.dumps(_says("x" * 1000, 9)) + "\n"] * 40_000)
    assert _ask(file, CLAUDE, None).by_a_person is None
    assert _ask(file, CLAUDE, 0).by_a_person is False


def test_only_a_schedule_that_fired_just_now_with_those_words(tmp_path: Path) -> None:
    plain = _user(TEXT)
    assert _asked(tmp_path, CLAUDE, [_fires("Another.")], [plain]).by_a_person is True
    long_ago = _fires(after=-400)
    assert _asked(tmp_path, CLAUDE, [long_ago], [plain]).by_a_person is True


def test_the_same_words_are_told_apart_by_their_time(tmp_path: Path) -> None:
    """A loop's words, typed by a person between two of its runs, and the other way round."""
    before, after = [_fires(after=-300), _scheduled(after=-300)], [_fires(after=300)]
    mine = _asked(tmp_path, CLAUDE, before, [_typed(), *after, _scheduled(after=300)])
    assert mine.by_a_person is True
    its = _asked(tmp_path, CLAUDE, [_typed(after=-90), _fires()], [_scheduled(), _typed(after=90)])
    assert its.by_a_person is False


def test_two_at_the_same_moment_cannot_be_told_apart(tmp_path: Path) -> None:
    """The person's line, and the loop's half a second after it, which waits."""
    loops = [waits("Go on.", _at(0.1)), _fires("Go on.", 0.1)]
    both = [_typed(after=-0.4), *loops, ends(_at(9)), next_up(_at(9)), _scheduled("Go on.", 0.2)]
    assert _asked(tmp_path, CLAUDE, [], both) == Prompted(None)
    notice = [_typed(after=-0.4), waits("<task-notification>x</task-notification>", _at(0.1))]
    assert _asked(tmp_path, CLAUDE, [], notice).by_a_person is True, "its hook has not run"


def test_whatever_it_is_written_down_as_it_is_found_by_its_time(tmp_path: Path) -> None:
    """A slash command, a last run's added line, and one whose picture makes it too long a line."""
    command = "<command-name>/check</command-name>\n<command-args>the build</command-args>"
    assert _asked(tmp_path, CLAUDE, [], [_typed(command)]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [], [_scheduled(f"{TEXT} Last run.")]).by_a_person is False
    older = [_user(f"{TEXT} Last run.")]
    assert _asked(tmp_path, CLAUDE, [_fires()], older).by_a_person is False
    assert _asked(tmp_path, CLAUDE, [], [_typed(PICTURE)]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [], [_scheduled(PICTURE)]).by_a_person is False


# --- one that was sent while a turn ran


PICTURE = [{"type": "image", "source": {"data": "x" * 400_000}}]


@pytest.mark.parametrize("waited", [0.4, 45.0, 334.0, 1785.0])
@pytest.mark.parametrize("words", [TEXT, None], ids=["its words", "no words"])
def test_one_that_began_the_next_turn_counts_from_then(
    waited: float, words: str | None, tmp_path: Path
) -> None:
    """Its hook ran as it was sent, and its record is dated as it was handed over: 334 seconds
    later, on 9 December."""
    read = _at(waited)
    after = [
        waits(words, _at(0.08)),
        *[_says("Still at it.", waited / 2)] * 3,
        waits("<task-notification>built</task-notification>", _at(waited / 2)),
        next_up(read),
        ends(_at(waited - 0.01)),
        started(TEXT, "queued", read),
        _says("I will.", waited + 3),
    ]
    assert _asked(tmp_path, CLAUDE, [_typed("Before.", -30)], after) == Prompted(True, True, read)
    turn = started(PICTURE, "queued", read)
    after[-2] = turn
    assert _asked(tmp_path, CLAUDE, [], after) == Prompted(True, True, read), "a long line"


def test_one_that_waits_is_said_to_wait(tmp_path: Path) -> None:
    """Also behind another, and however much the running turn has written since."""
    first, then = waits("Another.", _at(-3)), waits(TEXT, _at(0.08))
    assert _asked(tmp_path, CLAUDE, [first], [then]) == Prompted(None, waits=True)
    long = [_says("x" * 1000, 60)] * 9_000
    assert _asked(tmp_path, CLAUDE, [first], [then, *long]).waits
    handed = [next_up(_at(70)), started("Another.", "queued", _at(70))]
    assert _asked(tmp_path, CLAUDE, [first], [then, *long, *handed]).waits, "the other's turn"
    its = [next_up(_at(80)), started(TEXT, "queued", _at(80))]
    found = _asked(tmp_path, CLAUDE, [first], [then, *long, *handed, *its])
    assert found == Prompted(True, True, _at(80))


def test_one_whose_wait_is_not_written_down_cannot_be_told(tmp_path: Path) -> None:
    """The turn that another's message began, handed over as this one was sent."""
    handed = [next_up(_at(-0.3)), started("Another.", "queued", _at(-0.3))]
    assert _asked(tmp_path, CLAUDE, [], handed) == Prompted(None)


def test_one_that_was_taken_back_was_not_read(tmp_path: Path) -> None:
    after = [waits(TEXT, _at(0.08)), taken_back(TEXT, _at(5)), _says("Done.", 9)]
    found = _asked(tmp_path, CLAUDE, [], after)
    assert found.is_unread and found.by_a_person is None and found.read_at is None


def test_one_written_down_a_moment_ago_may_stand_before_its_place(tmp_path: Path) -> None:
    """An agent that writes a prompt before its hook has passed. Not one some seconds older,
    where this one is not written down yet."""
    assert _asked(tmp_path, CLAUDE, [_typed(after=-0.4)], []).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [_typed(after=-3)], []) == Prompted(None)
    late = _asked(tmp_path, CLAUDE, [_says("Done.", -9)], [_typed(after=-3)])
    assert late.by_a_person is True, "after its place it is this one: its hook was slow to start"


def test_one_that_waited_and_says_no_more_than_that_was_typed(tmp_path: Path) -> None:
    """A version that does not say who began a turn: a schedule's is known by its fire."""
    turn = _user(TEXT, 4, promptSource="queued")
    after = [waits(TEXT, _at(0.08)), next_up(_at(4)), turn]
    assert _asked(tmp_path, CLAUDE, [], after) == Prompted(True, True, _at(4))


def test_what_claude_code_writes_for_itself_is_no_prompt(tmp_path: Path) -> None:
    result = [{"type": "tool_result", "tool_use_id": "t1", "content": TEXT}]
    beside = [
        _user(TEXT, isCompactSummary=True, turnOrigin="human"),
        _user(TEXT, isSidechain=True, turnOrigin="human"),
        _user(result, turnOrigin="human"),
        _user(TEXT, isMeta=True, rowSource="hook"),
    ]
    assert _asked(tmp_path, CLAUDE, [], [*beside, _scheduled()]).by_a_person is False
    assert _asked(tmp_path, CLAUDE, [], beside).by_a_person is None
    says = _typed("Hello.", -60)
    assert _asked(tmp_path, CLAUDE, [says], [_user(TEXT)]).by_a_person is None, "not of this one"


_LONG = "x" * 400_000


@pytest.mark.parametrize(
    "record",
    [
        {
            "attachment": {"type": "instructions", "files": [{"type": "user", "content": _LONG}]},
            "type": "attachment",
            "renderedRole": "user",
        },
        {"type": "api-request-blob", "message": {"role": "user", "content": _LONG, "type": "user"}},
        {"message": {"type": "user", "content": f'"type":"user" {_LONG}'}, "note": "user"},
    ],
    ids=["its instructions", "a request", "one that names no type"],
)
def test_a_long_line_that_is_no_prompt_is_not_taken_for_one(
    record: dict[str, Any], tmp_path: Path
) -> None:
    """Too long to parse, it is a prompt only by its own type: Claude Code writes down the
    instructions it loaded 0.1 s after a person's message, a few hundred kilobytes on a line."""
    beside = {**record, "timestamp": stamp(_at(-0.1))}
    for before, after in (
        ([], [_typed(), beside]),
        ([], [beside, _typed()]),
        ([beside], [_typed()]),
    ):
        assert _asked(tmp_path, CLAUDE, before, after) == Prompted(True, True, _at(-0.2))
    assert _asked(tmp_path, CLAUDE, [], [beside]) == Prompted(None)
    long = {"message": {"role": "user", "content": PICTURE}, "type": "user", "turnOrigin": "human"}
    mine = {"parentUuid": None, **long, "timestamp": stamp(_at(-0.2))}
    assert _asked(tmp_path, CLAUDE, [], [mine, beside]).by_a_person is True, "its type comes last"


def test_a_long_line_that_is_half_written_is_read_at_once(tmp_path: Path) -> None:
    """The hook reads as Claude Code writes: a text full of quotes, with no end to it yet."""
    file = tmp_path / "talk.jsonl"
    cut = '{"attachment": {"role": "user", "content": "' + '\\"' * 140_000
    file.write_text(json.dumps(_typed()) + "\n" + cut, encoding="utf-8")
    began = time.process_time()
    assert _ask(file, CLAUDE, 0) == Prompted(True, True, _at(-0.2))
    assert time.process_time() - began < 5


def test_one_that_cannot_be_read_does_not_say(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    for file in (None, tmp_path / "gone.jsonl", tmp_path, empty):
        assert _ask(file, CLAUDE, 0).by_a_person is None, file


def test_a_pipe_is_not_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It would wait for a writer for good, and the command with it."""
    if sys.platform == "win32":  # mypy narrows on this, not on a skipif
        pytest.skip("no named pipes on Windows")
    opened: list[Path] = []

    def opens(self: Path, *args: object, **kwargs: object) -> None:
        opened.append(self)
        raise OSError("not in a test")

    os.mkfifo(tmp_path / "talk.jsonl")
    monkeypatch.setattr(Path, "open", opens)
    assert _ask(tmp_path / "talk.jsonl", CLAUDE, 0) == Prompted(None)
    assert opened == []


@pytest.mark.parametrize("cut", ["whole", "in the middle of a line", "beyond its end", "unknown"])
def test_it_is_found_wherever_the_file_stood(cut: str, tmp_path: Path) -> None:
    """The file's length as the hook ran: a line may be half written, or the file rewritten."""
    file = tmp_path / "talk.jsonl"
    first = json.dumps(_says("Working.", -5)) + "\n"
    mine = json.dumps(_scheduled()) + "\n"
    file.write_text(first + mine + json.dumps(_says("Green.", 4)) + "\n", encoding="utf-8")
    size = {
        "whole": len(first),
        "in the middle of a line": len(first) + len(mine) // 2,
        "beyond its end": 10_000_000,
        "unknown": None,
    }[cut]
    assert _ask(file, CLAUDE, size).by_a_person is False


def test_a_long_talk_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """They grow to hundreds of megabytes (30 here): a little on both sides of the place is."""
    file = tmp_path / "talk.jsonl"
    with file.open("wb") as handle:
        handle.truncate(30_000_000)
        handle.seek(30_000_000)
        handle.write(b"\n" + (json.dumps(_scheduled()) + "\n").encode())
        handle.write((json.dumps(_says("x" * 1000, 1)) + "\n").encode() * 20_000)
    read = _bytes_read(monkeypatch)
    assert _ask(file, CLAUDE, 30_000_001).by_a_person is False
    assert sum(read) < 2_000_000
    read.clear()
    assert reader_of(CLAUDE).who_typed(file, _at(-900), 30_000_001) == Prompted(None)
    assert sum(read) < 10_000_000, "one that is not in it"


def _bytes_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How much is read of files opened from here on."""
    read: list[int] = []
    opens = Path.open

    def counted(self: Path, *args: Any, **kwargs: Any) -> Any:
        handle = opens(self, *args, **kwargs)
        reads: Callable[..., bytes] = handle.read

        class Counted:
            def __enter__(self) -> Any:
                return self

            def __exit__(self, *exc: object) -> None:
                handle.close()

            def __getattr__(self, name: str) -> Any:
                return getattr(handle, name)

            def read(self, size: int = -1) -> bytes:
                got = reads(size)
                read.append(len(got))
                return got

        return Counted()

    monkeypatch.setattr(Path, "open", counted)
    return read


# --- the others --------------------------------------------------------------------------------


def _kimi(kind: str, text: str = TEXT, after: float = -0.2) -> dict[str, Any]:
    """Kimi Code's own record of a prompt."""
    return {
        "type": "turn.prompt",
        "agentId": "main",
        "time": int((AT + timedelta(seconds=after)).timestamp() * 1000),
        "input": [{"type": "text", "text": text}],
        "origin": {"kind": kind},
    }


@pytest.mark.parametrize(
    ("kind", "theirs"),
    [("user", True), ("cron_job", False), ("cron_missed", False), ("something_new", True)],
)
def test_kimi_code_says_which_prompts_its_schedule_wrote(
    kind: str, theirs: bool, tmp_path: Path
) -> None:
    for before, after in (([], [_kimi(kind)]), ([_kimi(kind)], [])):
        assert _asked(tmp_path, KIMI, before, after).by_a_person is theirs


def test_a_kimi_prompt_nothing_is_known_of_counts_as_typed(tmp_path: Path) -> None:
    assert _asked(tmp_path, KIMI, [], [_kimi("cron_job", "Another.", 500)]).by_a_person is True
    for file in (None, tmp_path / "gone.jsonl", tmp_path):
        assert _ask(file, KIMI, 0).by_a_person is True


def test_codex_keeps_no_schedule_and_counts_as_typed(tmp_path: Path) -> None:
    assert _asked(tmp_path, CODEX, [], []).by_a_person is True
    assert _ask(None, CODEX, None).by_a_person is True


def test_every_agent_with_a_reader_answers() -> None:
    """Each says it in its own way, and none raises for a file that is not there."""
    asked = [one.transcript_reader for one in adapters() if one.transcript_reader is not None]
    assert len(asked) >= 3
    for reader in asked:
        found = reader.who_typed(Path("/nonexistent/talk.jsonl"), AT, 5)
        assert found.by_a_person in (True, None)
