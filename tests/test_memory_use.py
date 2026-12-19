"""MS1 (#179): the Stop hook records which of its own memories an agent opened.

Agents rarely write a fact's whole path: over 1,175 sessions the folder was in a shell variable,
or behind a ``cd``, more often than not, and a count of whole paths alone read "half of the facts
were never opened" where 15% were not. So every way of naming one is a case here.

Everything runs in the test's own home, over a transcript written here.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.agent_adapters.claude_memory import touched
from aisquare.core.agent_adapters.claude_shared import ClaudeSharedMemory
from aisquare.core.store import MemoryUse, store_session
from aisquare.services import claude_accounts
from tests.projects import add_project

SID = "bbbb2222-0000-0000-0000-000000000000"
START = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    add_project(work)
    return work


@pytest.fixture
def memory(work: Path) -> Path:
    """The plain account's memory of the project: three facts and the index."""
    key = ClaudeSharedMemory().key(work.resolve())
    [plain] = claude_accounts.list_accounts()
    folder = plain.config_dir / "projects" / key / "memory"
    folder.mkdir(parents=True)
    for name in ("run-tests-first", "no_pushes", "style"):
        (folder / f"{name}.md").write_text(f"the text of {name}\n", encoding="utf-8")
    (folder / "MEMORY.md").write_text("- [a](run-tests-first.md) — b\n", encoding="utf-8")
    return folder


def _bash(command: str) -> tuple[str, dict[str, str]]:
    return "Bash", {"command": command}


# --- what one call touches --------------------------------------------------------------------


def test_every_way_agents_open_a_fact_is_seen(memory: Path) -> None:
    one, two = f"{memory}/run-tests-first.md", f"{memory}/no_pushes.md"
    cases: list[tuple[tuple[str, dict[str, str]], list[str]]] = [
        (("Read", {"file_path": one}), [one]),
        (_bash(f"cat {one}"), [one]),
        (_bash(f'M="{memory}"; cat "$M/run-tests-first.md" $M/no_pushes.md'), [two, one]),
        (_bash(f"cd {memory} && head -20 run-tests-first.md"), [one]),
        (_bash(f"cd {memory}; for f in run-tests-first no_pushes; do cat $f.md; done"), [two, one]),
        (_bash(f"sed -n 1,40p {one} | grep -i test"), [one]),
    ]
    for (name, given), expected in cases:
        assert touched(name, given) == [(fact, "open") for fact in expected], given


def test_a_path_from_the_home_is_the_same_fact() -> None:
    short = ".claude/projects/-repo/memory/style.md"
    for home in ("~", "$HOME", "${HOME}"):
        fact = f"{os.path.expanduser('~')}/{short}"
        assert touched(*_bash(f"cat {home}/{short}")) == [(fact, "open")], home


def test_a_write_is_not_an_opening(memory: Path) -> None:
    one, two = f"{memory}/run-tests-first.md", f"{memory}/no_pushes.md"
    cases = [
        ("Write", {"file_path": one, "content": "x"}),
        ("Edit", {"file_path": one, "old_string": "a", "new_string": "b"}),
        _bash(f"cat > {one} <<'EOF'\nbody\nEOF"),
        _bash(f"sed -i '' s/a/b/ {one}"),
        _bash(f"M={memory}; echo more >> $M/run-tests-first.md"),
    ]
    for name, given in cases:
        assert touched(name, given) == [(one, "edit")], given
    both = touched(*_bash(f"cat {two}; echo more >> {one}"))
    assert both == [(two, "open"), (one, "edit")]


def test_what_opens_no_fact_is_none(memory: Path) -> None:
    for name, given in [
        ("Read", {"file_path": f"{memory}/MEMORY.md"}),  # loaded into every session anyway
        ("Read", {"file_path": "/repo/docs/memory/notes.md"}),
        ("Read", {"file_path": f"{memory}/picture.png"}),
        ("Read", {}),
        _bash(f"ls -la {memory}; wc -c {memory}/style.md"),
        _bash(f"grep -rl style {memory}"),  # a word that is a fact's name is not the fact
        _bash("cat /proc/pressure/memory"),
        _bash("cat README.md"),
        ("mcp__x__read", {"file_path": f"{memory}/style.md"}),
    ]:
        assert touched(name, given) == [], given


# --- the Stop hook -----------------------------------------------------------------------------


def _assistant(n: int, name: str, given: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "assistant",
        "timestamp": (START + timedelta(minutes=n)).isoformat().replace("+00:00", "Z"),
        "message": {
            "id": f"msg_{n}",
            "model": "claude-opus-5-5",
            "usage": {"input_tokens": 10, "output_tokens": 5},
            "content": [{"type": "tool_use", "id": f"toolu_{n}", "name": name, "input": given}],
        },
    }


def _say(transcript: Path, *entries: dict[str, Any]) -> None:
    with transcript.open("a", encoding="utf-8") as out:
        out.writelines(json.dumps(entry) + "\n" for entry in entries)


def _hook(name: str, work: Path, transcript: Path, sid: str = SID) -> None:
    payload = {"cwd": str(work), "session_id": sid, "transcript_path": str(transcript)}
    payload["source"] = "startup"
    result = CliRunner().invoke(app, ["hook", name], input=json.dumps(payload))
    assert result.exit_code == 0, result.output


def _uses() -> list[MemoryUse]:
    with store_session() as store:
        return store.memory_uses()


@pytest.fixture
def transcript(work: Path, memory: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    transcript = memory.parent / f"{SID}.jsonl"
    transcript.touch()
    monkeypatch.setenv("AISQUARE_ROLE", "tester")
    _hook("session-start", work, transcript)
    return transcript


def test_the_stop_hook_records_each_fact_once(work: Path, memory: Path, transcript: Path) -> None:
    _say(
        transcript,
        _assistant(1, *_bash(f"cd {memory} && cat run-tests-first.md no_pushes.md")),
        _assistant(2, "Read", {"file_path": f"{memory}/style.md"}),
        _assistant(3, "Read", {"file_path": f"{work}/README.md"}),
    )
    _hook("stop", work, transcript)
    _hook("stop", work, transcript)  # nothing new: nothing counted twice
    _say(transcript, _assistant(4, "Edit", {"file_path": f"{memory}/style.md"}))
    _hook("stop", work, transcript)

    uses = _uses()
    assert [(Path(use.fact).name, use.kind) for use in uses] == [
        ("no_pushes.md", "open"),
        ("run-tests-first.md", "open"),
        ("style.md", "open"),
        ("style.md", "edit"),
    ]
    with store_session() as store:
        session = store.get_session(SID)
    assert session is not None
    for use in uses:
        assert (use.session_id, use.role, use.project_id) == (SID, "tester", session.project_id)
        assert use.account_slot == 1, "the plain account, whose folder holds the transcript"
    assert [use.at for use in uses][2:] == [START + timedelta(minutes=n) for n in (2, 4)]


def test_no_memory_file_is_read_or_changed(
    work: Path, memory: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is made from the transcript, and the report from the folder's listing."""
    before = {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in memory.iterdir()}
    _say(transcript, _assistant(1, "Read", {"file_path": f"{memory}/style.md"}))
    for file in memory.iterdir():
        file.chmod(0)  # a read of one fails from here on
    try:
        _hook("stop", work, transcript)
        result = CliRunner().invoke(app, ["metrics", "memory"])
    finally:
        for file in memory.iterdir():
            file.chmod(0o600)
    assert result.exit_code == 0, result.output
    assert len(_uses()) == 1
    assert {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in memory.iterdir()} == before


# --- `rlx metrics memory` ----------------------------------------------------------------------


def test_the_command_says_what_was_opened_and_what_was_not(
    work: Path, memory: Path, transcript: Path
) -> None:
    _say(
        transcript,
        _assistant(1, "Edit", {"file_path": f"{memory}/no_pushes.md"}),
        _assistant(2, "Read", {"file_path": f"{memory}/no_pushes.md"}),
        _assistant(3, "Read", {"file_path": f"{memory}/style.md"}),
    )
    _hook("stop", work, transcript)

    said = json.loads(CliRunner().invoke(app, ["--json", "metrics", "memory"]).stdout)
    facts = {Path(fact["fact"]).stem: fact for fact in said["facts"]}
    assert set(facts) == {"run-tests-first", "no_pushes", "style"}, "the index is no fact"
    assert (facts["no_pushes"]["opened"], facts["no_pushes"]["sessions"]) == (1, 0), "its author"
    assert (facts["style"]["opened"], facts["style"]["sessions"]) == (1, 1)
    assert facts["style"]["roles"] == ["tester"]
    assert facts["run-tests-first"]["opened"] == 0
    assert "the text of" not in json.dumps(said)

    shown = CliRunner().invoke(app, ["metrics", "memory"]).stdout
    assert "account 1: 3 facts, 2 opened, 1 not" in shown
    left = CliRunner().invoke(app, ["metrics", "memory", "--unused"]).stdout
    assert "run-tests-first" in left and "style" not in left


def test_with_nothing_recorded_it_says_so(memory: Path) -> None:
    shown = CliRunner().invoke(app, ["metrics", "memory"]).stdout
    assert "Nothing counted yet." in shown and "3 facts, 0 opened, 3 not" in shown


def test_a_purged_project_takes_its_record_with_it(
    work: Path, memory: Path, transcript: Path
) -> None:
    _say(transcript, _assistant(1, "Read", {"file_path": f"{memory}/style.md"}))
    _hook("stop", work, transcript)
    [use] = _uses()
    with store_session() as store:
        removed = store.purge_project(use.project_id)
    assert removed["memory_use"] == 1 and _uses() == []
