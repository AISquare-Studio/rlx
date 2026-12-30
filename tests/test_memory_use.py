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


# --- the record of memory use never costs the usage record (MS1 round 2) ------------------------


def _turns() -> int:
    with store_session() as store:
        usage = store.session_usage(SID)
    return usage.turns if usage is not None else 0


def test_a_call_it_cannot_read_costs_its_turn_nothing(
    work: Path, memory: Path, transcript: Path
) -> None:
    """reviewer-ms1's finding 3: a NUL in a path made the folder's listing raise ValueError, the
    whole record failed, and every later Stop read the same bytes and failed the same way."""
    _say(transcript, _assistant(1, "Read", {"file_path": f"{memory}/style.md"}))
    _hook("stop", work, transcript)
    _say(transcript, _assistant(2, *_bash("cat /x\x00y/.claude/projects/-k/memory/a-fact.md")))
    _hook("stop", work, transcript)
    _say(transcript, _assistant(3, "Read", {"file_path": f"{memory}/no_pushes.md"}))
    _hook("stop", work, transcript)

    assert _turns() == 3
    # The call's own: a path no folder can have, named as written, and no harm in the record.
    assert [Path(use.fact).name for use in _uses()] == ["style.md", "a-fact.md", "no_pushes.md"]


def test_a_parser_that_fails_costs_the_usage_record_nothing(
    work: Path, memory: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core.agent_adapters import claude_memory

    def boom(command: str) -> list[tuple[str, str]]:
        raise RuntimeError("a parser bug")

    monkeypatch.setattr(claude_memory, "_in_command", boom)
    _say(
        transcript,
        _assistant(1, *_bash(f"cat {memory}/style.md")),
        _assistant(2, "Read", {"file_path": f"{memory}/no_pushes.md"}),
    )
    _hook("stop", work, transcript)

    assert _turns() == 1
    assert [Path(use.fact).name for use in _uses()] == ["no_pushes.md"], "only that call's"


def test_rows_that_cannot_be_made_cost_the_usage_record_nothing(
    work: Path, memory: Path, transcript: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import paths
    from aisquare.services import memory_use

    def boom(*args: object) -> MemoryUse:
        raise TypeError("a row bug")

    monkeypatch.setattr(memory_use, "MemoryUse", boom)
    _say(transcript, _assistant(1, "Read", {"file_path": f"{memory}/style.md"}))
    _hook("stop", work, transcript)

    assert _turns() == 1 and _uses() == []
    logged = (paths.log_dir() / "metrics.log").read_text(encoding="utf-8")
    assert f"memory use not recorded for {SID}" in logged and "a row bug" in logged


def test_one_fact_is_one_fact(work: Path) -> None:
    """reviewer-ms1's nit 5: it said "1 facts"."""
    key = ClaudeSharedMemory().key(work.resolve())
    [plain] = claude_accounts.list_accounts()
    folder = plain.config_dir / "projects" / key / "memory"
    folder.mkdir(parents=True)
    (folder / "alone.md").write_text("one\n", encoding="utf-8")
    shown = CliRunner().invoke(app, ["metrics", "memory"]).stdout
    assert "account 1: 1 fact, 0 opened, 1 not" in shown


# --- one pass over a command, however long (MS1 round 2) ---------------------------------------

#: Pieces of the commands agents write near a memory folder, and of the ones that trip a parser.
_PIECES = (
    "/", "a", "b", "projects/", "-k", "/memory", "memory", "claude-shared/", "~", "$HOME",
    "${HOME}", "$", "{HOME}", "C:", "x:", " ", ";", "|", "&", "\n", "<", ">", ">>", "'", '"',
    "*", "(", ")", ".md", "a-fact.md", "-", ".", "_", "tee ", "rm ", "mv ", "sed -i ",
    "perl -pi ", "cat ", "projects", "/memoryx", "/projects/-k/memory", "projects/-k/memory/",
    "/claude-shared/memory/x", "~/.claude/projects/-k/memory",
)  # fmt: skip


def _commands(count: int) -> list[str]:
    import random

    pick = random.Random(179)
    return ["".join(pick.choice(_PIECES) for _ in range(pick.randint(1, 18))) for _ in range(count)]


def test_the_places_are_the_ones_the_whole_pattern_finds() -> None:
    """``_PLACE.findall`` rescanned from every slash (reviewer-ms1's finding 4); one pass must
    find what it found."""
    from aisquare.core.agent_adapters import claude_memory

    commands = _commands(20_000)
    found = sum(bool(claude_memory._PLACE.findall(command)) for command in commands)
    assert found > 1_000, "the pieces find some: round 2's found 2 of 20,000"
    wrong = [c for c in commands if claude_memory._places(c) != claude_memory._PLACE.findall(c)]
    assert not wrong[:5]


def test_a_write_is_read_as_the_one_search_read_it() -> None:
    """The search 0.10.6's first round made for a write, kept here to be read against."""
    import re

    from aisquare.core.agent_adapters import claude_memory

    def searched(command: str, fact: str) -> bool:
        name = re.escape(fact)
        writes = claude_memory._WRITERS + r"[^;|&\n<]*(?<![\w.\-])" + name + r"\b"
        return bool(re.search(writes, command))

    wrong = [
        command
        for command in _commands(20_000)
        if claude_memory._written(command, "a-fact.md") != searched(command, "a-fact.md")
    ]
    assert not wrong[:5]


def test_a_writer_inside_a_facts_own_name_is_no_write(memory: Path) -> None:
    """The one place the single pass reads otherwise: the ``rm`` of ``old-rm-notes.md``."""
    (memory / "old-rm-notes.md").write_text("x\n", encoding="utf-8")
    fact = f"{memory}/old-rm-notes.md"
    assert touched(*_bash(f"diff {fact} /tmp/old-rm-notes.md")) == [(fact, "open")]


_LONG = """
import resource, sys
resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
from aisquare.core.agent_adapters.claude_memory import touched
fact, n = sys.argv[1], 1_000_000
for command in (
    "echo /memory " + "a/" * (n // 2),
    f"cat {fact} " + "> " * (n // 2),
    f"cat {fact} " + "tee " * (n // 4),
    f"cat {fact}; python3 -c 'x=\\"" + "QUJD/+" * (n // 6) + "\\"'",
):
    assert touched("Bash", {"command": command}) == [(fact, "open")] or "echo" in command
print("read")
"""


@pytest.mark.skipif(os.name == "nt", reason="RLIMIT_CPU is POSIX's; the parser is the same code")
def test_a_long_command_is_read_in_one_pass(memory: Path) -> None:
    """Four commands of a megabyte each, the shapes that took seconds at 32 KB (0.10.6's first
    round: 1.9 s, 3.3 s and 1.4 s; growing with the square of the length, hours at this size).
    Read in one pass they take a fraction of a second. The child stops at 20 s of CPU time,
    whatever the machine's load: no clock is read."""
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-c", _LONG, f"{memory}/style.md"],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert result.returncode == 0 and result.stdout.strip() == "read", result.stderr[-2000:]


# --- a Windows agent's paths (MS1, CI of PR 1020) ------------------------------------------------
# Windows CI wrote this file's own commands with C:\ paths, and the reader, which knew "/" alone,
# missed every fact of the shell (4 tests). These run on every system as on Windows: the reader
# asks sys.platform at each call, and the folder a command names on Windows is listed by a stand-in.

_WIN = r"C:\Users\me\.claude\projects\C--Users-me-repo\memory"
_WIN_FACTS = frozenset({"run-tests-first.md", "no_pushes.md", "style.md", "MEMORY.md"})


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``sys.platform`` is ``win32``, and :data:`_WIN`, however it is spelt, lists
    :data:`_WIN_FACTS`. Returns the folders the reader listed."""
    import sys

    from aisquare.core.agent_adapters import claude_memory

    listed: list[str] = []

    def facts(folder: str, fold: bool = False) -> frozenset[str]:
        listed.append(folder)
        same = folder.replace("\\", "/").casefold() == _WIN.replace("\\", "/").casefold()
        return _WIN_FACTS if same and fold else frozenset()

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(claude_memory, "_facts", facts)
    return listed


def test_a_windows_path_is_read_with_either_slash_a_drive_and_any_case(
    on_windows: list[str],
) -> None:
    forward = _WIN.replace("\\", "/")
    upper = r"C:\Users\Me\.Claude\Projects\C--Users-me-repo\Memory"
    cases: list[tuple[tuple[str, dict[str, str]], list[tuple[str, str]]]] = [
        (_bash(f'cat "{_WIN}\\style.md"'), [(f"{_WIN}/style.md", "open")]),
        (_bash(f"cat {_WIN}/style.md"), [(f"{_WIN}/style.md", "open")]),  # as Path joins it
        (_bash(f"cat {forward}/style.md"), [(f"{forward}/style.md", "open")]),
        (_bash(f'cat "{upper}\\STYLE.MD"'), [(f"{upper}/style.md", "open")]),  # the same folder
        (_bash(f'cat "{_WIN}\\Other.MD"'), [(f"{_WIN}/Other.MD", "open")]),  # not one it lists
        (_bash(f'cat "{_WIN}\\Style.md"'), [(f"{_WIN}/style.md", "open")]),  # the folder's own name
        (("Read", {"file_path": f"{upper}\\Style.MD"}), [(f"{upper}\\Style.MD", "open")]),
        (("Edit", {"file_path": f"{_WIN}\\style.md"}), [(f"{_WIN}\\style.md", "edit")]),
        (_bash(f"cat > \"{_WIN}\\style.md\" <<'EOF'\nx\nEOF"), [(f"{_WIN}/style.md", "edit")]),
        (_bash(f'echo more >> "{_WIN}\\Style.md"'), [(f"{_WIN}/style.md", "edit")]),
        (_bash(f'cat "{_WIN}\\style.md" "{forward}/STYLE.md"'), [(f"{_WIN}/style.md", "open")]),
        (_bash(f'cat "{_WIN}\\memory.md"'), []),  # the index, in any case
        (("Read", {"file_path": f"{_WIN}\\Memory.MD"}), []),
    ]
    for (name, given), expected in cases:
        assert touched(name, given) == expected, given


def test_a_windows_folder_named_by_a_variable_or_cd_is_listed(on_windows: list[str]) -> None:
    git_bash = "/c/Users/me/.claude/projects/C--Users-me-repo/memory"
    drive = "C:/Users/me/.claude/projects/C--Users-me-repo/memory"
    cases: list[tuple[str, list[tuple[str, str]]]] = [
        (f'cd "{_WIN}" && head -20 Run-Tests-First.md', [(f"{_WIN}/run-tests-first.md", "open")]),
        (
            f'M="{_WIN}"; cat "$M\\run-tests-first.md" $M/no_pushes.md',
            [(f"{_WIN}/no_pushes.md", "open"), (f"{_WIN}/run-tests-first.md", "open")],
        ),
        (
            f"cd {git_bash}; for f in run-tests-first no_pushes; do cat $f.md; done",
            [(f"{drive}/no_pushes.md", "open"), (f"{drive}/run-tests-first.md", "open")],
        ),
        (f"cat {git_bash}/style.md", [(f"{drive}/style.md", "open")]),
        (f'M="{_WIN}"; echo x >> $M/STYLE.md', [(f"{_WIN}/style.md", "edit")]),
    ]
    for command, expected in cases:
        assert touched(*_bash(command)) == expected, command
    # Git Bash hands an agent Windows' own home too, as $USERPROFILE: it is the home's folder.
    tail = r"\.claude\projects\C--Users-me-repo\memory"
    for variable in ("$USERPROFILE", "${USERPROFILE}"):
        home = f"{os.path.expanduser('~')}{tail}"
        said = touched(*_bash(f'cat "{variable}{tail}\\style.md"'))
        assert said == [(f"{home}/style.md", "open")], variable
    assert drive in on_windows, "Git Bash's /c is listed as drive C:"


@pytest.mark.parametrize("system", ["darwin", "linux"])
def test_a_windows_spelling_is_no_fact_elsewhere(
    system: str, memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off Windows a ``\\`` in a shell's word is an escape and a path is as Claude Code writes it:
    each spelling the Windows tests read is nothing here, and /c stays /c."""
    import sys

    monkeypatch.setattr(sys, "platform", system)
    # With "/" alone, so each case reads the same on a Windows runner, whose own paths have "\\".
    plain = memory.as_posix()
    upper = (memory.parents[2] / "Projects" / memory.parent.name / "Memory").as_posix()
    for name, given in [
        _bash(f'cat "{_WIN}\\style.md"'),
        _bash(f"cat {upper}/style.md"),
        _bash(f"cd {plain} && cat Style.md"),
        ("Read", {"file_path": f"{plain}/style.MD"}),
    ]:
        assert touched(name, given) == [], given
    git_bash = "/c/Users/me/.claude/projects/C--Users-me-repo/memory/style.md"
    assert touched(*_bash(f"cat {git_bash}")) == [(git_bash, "open")]
    assert touched(*_bash(f"cd {plain} && cat style.md")) == [(f"{plain}/style.md", "open")]


#: Pieces of a Windows agent's commands besides the ones above: either slash, a drive, any case.
_WINDOWS_PIECES = (
    *_PIECES, "\\", "C:\\", "Projects\\", "\\memory", "\\Memory", "MEMORY", "Claude-Shared\\",
    "/c/", "A-Fact.MD", "a-fact.md", "\\projects\\-k\\memory", "/Projects/-k/Memory",
    "\\claude-shared\\memory\\x", "C:\\u\\projects\\-k\\Memory\\", "$USERPROFILE",
    "${USERPROFILE}", "USERPROFILE", "{USERPROFILE}",
)  # fmt: skip


def _windows_commands(count: int) -> list[str]:
    import random

    pick = random.Random(1020)
    return [
        "".join(pick.choice(_WINDOWS_PIECES) for _ in range(pick.randint(1, 18)))
        for _ in range(count)
    ]


def test_on_windows_the_places_are_the_ones_the_whole_pattern_finds() -> None:
    from aisquare.core.agent_adapters import claude_memory

    whole = claude_memory._WINDOWS.place
    commands = _windows_commands(20_000)
    assert sum(bool(whole.findall(command)) for command in commands) > 1_000, "the pieces find some"
    wrong = [c for c in commands if claude_memory._places(c, fold=True) != whole.findall(c)]
    assert not wrong[:5]


def test_on_windows_a_write_is_read_as_the_one_search_read_it_in_any_case() -> None:
    import re

    from aisquare.core.agent_adapters import claude_memory

    def searched(command: str, fact: str) -> bool:
        name = f"(?i:{re.escape(fact)})"
        writes = claude_memory._WRITERS + r"[^;|&\n<]*(?<![\w.\-])" + name + r"\b"
        return bool(re.search(writes, command))

    commands = _windows_commands(20_000)
    assert any(claude_memory._written(c, "a-fact.md", fold=True) for c in commands if "A-Fact" in c)
    wrong = [
        c
        for c in commands
        if claude_memory._written(c, "a-fact.md", fold=True) != searched(c, "a-fact.md")
    ]
    assert not wrong[:5]
