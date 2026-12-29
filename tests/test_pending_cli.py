"""``rlx pending``: the command a person types, on a real day and a calm one.

Made-up people and projects. The dialogs come from a fake source; one test runs the live scan
in the test's own home, with the network closed, to prove that the list asks nothing outside.
"""

from __future__ import annotations

import json
import socket
import subprocess
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from aisquare.cli import pending as pending_cli
from aisquare.cli.app import app
from aisquare.core.ids import new_event_id
from aisquare.core.store import store_session
from aisquare.core.workspace import project_id_for
from aisquare.models import ProjectInfo, TeamEvent, TeamSession
from aisquare.services import pending

MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
LONG = "Start. " + "one two three four five six seven " * 29 + "End?"
OUR_WORDS = ("baton", "words v1", "ends: answer", "pane dialog", "existing note", "no sign-in")


class Dialogs:
    def __init__(self) -> None:
        self.open: list[pending.Dialog] = []
        self.fails = False

    def __call__(self, now: datetime) -> Sequence[pending.Dialog]:
        if self.fails:
            raise RuntimeError("the panes did not answer in time")
        return list(self.open)


@pytest.fixture
def dialogs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Dialogs]:
    fake = Dialogs()
    monkeypatch.setattr(
        pending_cli, "_live_pane_sources", lambda: pending.PendingSources(dialogs=fake)
    )
    yield fake


@pytest.fixture
def a_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command runs in a person's terminal: only there does it write (close, mine, iam)."""
    monkeypatch.setattr(pending_cli, "_interactive", lambda: True)
    monkeypatch.setattr(pending_cli, "_in_agent_session", lambda: False)
    pending.set_person("")  # the name question was asked once and skipped


def _project(tmp_path: Path, name: str) -> ProjectInfo:
    root = tmp_path / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    info = ProjectInfo(id=project_id_for(root), root=root, linked_repos=[])
    with store_session() as store:
        store.onboard_project(info)
    return info


def _agent(project: ProjectInfo, label: str) -> str:
    now = datetime.now(UTC)
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id=f"ses-{project.root.name}-{label}",
                project_id=project.id,
                role="coder",
                label=label,
                started_at=now - DAY,
                last_seen_at=now,
            )
        )
    return f"ses-{project.root.name}-{label}"


def _line(
    project: ProjectInfo,
    text: str,
    *,
    kind: str = "question",
    to: str | None = None,
    ago: timedelta = 5 * MINUTE,
    session: str | None = None,
) -> TeamEvent:
    with store_session() as store:
        return store.add_team_event(
            TeamEvent(
                id=new_event_id(),
                project_id=project.id,
                session_id=session,
                kind=kind,
                text=text,
                to_role=to,
                created_at=datetime.now(UTC) - ago,
            )
        )


def _run(*args: str, input: str | None = None) -> Result:
    return CliRunner().invoke(app, ["pending", *args], input=input, env={"COLUMNS": "80"})


def _json(*args: str) -> dict[str, Any]:
    """``--json`` with the notes, unless the test gives its own flags."""
    args = args or ("--notes",)
    result = _run(*args, "--json")
    assert result.exit_code == 0, result.output
    data: dict[str, Any] = json.loads(result.stdout)
    return data


def _real_day(tmp_path: Path) -> dict[str, ProjectInfo]:
    """3 wait now, 60 notes name the owner, 40 questions are older: the counts of a real
    morning, over five projects."""
    names = ("shop", "payments", "docs", "website", "billing")
    projects = {name: _project(tmp_path, name) for name in names}
    agents = {name: _agent(p, f"{name}-coder") for name, p in projects.items()}
    for i in range(3):
        name = names[i]
        _line(
            projects[name],
            f"Which of the two designs goes first, number {i}?",
            session=agents[name],
            ago=(i + 1) * MINUTE,
        )
    for i in range(60):
        name = names[i % 5]
        _line(
            projects[name],
            f"The owner signs price list {i}.",
            kind="note",
            session=agents[name],
            ago=(i + 2) * 7 * MINUTE,
        )
    for i in range(40):
        name = names[i % 5]
        _line(
            projects[name],
            f"Keep the old page {i} for one more month?",
            session=agents[name],
            ago=(i + 2) * DAY,
        )
    return projects


def test_counts_first_and_equal_to_json(tmp_path: Path, dialogs: Dialogs) -> None:
    _real_day(tmp_path)
    data = _json()
    assert data["counts"] == {"now": 3, "not_sure": 60, "older": 40}
    rows = _run("--notes").stdout.splitlines()
    assert rows[1] == "3 wait for you now · 60 notes name you · 40 older · 103 in all"
    plain = _run().stdout.splitlines()
    assert plain[1] == "3 wait for you now · 40 older · 43 in all"
    assert _json("--all")["counts"] == {"now": 3, "not_sure": 0, "older": 40}


def test_a_real_day_fits_23_rows_and_80_columns(tmp_path: Path, dialogs: Dialogs) -> None:
    _real_day(tmp_path)
    out = _run("--notes")
    assert out.exit_code == 0, out.output
    rows = out.stdout.rstrip("\n").split("\n")
    assert 15 <= len(rows) <= 23, len(rows)
    assert max(len(row) for row in rows) <= 80
    assert any("55 more: rlx pending --all" in row for row in rows)
    assert any("35 more: rlx pending --all" in row for row in rows)
    plain = _run().stdout.rstrip("\n").split("\n")
    assert len(plain) <= 17 and max(len(row) for row in plain) <= 80
    assert "A NOTE NAMES YOU" not in "\n".join(plain)
    assert plain[-2] == "Notes that name you: rlx pending --notes (older ones: --earlier)"
    assert plain[-1] == "rlx pending show N · close N: done, or not for me"
    whole = _run("--all", "--notes").stdout
    assert all(f"price list {i}." in whole for i in range(60))


def test_every_row_names_its_project_and_no_word_of_ours(tmp_path: Path, dialogs: Dialogs) -> None:
    projects = _real_day(tmp_path)
    dialogs.open = [
        pending.Dialog(
            "need-1",
            projects["payments"].id,
            "payments",
            "pay-coder",
            "Allow the test retry?",
            datetime.now(UTC),
            "permission",
        )
    ]
    text = _run("--all", "--notes").stdout
    items = [row for row in text.split("\n") if row.startswith(" ") and row.strip()]
    assert len(items) == 104
    for row in items:
        assert any(f" {name} · " in row for name in projects), row
    number = pending.dialog_number("need-1")
    assert f" {number}  payments · a dialog in pay-coder's terminal · " in text
    for word in OUR_WORDS:
        assert word not in text.lower(), word
    assert text.startswith("What waits for you on this laptop · ")


def test_the_notes_stand_above_older_with_their_two_ways_out(
    tmp_path: Path, dialogs: Dialogs
) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, "The owner must tell the bank by noon.", kind="note")
    _line(shop, "Nine days old, still open?", ago=9 * DAY)
    text = _run("--notes").stdout
    notes = text.index("A NOTE NAMES YOU: DOES IT WAIT FOR YOU?")
    older = text.index("\nOLDER")
    assert notes < text.index("tell the bank") < older < text.index("Nine days old")
    assert text.rstrip().endswith(
        "rlx pending show N · mine N: it waits for me · close N: done, or not for me"
    )
    assert "OLDER: ASKED BEFORE " in text


def test_show_prints_the_whole_question_and_where_to_answer(
    tmp_path: Path, dialogs: Dialogs
) -> None:
    shop = _project(tmp_path, "shop")
    asker = _agent(shop, "design-coder")
    line = _line(shop, LONG, session=asker)
    shown = _run("show", str(line.seq))
    assert shown.exit_code == 0, shown.output
    assert LONG in shown.stdout.replace("\n", " ").replace("  ", " ") or LONG in shown.stdout
    assert "shop" in shown.stdout and "design-coder" in shown.stdout
    assert 'rlx note "…" --to design-coder' in shown.stdout
    assert f"rlx pending close {line.seq}" in shown.stdout


def test_close_takes_number_or_id_and_refuses_twice_and_a_wrong_one(
    tmp_path: Path, dialogs: Dialogs, a_person: None
) -> None:
    shop = _project(tmp_path, "shop")
    a = _line(shop, "Rename the invoice page?", ago=8 * DAY)
    b = _line(shop, "May the old size table go?", ago=9 * DAY)
    assert _run("close", str(a.seq)).exit_code == 0
    assert _run("close", b.id, "--why", "settled in a call").exit_code == 0
    again = _run("close", str(a.seq))
    assert again.exit_code != 0 and "Traceback" not in again.output
    wrong = _run("close", "evt_nobody")
    assert wrong.exit_code != 0 and "Traceback" not in wrong.output
    assert _json()["items"] == []
    with store_session() as store:
        assert store.get_event(a.id) is not None and store.get_event(b.id) is not None


def test_mine_moves_a_note_to_now_on_screen(
    tmp_path: Path, dialogs: Dialogs, a_person: None
) -> None:
    shop = _project(tmp_path, "shop")
    note = _line(shop, "The owner picks the cover image.", kind="note")
    assert _run("mine", str(note.seq)).exit_code == 0
    text = _run("--notes").stdout
    assert text.index("NOW") < text.index("cover image") < text.index("A NOTE NAMES YOU")
    assert "cover image" in _run().stdout, "a note taken waits in NOW on the plain look too"


def test_iam_keeps_the_name_and_the_question_is_asked_once(
    tmp_path: Path, dialogs: Dialogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, "Mira must say yes to the new prices first.", kind="note")
    _line(shop, "Tomas must check the tax rule.", kind="note")
    head = _run().stdout.split("\n")[0]
    assert "your name? rlx pending iam NAME" in head
    monkeypatch.setattr(pending_cli, "_interactive", lambda: True)
    monkeypatch.setattr(pending_cli, "_in_agent_session", lambda: False)
    asked = _run("--notes", input="Mira\n")
    assert "Who are you on this laptop?" in asked.stdout
    assert asked.stdout.split("\n")[1].endswith("· Mira") or "· Mira" in asked.stdout
    again = _run("--notes", input="Tomas\n")
    assert "Who are you on this laptop?" not in again.stdout
    assert "new prices" in again.stdout and "tax rule" not in again.stdout
    assert _run("iam", "Tomas").exit_code == 0
    assert "tax rule" in _run("--notes").stdout


def test_an_agent_and_json_leave_the_store_settings_as_they_were(
    tmp_path: Path, dialogs: Dialogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, "May the old guide go?", to="owner")

    def settings() -> dict[str, str]:
        with store_session() as store:
            return store.list_meta("")

    before = settings()
    for kind in ("pipe", "json", "all"):
        _run(*{"pipe": (), "json": ("--json",), "all": ("--all",)}[kind])
        assert settings() == before, kind
    monkeypatch.setattr(pending_cli, "_interactive", lambda: True)
    monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_made_up")
    in_pane = _run(input="coder-1\n")
    assert "Who are you on this laptop?" not in in_pane.stdout
    assert settings() == before, "an agent's pane is a terminal too, and it is never asked"
    assert _run("--json").exit_code == 0 and settings() == before
    monkeypatch.delenv("AISQUARE_FLEET_AGENT")
    monkeypatch.setattr(pending_cli, "_in_agent_session", lambda: False)
    _run(input="\n")
    assert pending.FIRST_OPEN_KEY in settings(), "a person's first look is the one write"


def test_close_several_numbers(tmp_path: Path, dialogs: Dialogs, a_person: None) -> None:
    shop = _project(tmp_path, "shop")
    a = _line(shop, "Asked today?", ago=MINUTE)
    b = _line(shop, "Asked a minute later?", ago=MINUTE / 2)
    for i in range(3):
        _line(shop, f"Asked {i + 2} days ago?", ago=(i + 2) * DAY)
    refused = _run("close", str(a.seq), "999999")
    assert refused.exit_code != 0 and len(_json()["items"]) == 5, "one wrong number closes none"
    assert _run("close", str(a.seq), str(b.seq)).exit_code == 0
    assert len(_json()["items"]) == 3
    again = _run("close", str(a.seq))
    assert again.exit_code != 0 and f"{a.seq} is closed already" in again.output
    assert _run("close").exit_code != 0
    assert _run("close", "--older").exit_code != 0, "a bulk close waits for the owner's pick"


def test_earlier_notes_are_not_on_the_screen_until_asked(tmp_path: Path, dialogs: Dialogs) -> None:
    shop = _project(tmp_path, "shop")
    for i in range(4):
        _line(shop, f"The owner signs list {i}.", kind="note", ago=(i + 2) * DAY)
    _line(shop, "The owner signs the new list.", kind="note", ago=MINUTE)
    text = _run("--notes").stdout
    assert "earlier" not in text.lower() and "list 0." not in text
    assert "1 note names you" in text
    plain = _run().stdout
    assert "note" not in plain.split("\n")[1] and "new list" not in plain
    every = _run("--earlier").stdout
    assert all(f"list {i}." in every for i in range(4))
    assert _json()["earlier"] == 4
    assert _json("--all")["earlier"] == 0, "the plain look counts no notes"


def test_a_write_from_no_terminal_or_an_agent_writes_nothing(
    tmp_path: Path, dialogs: Dialogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = _project(tmp_path, "shop")
    question = _line(shop, "Rename the invoice page?")
    note = _line(shop, "The owner picks the cover image.", kind="note")

    def store_state() -> tuple[int, dict[str, str]]:
        with store_session() as store:
            return store.newest_event_seq(), store.list_meta("")

    before = store_state()
    for where in ("no terminal", "an agent's terminal"):
        if where == "an agent's terminal":
            monkeypatch.setattr(pending_cli, "_interactive", lambda: True)
            monkeypatch.setenv("AISQUARE_FLEET_AGENT", "agt_made_up")
        for args in (
            ("close", str(question.seq)),
            ("close", str(question.seq), str(note.seq)),
            ("mine", str(note.seq)),
            ("iam", "Mira"),
        ):
            out = _run(*args)
            assert out.exit_code != 0, (where, args)
            said = (
                "the person runs it in a terminal of their own"
                if where == "an agent's terminal"
                else "run it in a terminal"
            )
            assert said in out.output, (where, args, out.output)
            assert store_state() == before, (where, args)


def test_json_is_version_1_with_every_item_whole(tmp_path: Path, dialogs: Dialogs) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, LONG)
    data = _json()
    assert data["version"] == 1
    assert set(data) >= {"version", "person", "first_open", "counts", "seq", "stale", "items"}
    assert [item["text"] for item in data["items"]] == [LONG]


def test_a_calm_day(tmp_path: Path, dialogs: Dialogs) -> None:
    shop = _project(tmp_path, "shop")
    dialogs.open = [
        pending.Dialog(
            "need-1",
            shop.id,
            "shop",
            "shop-coder",
            "Allow the test retry?",
            datetime.now(UTC),
            "permission",
        )
    ]
    rows = _run().stdout.rstrip("\n").split("\n")
    assert rows[1] == "1 waits for you now · 0 older · 1 in all"
    assert "OLDER · nothing waits" in rows


def test_pending_needs_no_sign_in_daemon_model_or_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, "May the old guide go?", to="owner")
    asked: list[str] = []
    real_connect = socket.socket.connect

    def connect(self: socket.socket, address: Any) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            asked.append(f"socket {address}")
            raise OSError("the network is closed in this test")
        real_connect(self, address)

    real_popen = subprocess.Popen

    def popen(args: Any, *rest: Any, **kw: Any) -> subprocess.Popen[Any]:
        first = str(args[0] if isinstance(args, (list, tuple)) else args)
        if Path(first).name in {"claude", "codex", "kimi", "curl"}:
            asked.append(f"program {first}")
        return real_popen(args, *rest, **kw)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(subprocess, "Popen", popen)
    out = _run()
    assert out.exit_code == 0, out.output
    assert "May the old guide go?" in out.stdout
    assert asked == []


def test_a_look_whose_dialogs_were_not_read_says_so_and_not_that_nothing_waits(
    tmp_path: Path, dialogs: Dialogs
) -> None:
    shop = _project(tmp_path, "shop")
    _line(shop, "Keep the old page for one more month?", ago=3 * DAY)
    dialogs.fails = True
    rows = _run().stdout.rstrip("\n").split("\n")
    assert rows[1] == "0 wait for you now · 1 older · 1 in all", rows[1]
    assert rows[2] == "Dialogs not read in time, not in these counts: rlx ui shows them.", rows[2]
    assert "NOW · no question waits; the dialogs were not read" in rows
    noted = _run("--notes").stdout.rstrip("\n").split("\n")
    assert max(len(row) for row in noted) <= 80 and "…" not in noted[1], noted[1]
    assert not any(row.startswith("NOW · nothing waits") for row in rows)
    assert max(len(row) for row in rows) <= 80
    asked = _line(shop, "Which logo?", ago=MINUTE)
    rows = _run().stdout.split("\n")
    assert "NOW · 1 · the dialogs were not read" in rows
    assert _json()["dialogs_read"] is False and asked.id in {i["id"] for i in _json()["items"]}
    dialogs.fails = False
    assert _json()["dialogs_read"] is True


def test_the_name_question_refuses_a_command_line_and_takes_every_name(
    tmp_path: Path, dialogs: Dialogs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule refuses what makes a pasted command line and takes everything else: it does
    not judge what a name is (the manager, 18:20). Made-up names."""
    shop = _project(tmp_path, "shop")
    _line(shop, "Mira must say yes to the new prices first.", kind="note")
    monkeypatch.setattr(pending_cli, "_interactive", lambda: True)
    monkeypatch.setattr(pending_cli, "_in_agent_session", lambda: False)
    asked = _run("--notes", input="rlxtry pending --all\n2\nMira\n")
    assert '"rlxtry pending --all" looks like a command, not a name' in asked.stdout, asked.stdout
    assert '"2" is a number, not a name. Your first name, or Enter.' in asked.stdout, asked.stdout
    assert pending.get_person() == "Mira"
    commands = (
        "rlx pending close 2",
        "pending close 2",
        "rm -rf ~/x",
        "cd ..",
        "git status",
        "docs/mira",
        "export A=1",
        "sudo reboot",
        "Mira -all",
        "show 4",
        "iam Mira",
        "a\\b",
        "echo $HOME",
        "ls | head",
        "Mira & Tomas",
        "x; y",
        "a > b",
        "`id`",
    )
    for command in commands:
        refused = _run("iam", command)
        assert refused.exit_code != 0, command
        assert f'"{command}" looks like a command, not a name' in refused.output, refused.output
    for pasted, shown in (("\x1b[31mMira", "\\x1b[31mMira"), ("Mira\x07", "Mira\\x07")):
        refused = _run("iam", pasted)
        assert refused.exit_code != 0, shown
        assert f'"{shown}" looks like a command, not a name' in refused.output, refused.output
        assert "\x1b" not in refused.output and "\x07" not in refused.output, (
            "nothing raw reaches his terminal"
        )
    for number in ("2", "43117", "12 34"):
        refused = _run("iam", number)
        assert refused.exit_code != 0, number
        assert f'"{number}" is a number, not a name' in refused.output, refused.output
    for too_long in ("Ana Bea Cora Dora Eva", "x" * (pending.NAME_LETTERS + 1)):
        refused = _run("iam", too_long)
        assert refused.exit_code != 0 and "up to four words and 40 letters" in refused.output
    assert not pending.looks_like_a_name("--notes"), "a flag never reaches iam as text"
    assert pending.get_person() == "Mira"
    names = (
        "Mine",
        "Jo Git",
        "Ana Close",
        "Ana Show",
        "Ivo Pending",
        "Cat",
        "Ed",
        "Sue",
        "O'Neil",
        "Jean-Luc",
        "\u00c5sa",
        "Gal\u00b7la",
        "tomas42",
        "mira_s",
        "zed_42",
        "Ana 2",
        "Mira K.",
        "Jose\u0301",  # a Latin name typed with a separate accent mark
        "\u092e\u0940\u0930\u093e",  # Devanagari
        "\u0e27\u0e34\u0e44\u0e25",  # Thai
        "\u0b95\u0bb5\u0bbf\u0ba4\u0bbe",  # Tamil
        "\uc218\ubbfc",  # Korean
        "\u0644\u064a\u0644\u0649",  # Arabic
        "\u0645\u062d\u0645\u062f\u200c\u0631\u0636\u0627",  # Persian, with a non-joiner
        "\u30de\u30ea\u30fb\u30eb\u30a4",  # Japanese, with the middle dot
    )
    for name in names:
        assert _run("iam", name).exit_code == 0, name
        assert pending.get_person() == name
    cleared = _run("iam", "")
    assert cleared.exit_code == 0 and "no name is kept" in cleared.output
    assert pending.get_person() == ""


@pytest.mark.parametrize("program", ["rlx", "asq", "aisquare", "rlxtry"])
def test_the_head_row_fits_80_columns_with_no_name_for_every_name_of_the_program(
    program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aisquare.core import program as prog_module

    def word() -> str:
        return program

    word.cache_clear = lambda: None  # type: ignore[attr-defined]  # the suite clears the real one
    monkeypatch.setattr(prog_module, "word", word)
    now = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
    read = pending.PendingRead(items=(), ended=(), seq=1, first_open=now, person=None)
    head = pending_cli.screen(read, now, every=False, width=80).split("\n")[0]
    assert len(head) <= 80 and "…" not in head, head
    assert head.endswith(f"{program} pending iam NAME"), head


def test_the_line_under_the_counts_is_said_only_when_they_hold_no_dialog() -> None:
    """A long-lived caller keeps the last good dialogs and counts them: there the line 'not in
    these counts' would be false, so it stands only when no dialog is counted."""
    from aisquare.services import pending as service

    now = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
    kept = service.WaitingItem(
        id="need-1",
        seq=None,
        source=service.Source("dialog", "need-1"),
        project="prj",
        project_name="shop",
        group="now",
        audience="me",
        kind="permission",
        text="Allow the test retry?",
        summary="Allow the test retry?",
        asker="pay-coder",
        task_id=None,
        created=now,
        detail={"number": "d3f2a"},
    )

    def read(items: tuple[service.WaitingItem, ...]) -> service.PendingRead:
        return service.PendingRead(
            items=items, ended=(), seq=1, first_open=now, person="Mira", stale=("dialogs",)
        )

    none_counted = pending_cli.screen(read(()), now, every=False, width=80)
    assert "not in these counts" in none_counted
    kept_counted = pending_cli.screen(read((kept,)), now, every=False, width=80)
    assert "not in these counts" not in kept_counted and "not read" not in kept_counted
    assert "the last ones read well" in kept_counted
