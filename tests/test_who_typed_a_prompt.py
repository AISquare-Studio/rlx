"""Whether a person typed a prompt that reads as typed (MM1): an agent's own schedule starts a
turn with the same words, and only its transcript tells the two apart. The record shapes are
Claude Code 2.1.358's, measured on a one-time schedule, and Kimi Code 2.9.0's, read from its
code; the words are made up."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import adapters, get_adapter
from aisquare.core.agent_adapters.transcripts import Prompted
from tests.claude_talk import By, fires, stamp, started, taken_in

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
    reader = get_adapter(agent).transcript_reader
    assert reader is not None
    return reader.who_typed(file, lambda text: text == TEXT, AT, size)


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
    for after in (-0.2, -42):  # it bears the time it was sent, and may have waited for a while
        taken = taken_in(TEXT, by, _at(after))
        for before, later in (([], [taken]), ([taken], [])):
            found = _asked(tmp_path, CLAUDE, before, later)
            assert (found.by_a_person, found.opened_a_turn) == (theirs, False)


def test_an_older_claude_code_that_does_not_say_counts_as_typed(tmp_path: Path) -> None:
    plain = _user(TEXT)
    assert _asked(tmp_path, CLAUDE, [], [plain]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [_fires()], [plain]).by_a_person is False
    assert _asked(tmp_path, CLAUDE, [_fires()], []).by_a_person is False


def test_one_that_is_not_in_it_cannot_be_told(tmp_path: Path) -> None:
    """More was written since than is read, or the file is another by now."""
    assert _asked(tmp_path, CLAUDE, [], [_says("Hello.", 1)]).by_a_person is None
    file = tmp_path / "long.jsonl"
    with file.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(_scheduled()) + "\n")
        handle.writelines([json.dumps(_says("x" * 1000, 9)) + "\n"] * 1_000)
    assert _ask(file, CLAUDE, None).by_a_person is None
    assert _ask(file, CLAUDE, 0).by_a_person is False


def test_only_a_schedule_that_fired_just_now_with_those_words(tmp_path: Path) -> None:
    plain = _user(TEXT)
    assert _asked(tmp_path, CLAUDE, [_fires("Another.")], [plain]).by_a_person is True
    long_ago = _fires(after=-400)
    assert _asked(tmp_path, CLAUDE, [long_ago], [plain]).by_a_person is True


def test_the_same_words_are_told_apart_by_their_place(tmp_path: Path) -> None:
    """A loop's words, typed by a person between two of its runs, and the other way round."""
    before, after = [_fires(after=-300), _scheduled(after=-300)], [_fires(after=300)]
    mine = _asked(tmp_path, CLAUDE, before, [_typed(), *after, _scheduled(after=300)])
    assert mine.by_a_person is True
    its = _asked(tmp_path, CLAUDE, [_typed(after=-90), _fires()], [_scheduled(), _typed(after=90)])
    assert its.by_a_person is False


def test_a_prompt_written_down_in_other_words_is_found_by_its_time(tmp_path: Path) -> None:
    """A slash command, a last run's added line, and one whose picture makes it too long a line."""
    command = "<command-name>/check</command-name>\n<command-args>the build</command-args>"
    assert _asked(tmp_path, CLAUDE, [], [_typed(command)]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [], [_scheduled(f"{TEXT} Last run.")]).by_a_person is False
    picture = [{"type": "image", "source": {"data": "x" * 400_000}}]
    assert _asked(tmp_path, CLAUDE, [], [_typed(picture)]).by_a_person is True
    assert _asked(tmp_path, CLAUDE, [], [_scheduled(picture)]).by_a_person is False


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


def test_one_that_cannot_be_read_does_not_say(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.touch()
    for file in (None, tmp_path / "gone.jsonl", tmp_path, empty):
        assert _ask(file, CLAUDE, 0).by_a_person is None, file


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
        found = reader.who_typed(Path("/nonexistent/talk.jsonl"), lambda text: True, AT, 5)
        assert found.by_a_person in (True, None)
