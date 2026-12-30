"""A copy of an opencode session (``core.agent_adapters.opencode_sessions``): what of the one it is
of goes into it, what its journal shows and does not count, and the launch that runs it.

The exports are 2.7.0's own words (``fixtures/opencode/2.7.0/exports/``): ``talked`` holds a
question, a command of the person's, and a summary that kept a part of what was said; ``undone``
was exported with its second message undone and nothing sent since."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import (
    get_adapter,
    opencode_home,
    opencode_launch,
    opencode_sessions,
    opencode_start,
    opencode_transcript,
    opencode_trust,
    opencode_usage,
)
from aisquare.core.agent_adapters.opencode_sessions import NotCopied
from tests.test_opencode_transcript import MODEL, T0, _journal, _open, _page, _step, _tail, _write

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="its agents run in WSL2 there")

EXPORTS = Path(__file__).parent / "fixtures" / "opencode" / "2.7.0" / "exports"
OLD, NEW = "ses_talked", "ses_0b3c1f62-7a51-4c62-9f0a-3b0f3c1d2e4f"
READER = opencode_transcript.OpencodeTranscript()


def _export(name: str) -> dict[str, Any]:
    held: dict[str, Any] = json.loads((EXPORTS / f"{name}.json").read_text(encoding="utf-8"))
    return held


def _ids(told: Mapping[str, Any]) -> list[str]:
    return [message["id"] for message in told["messages"]]


# --- what goes over -----------------------------------------------------------------------------


def test_a_copy_has_every_message_in_its_order_under_an_id_of_its_own() -> None:
    told = _export("talked")
    copy = opencode_sessions.renamed(told, NEW, keeps_model=True)
    assert copy["info"]["id"] == NEW
    assert len(_ids(copy)) == len(_ids(told)) > 20
    assert not set(_ids(copy)) & set(_ids(told))
    by_name = sorted(range(len(_ids(told))), key=lambda at: _ids(told)[at])
    assert sorted(range(len(_ids(copy))), key=lambda at: _ids(copy)[at]) == by_name
    for mine, theirs in zip(copy["messages"], told["messages"], strict=True):
        gone = {"id", "metadata"}
        assert {k: v for k, v in mine.items() if k not in gone} == {
            k: v for k, v in theirs.items() if k not in gone
        }


def test_a_summary_goes_on_from_the_copy_of_the_message_it_kept_from() -> None:
    told = _export("talked")
    (summary,) = [m for m in told["messages"] if m["type"] == "compaction"]
    kept_from = _ids(told).index(summary["metadata"]["keepID"])
    summary["metadata"].update(subagents=[{"id": "ses_child"}], background=[{"id": "job_1"}])

    copy = opencode_sessions.renamed(told, NEW, keeps_model=True)

    (mine,) = [m for m in copy["messages"] if m["type"] == "compaction"]
    assert mine["metadata"] == {"keepID": _ids(copy)[kept_from]}, "what runs is the other's still"


def test_a_copy_has_spent_nothing_and_hangs_on_no_other_session() -> None:
    told = _export("talked")
    told["info"].update(parentID="ses_parent", fork={"sessionID": "ses_x", "boundary": {}})
    info = opencode_sessions.renamed(told, NEW, keeps_model=True)["info"]
    assert info["cost"] == 0
    assert info["tokens"] == {
        "input": 0,
        "output": 0,
        "reasoning": 0,
        "cache": {"read": 0, "write": 0},
    }
    assert not {"parentID", "fork", "revert", "outcome"} & info.keys()
    assert info["time"].keys() == {"created", "updated"}


def test_the_model_stays_with_the_account_that_has_it() -> None:
    told = _export("talked")
    assert told["info"]["model"]
    same = opencode_sessions.renamed(told, NEW, keeps_model=True)["info"]
    other = opencode_sessions.renamed(told, NEW, keeps_model=False)["info"]
    assert same["model"] == told["info"]["model"] and "model" not in other


def test_a_message_undone_does_not_come_back_in_the_copy() -> None:
    """The export has it, and an import knows nothing of the undo: the agent would have
    remembered what the person took back."""
    told = _export("undone")
    assert [m["text"] for m in told["messages"] if m["type"] == "user"] == ["stays", "goes away"]
    copy = opencode_sessions.renamed(told, NEW, keeps_model=True)
    assert [m["text"] for m in copy["messages"] if m["type"] == "user"] == ["stays"]
    assert _ids(copy) and len(_ids(copy)) == 3


def test_a_copy_of_a_copy_has_ids_no_longer_than_the_first() -> None:
    once = opencode_sessions.renamed(_export("talked"), NEW, keeps_model=True)
    twice = opencode_sessions.renamed(once, OLD, keeps_model=True)
    assert [len(each) for each in _ids(twice)] == [len(each) for each in _ids(once)]
    assert not set(_ids(twice)) & set(_ids(once))


# --- its journal --------------------------------------------------------------------------------


def _carried(tmp_path: Path, source: Path) -> Path:
    held = opencode_sessions.journal(tmp_path / "one", OLD)
    held.parent.mkdir(parents=True)
    shutil.copy(source, held)
    opencode_sessions.carry_journal(
        OLD, NEW, source=tmp_path / "one", target=tmp_path / "two", cwd=tmp_path / "work"
    )
    return opencode_sessions.journal(tmp_path / "two", NEW)


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize("case", ["talking", "working", "steered"])
def test_a_copys_page_shows_what_was_said_before_it(tmp_path: Path, case: str) -> None:
    copy = _carried(tmp_path, _journal(case))
    assert _page(copy) == _page(_journal(case)) != []
    first, *past, last = _records(copy)
    assert (first["type"], first["copied"], first["cwd"]) == ("open", OLD, str(tmp_path / "work"))
    assert "was" not in first and {each["was"] for each in (*past, last)} == {OLD}


@pytest.mark.parametrize("case", ["talking", "working", "failing", "steered"])
def test_what_the_first_one_spent_and_did_is_not_counted_again(tmp_path: Path, case: str) -> None:
    before = opencode_usage.usage(_journal(case), None).delta
    assert before.models, "the recording spent something"
    copy = _carried(tmp_path, _journal(case))
    after = opencode_usage.usage(copy, None).delta
    assert (after.models, after.tool_calls, after.tool_result_chars) == ({}, 0, 0)
    row = opencode_usage.read_ledger(copy, since=None, until=None)
    assert row.requests == 0
    assert opencode_usage.turns(copy, None, lambda stamp: stamp[:10]).turns == ()
    assert READER.facts(copy, 0)[0] == []


def test_what_a_copy_does_itself_counts(tmp_path: Path) -> None:
    copy = _carried(tmp_path, _journal("talking"))
    with copy.open("a", encoding="utf-8") as out:
        for record in (_open(), {"type": "prompt", "id": "m9", "text": "go on"}, _step("s9")):
            stamp = datetime.now(tz=UTC).isoformat()
            out.write(json.dumps({"timestamp": stamp, **record}, separators=(",", ":")) + "\n")
    assert opencode_usage.usage(copy, None).delta.models[MODEL].requests == 1
    assert opencode_usage.read_ledger(copy, since=None, until=None).requests == 1


def test_a_reply_being_written_is_not_in_the_copy_and_nothing_in_it_waits(tmp_path: Path) -> None:
    """The source is in the middle of a turn: opencode exports what is finished, and a copied
    call without its result would read as one that runs."""
    call = {"type": "call", "name": "shell", "input": {"command": "sleep 9"}}
    source = _write(
        tmp_path / "working.jsonl",
        _open(),
        {"type": "prompt", "id": "m1", "text": "first"},
        {**call, "id": "c1", "step": "s1"},
        {"type": "result", "id": "c1", "ok": True, "text": "done"},
        _step("s1"),
        {"type": "job", "id": "j1", "kind": "shell", "state": "running"},
        {"type": "queued", "id": "m2", "item": {"kind": "prompt", "text": "waits"}},
        {"type": "text", "step": "s2", "text": "half a reply"},
        {**call, "id": "c2", "step": "s2"},
    )
    assert _tail(source).pending, "the source is at its call"
    copy = _carried(tmp_path, source)
    assert [each.get("id") for each in _records(copy) if each["type"] == "call"] == ["c1"]
    page = "\n".join(_page(copy))
    assert "first" in page and "half a reply" not in page
    assert not _tail(copy).pending
    assert READER.background_work(copy, None) == []
    assert "waits" not in copy.read_text(encoding="utf-8")


def test_a_copys_first_message_is_the_one_sent_to_it(tmp_path: Path) -> None:
    """What rlx looks for when it asks whether the message it started the agent with arrived."""
    work = tmp_path / "work"
    work.mkdir()
    copy = _carried(tmp_path, _journal("talking"))
    since = datetime.now(tz=UTC) - timedelta(minutes=1)
    found = opencode_transcript.first_prompts(tmp_path / "two", work, since)
    assert found is not None and found.prompts == ()
    with copy.open("a", encoding="utf-8") as out:
        sent = {"type": "prompt", "timestamp": T0.isoformat(), "id": "m9", "text": "go on"}
        out.write(json.dumps(sent, separators=(",", ":")) + "\n")
    found = opencode_transcript.first_prompts(tmp_path / "two", work, since)
    assert found is not None and found.prompts == ("go on",)


def test_a_session_without_a_journal_is_copied_all_the_same(tmp_path: Path) -> None:
    opencode_sessions.carry_journal(
        OLD, NEW, source=tmp_path / "one", target=tmp_path / "two", cwd=tmp_path
    )
    records = _records(opencode_sessions.journal(tmp_path / "two", NEW))
    assert [each["type"] for each in records] == ["open", "closed"]


# --- the copy, and the launch that runs it ------------------------------------------------------


class Opencode:
    """``session export`` and ``session import`` as 2.7.0 answers them, no process started."""

    def __init__(self) -> None:
        self.held: dict[str, dict[str, Any]] = {}  # each account's sessions
        self.ran: list[tuple[list[str], Path, dict[str, str]]] = []
        self.answers: Callable[[list[str]], tuple[int, str, str] | None] = lambda argv: None

    def run(
        self, argv: Sequence[str], *, cwd: Path, env: dict[str, str], **_: Any
    ) -> subprocess.CompletedProcess[str]:
        words = list(argv)
        self.ran.append((words, cwd, env))
        code, out, err = self.answers(words) or self._answer(words, env)
        return subprocess.CompletedProcess(words, code, out, err)

    def _answer(self, words: list[str], env: dict[str, str]) -> tuple[int, str, str]:
        account = self.held.setdefault(env["OPENCODE_DB"], {})
        if words[3] == "export":
            found = account.get(words[4])
            return (0, json.dumps(found), "") if found else (1, "", "Session not found")
        told = json.loads(Path(words[4]).read_text(encoding="utf-8"))
        name = told["info"]["id"]
        if name in account:
            return 0, "", "Session already exists\n"
        account[name] = {**told, "info": {**told["info"], "location": {"directory": words[6]}}}
        return 0, f"Imported session: {name}\n", ""


@pytest.fixture
def opencode(monkeypatch: pytest.MonkeyPatch) -> Opencode:
    fake = Opencode()
    monkeypatch.setattr(subprocess, "run", fake.run)
    return fake


@pytest.fixture
def accounts(
    tmp_path: Path, isolated_home: Path, opencode: Opencode, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """Two accounts, the first with the session and its journal, and a project to work in."""
    one, two, work = (tmp_path / name for name in ("one", "two", "work"))
    for folder in (one, two, work):
        folder.mkdir()
    monkeypatch.chdir(work)
    opencode.held[str(one / "opencode.db")] = {OLD: _export("talked")}
    journal = opencode_sessions.journal(one, OLD)
    journal.parent.mkdir()
    shutil.copy(_journal("talking"), journal)
    return one, two


def _launched(args: Sequence[str], home: Path) -> tuple[str, dict[str, str], list[str]]:
    env = {"AISQUARE_ROLE": "coder", "PATH": "/usr/bin", "OPENCODE_CONFIG": "/the/persons"}
    line = opencode_launch.finish(["/bin/opencode", *args], env, home=home).argv
    assert line[:3] == ["/bin/opencode", "--standalone", "--session"]
    assert line[-1] == str((home / opencode_start.WINDOW).resolve())
    return line[3], env, line[4:-1]


@pytest.mark.parametrize("onto", ["its own account", "another"])
def test_a_fork_is_launched_on_a_copy(
    accounts: tuple[Path, Path], opencode: Opencode, onto: str
) -> None:
    one, two = accounts
    home = one if onto == "its own account" else two
    before = json.dumps(opencode.held[str(one / "opencode.db")][OLD])
    fork = get_adapter("opencode").fork_args(OLD, opencode_sessions.journal(one, OLD))
    assert fork is not None and not fork.mints_id

    session, env, rest = _launched([*fork.args, "--prompt=go on"], home)

    assert session != OLD and rest == [], "nothing of rlx's own on the line"
    held = opencode.held[str(home / "opencode.db")][session]
    assert held["info"]["location"]["directory"] == str(Path.cwd()), "in the launch's own folder"
    assert json.dumps(opencode.held[str(one / "opencode.db")][OLD]) == before
    assert _records(opencode_sessions.journal(home, session))[0]["copied"] == OLD
    (plugin,) = json.loads(env[opencode_launch.CONTENT_VAR])["plugins"]
    assert plugin["options"]["session"] == session
    for words, cwd, ran_in in opencode.ran:
        assert "--standalone" in words, "the background service would take up unfinished turns"
        assert ran_in["OPENCODE_DB"] == str(cwd / "opencode.db"), "each on its own account"
        assert ran_in[opencode_trust.OFF_ENV] == "1", "no project's settings are read for it"
        assert "OPENCODE_CONFIG" not in ran_in
        assert "plugins" not in json.loads(ran_in[opencode_launch.CONTENT_VAR])


def test_moved_away_and_back_a_session_goes_on_from_where_it_was_last(
    accounts: tuple[Path, Path], opencode: Opencode
) -> None:
    """opencode takes no session an account already has, says so and exits 0: under its old name
    the agent would have gone on from where it first left."""
    one, two = accounts
    adapter = get_adapter("opencode")

    def move(session: str, source: Path, home: Path) -> str:
        fork = adapter.fork_args(session, opencode_sessions.journal(source, session))
        assert fork is not None
        return _launched(fork.args, home)[0]

    away = move(OLD, one, two)
    said = {"id": "msg_zz", "type": "user", "text": "said on the other account", "time": {}}
    opencode.held[str(two / "opencode.db")][away]["messages"].append(said)
    back = move(away, two, one)
    held = opencode.held[str(one / "opencode.db")]
    assert held[back]["messages"][-1]["text"] == "said on the other account"
    assert held.keys() == {OLD, back}, "and the first is there still"


@pytest.mark.parametrize(
    ("command", "answer", "why"),
    [
        ("export", (1, "", "Session not found"), "session export failed: Session not found"),
        ("export", (0, "no json", ""), "not one rlx knows"),
        ("export", (0, '{"info": {}}', ""), "not one rlx knows"),
        ("import", (0, "", "Session already exists"), "did not take the copy .* already exists"),
        ("import", (1, "", ""), "it exited 1"),
    ],
)
def test_a_copy_that_was_not_made_starts_no_agent_and_says_why(
    accounts: tuple[Path, Path],
    opencode: Opencode,
    command: str,
    answer: tuple[int, str, str],
    why: str,
) -> None:
    one, two = accounts
    opencode.answers = lambda words: answer if words[3] == command else None
    with pytest.raises(NotCopied, match=why):
        _launched(["--session", OLD, opencode_launch.FORK_FLAG, str(one)], two)
    assert not list((two / "journals").glob("*")), "and leaves no page of it"
    assert not list(two.glob("copying-*")), "nor the conversation in a file"


def test_a_copy_that_fails_says_what_opencode_said_and_not_where_in_its_code(
    accounts: tuple[Path, Path], opencode: Opencode
) -> None:
    trace = "Error: Standalone server exited\n    at <anonymous> (/$bunfs/root/a.js:2:1)\n"
    opencode.answers = lambda words: (1, "", trace) if words[3] == "import" else None
    with pytest.raises(NotCopied, match=r"session import failed: Standalone server exited$"):
        _launched(["--session", OLD, opencode_launch.FORK_FLAG, str(accounts[0])], accounts[1])


def test_the_conversation_is_in_no_shared_folder_on_its_way(
    accounts: tuple[Path, Path], opencode: Opencode
) -> None:
    one, two = accounts
    _launched(["--session", OLD, opencode_launch.FORK_FLAG, str(one)], two)
    (at,) = [Path(words[4]) for words, _, _ in opencode.ran if words[3] == "import"]
    assert at.parent.parent == two and not at.parent.exists()


def test_a_copy_that_cannot_be_written_says_so(
    accounts: tuple[Path, Path], opencode: Opencode
) -> None:
    one, two = accounts
    (two / "journals").write_text("in the way", encoding="utf-8")
    with pytest.raises(NotCopied, match="could not be written"):
        _launched(["--session", OLD, opencode_launch.FORK_FLAG, str(one)], two)


def test_a_command_that_never_ends_or_is_not_there_is_an_answer_too(
    accounts: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    one, two = accounts
    for raised, why in (
        (subprocess.TimeoutExpired("opencode", 60), "took over 60 seconds"),
        (FileNotFoundError(2, "No such file or directory"), "could not start"),
    ):

        def fails(*_: Any, error: Exception = raised, **__: Any) -> None:
            raise error

        monkeypatch.setattr(subprocess, "run", fails)
        with pytest.raises(NotCopied, match=why):
            _launched(["--session", OLD, opencode_launch.FORK_FLAG, str(one)], two)


def _inbox(home: Path, *rows: tuple[str, str, object]) -> None:
    with closing(sqlite3.connect(home / opencode_home.DATABASE)) as held, held:
        held.execute(
            "CREATE TABLE session_inbox "
            "(session_id TEXT, type TEXT, payload TEXT, enqueued_seq INTEGER)"
        )
        held.executemany(
            "INSERT INTO session_inbox VALUES (?, ?, ?, ?)",
            [
                (session, kind, said if isinstance(said, str) else json.dumps(said), -at)
                for at, (session, kind, said) in enumerate(rows)
            ],
        )


def test_what_a_session_took_and_did_not_give_its_agent_yet_is_read_in_its_order(
    tmp_path: Path,
) -> None:
    with_files = {"text": "look at these", "files": [{"name": "a.png"}, {"uri": "file:///b.txt"}]}
    _inbox(
        tmp_path,
        ("ses_1", "user", with_files),
        ("ses_1", "user", "not as opencode keeps one"),
        ("ses_1", "synthetic", {"text": "opencode's own"}),
        ("ses_1", "synthetic", {"text": "another's", "metadata": {"rlx": "or so"}}),
        ("ses_1", "synthetic", {"text": "news at a turn's end", "metadata": {"rlx": "again"}}),
        ("ses_1", "synthetic", {"text": "the board's news", "metadata": {"rlx": "context"}}),
        ("ses_2", "user", {"text": "another session's"}),
        ("ses_1", "user", {"text": "first\nof all"}),
    )
    assert opencode_sessions.waiting(tmp_path, "ses_1") == (
        "first\nof all",
        "the board's news",
        "news at a turn's end",
        "look at these\n[attached to it: a.png, file:///b.txt]",
    )


def test_nothing_waits_before_opencode_has_made_its_database(tmp_path: Path) -> None:
    assert opencode_sessions.waiting(tmp_path, "ses_1") == ()
    sqlite3.connect(tmp_path / opencode_home.DATABASE).close()
    assert opencode_sessions.waiting(tmp_path, "ses_1") == ()
    (tmp_path / opencode_home.DATABASE).write_text("no database " * 100, encoding="utf-8")
    with pytest.raises(ValueError, match="cannot be read"):
        opencode_sessions.waiting(tmp_path, "ses_1")


def test_a_copy_made_for_a_move_names_the_new_session_and_its_journal(
    opencode: Opencode, accounts: tuple[Path, Path], tmp_path: Path
) -> None:
    one, two = accounts
    persons = {"PATH": "/usr/bin", "OPENCODE_CONFIG": "/the/persons"}
    made = get_adapter("opencode").copy_session(
        OLD, source=one, target=two, cwd=tmp_path, binary="/bin/opencode", env=persons
    )
    assert made is not None and made.native_id != OLD
    held = opencode.held[str(two / "opencode.db")][made.native_id]
    assert held["info"]["location"]["directory"] == str(tmp_path), "where its agent will work"
    assert made.transcript == opencode_sessions.journal(two, made.native_id)
    assert _records(made.transcript)[0]["copied"] == OLD
    assert not any("OPENCODE_CONFIG" in ran_in for _, _, ran_in in opencode.ran)


def test_only_a_session_with_its_journal_is_forked(tmp_path: Path) -> None:
    adapter = get_adapter("opencode")
    assert adapter.fork_args(OLD, None) is None
    assert adapter.fork_args(OLD, tmp_path / "elsewhere.jsonl") is None
    with pytest.raises(NotCopied, match="no session of opencode's"):
        opencode_sessions.copy(
            "--help", NEW, source=(tmp_path, {}), target=(tmp_path, {}), cwd=tmp_path, binary="x"
        )


def test_a_launch_that_copies_holds_neither_session(tmp_path: Path) -> None:
    adapter = get_adapter("opencode")
    assert adapter.adoptable(["opencode", "--standalone", "--session", OLD]) == OLD
    forking = ["opencode", "--session", OLD, opencode_launch.FORK_FLAG, str(tmp_path)]
    assert adapter.adoptable(forking) is None
