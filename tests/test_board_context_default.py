"""MS1 (#179): a coder and a tester are shown the board's lines that concern them, by default.

Of 29,000 lines coders and testers were shown on real boards, 9% and 4% were on their own task,
addressed to them, or a decision. ``relevant`` (P1 WS-2, #279) already kept those three, and
replayed over the same lines it also dropped some it must not: a task of theirs reopened (which
clears the claim), lines that name them or their task and are linked to neither, and what a
manager tells everyone. ``tests/fixtures/board_lines.json`` holds each shape that was found.
"""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
import tomli_w
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core.config import CONFIG_VERSION, AppConfig, load_config, save_config
from aisquare.core.ids import new_event_id
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, TeamEvent
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.projects import add_project

FIXTURE = Path(__file__).parent / "fixtures" / "board_lines.json"
LINES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["lines"]
MANAGER = "aaaa1111-0000-0000-0000-000000000000"
ME = "bbbb2222-0000-0000-0000-000000000000"
OTHERS = {
    "manager": MANAGER,
    "coder": "cccc3333-0000-0000-0000-000000000000",
    "tester": "dddd4444-0000-0000-0000-000000000000",
    "reviewer": "eeee5555-0000-0000-0000-000000000000",
}


@pytest.fixture(autouse=True)
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "repo"
    work.mkdir()
    monkeypatch.chdir(work)
    add_project(work)
    monkeypatch.setattr(fleet_service, "nudge_manager", lambda *a, **k: False)
    return work


def _hook(name: str, work: Path, session: str, **fields: Any) -> str:
    payload = json.dumps({"cwd": str(work), "session_id": session, **fields})
    result = CliRunner().invoke(app, ["hook", name], input=payload)
    assert result.exit_code == 0, result.output
    return result.stdout


def _team(
    monkeypatch: pytest.MonkeyPatch, work: Path, *, label: str = "coder-sky"
) -> dict[int, str]:
    """The fixture's board: coder-sky holds task 4 and sent task 2 to review; another coder's
    task 5 is done; other coders hold task 6 and sent task 7 to review, which coder-sky opened
    with `task show`."""
    monkeypatch.delenv("AISQUARE_BOARD_CONTEXT", raising=False)
    for role, sid in [*OTHERS.items(), ("coder", ME)]:
        with monkeypatch.context() as patch:
            patch.setenv("AISQUARE_ROLE", role)
            _hook("session-start", work, sid, source="startup")
    tasks = {}
    for n, word in enumerate(("one", "two", "three", "four", "five", "six", "seven"), start=1):
        task, _ = team_service.add_task(f"Task {word}", role="coder", session_ref=MANAGER)
        assert task.number == n
        tasks[n] = task.id
    with store_session() as store:
        me = store.get_session(ME)
        assert me is not None
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_sky",
                project_id=me.project_id,
                label=label,
                role="coder",
                pane_id="%1",
                session_id=ME,
                cwd=work,
                created_at=datetime.now(tz=UTC),
            )
        )
    team_service.claim_task(tasks[5], session_ref=OTHERS["coder"])
    team_service.finish_task(tasks[5], session_ref=OTHERS["tester"])
    for n in (6, 7):
        team_service.claim_task(tasks[n], session_ref=OTHERS["coder"])
    team_service.review_task(tasks[7], session_ref=OTHERS["coder"])
    team_service.show_task(tasks[7], session_ref=ME)  # a tell typed into its pane
    for n in (2, 4):
        team_service.claim_task(tasks[n], session_ref=ME)
    team_service.review_task(tasks[2], session_ref=ME)
    team_service.reopen_task(tasks[2], reason="the premise", session_ref=OTHERS["tester"])
    with store_session() as store:
        reopened = store.get_task(tasks[2])
        assert reopened is not None and reopened.claimed_by is None, "reopening clears the claim"
    _hook("user-prompt-submit", work, ME, prompt="go")  # read up to here
    return tasks


def _emit(work: Path, line: dict[str, Any], tasks: dict[int, str]) -> int:
    with store_session() as store:
        me = store.get_session(ME)
        assert me is not None
        stored = store.add_team_event(
            TeamEvent(
                id=new_event_id(),
                project_id=me.project_id,
                session_id=OTHERS[line["by"]] if line["by"] else None,
                kind=line["kind"],
                to_role=line["to"],
                task_id=tasks[line["task"]] if line["task"] else None,
                text=line["text"],
                created_at=datetime.now(tz=UTC),
            )
        )
    return stored.seq


def test_the_fixture_is_read_as_its_own_words_say(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """Every line it must be shown is shown, and no other. One prompt a line: a page's limit
    cannot hide a wrong drop."""
    tasks = _team(monkeypatch, work)
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "relevant")
    wrong = []
    for line in LINES:
        seq = _emit(work, line, tasks)
        shown = f"#{seq} " in _hook("user-prompt-submit", work, ME, prompt="go")
        if shown is not line["keep"]:
            wrong.append((line["why"], line["text"]))
    assert not wrong
    assert sum(line["keep"] for line in LINES) == 22, "the premise: the fixture is whole"


def test_all_still_shows_every_line(monkeypatch: pytest.MonkeyPatch, work: Path) -> None:
    """The control: each line of the fixture is one an agent is shown at all."""
    tasks = _team(monkeypatch, work)
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "all")
    for line in LINES:
        seq = _emit(work, line, tasks)
        assert f"#{seq} " in _hook("user-prompt-submit", work, ME, prompt="go"), line


def test_a_label_that_is_only_a_role_does_not_match_every_text(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """The first tester of a fleet is labelled ``tester``, a word in half of what is written."""
    _team(monkeypatch, work, label="coder")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "relevant")
    other = {"by": "tester", "kind": "note", "to": "manager", "task": None}
    seq = _emit(work, {**other, "text": "The coder of task one is done."}, {})
    assert f"#{seq} " not in _hook("user-prompt-submit", work, ME, prompt="go")


TESTER = "ffff6666-0000-0000-0000-000000000000"


def _tester(monkeypatch: pytest.MonkeyPatch, work: Path) -> str:
    """A tester spawned with no task, as three of nine on rlx's own board were, beside the
    fixture's board; task 4 is in review. Returns task 4's id."""
    tasks = _team(monkeypatch, work)
    team_service.review_task(tasks[4], session_ref=ME)
    with monkeypatch.context() as patch:
        patch.setenv("AISQUARE_ROLE", "tester")
        _hook("session-start", work, TESTER, source="startup")
    with store_session() as store:
        me = store.get_session(TESTER)
        assert me is not None
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_qa",
                project_id=me.project_id,
                label="tester-qa",
                role="tester",
                pane_id="%2",
                session_id=TESTER,
                cwd=work,
                created_at=datetime.now(tz=UTC),
            )
        )
    _hook("user-prompt-submit", work, TESTER, prompt="go")  # read up to here
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "relevant")
    return tasks[4]


def _shown_to_the_tester(work: Path, task: str | None, text: str) -> bool:
    """Whether a coder's note to the manager on ``task`` reaches the tester's next prompt."""
    note = team_service.add_note(text, task_ref=task, to_role="manager", session_ref=ME)
    return f"#{note.seq} " in _hook("user-prompt-submit", work, TESTER, prompt="go")


def test_a_tester_is_shown_the_task_it_was_handed_to_check(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """tester-ms1 (15618): a tester never claims what it checks, and `task next --status review`
    recorded nothing, so the coder's new head and the reviewer's FAIL went by unseen until the
    tester wrote on the task itself."""
    task = _tester(monkeypatch, work)
    assert not _shown_to_the_tester(work, task, "New local head 1a2b3c4."), "the premise"

    handed = team_service.next_task(status="review", session_ref=TESTER)

    assert handed is not None and handed.id == task
    assert _shown_to_the_tester(work, task, "New local head 5d6e7f8, two fixes.")
    assert not _shown_to_the_tester(work, None, "My own branch moved."), "and no more than that"


@pytest.mark.parametrize("to", ["tester-qa", TESTER[:8], TESTER])
def test_a_tester_is_shown_the_task_it_was_told_to_check(
    monkeypatch: pytest.MonkeyPatch, work: Path, to: str
) -> None:
    """Told on the board, by its label or its session's id, with the task on the line."""
    task = _tester(monkeypatch, work)
    told = team_service.add_note("Check this one.", task_ref=task, to_role=to, session_ref=MANAGER)
    assert f"#{told.seq} " in _hook("user-prompt-submit", work, TESTER, prompt="go")

    assert _shown_to_the_tester(work, task, "New local head 5d6e7f8, two fixes.")


def test_a_note_to_a_role_on_a_task_makes_it_no_ones_own(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """The control: a note to every tester names a task for all of them, and none checks it."""
    task = _tester(monkeypatch, work)
    team_service.add_note("Testers: this one is next.", task_ref=task, to_role="tester")
    _hook("user-prompt-submit", work, TESTER, prompt="go")
    assert not _shown_to_the_tester(work, task, "New local head 9a8b7c6.")


@pytest.mark.parametrize(
    ("to", "text"),
    [
        ("tester-qa", "Manager to tester-qa (#4): round 3 is ready."),
        (TESTER[:8], "Please check task 4 as well."),
        (f" {TESTER.upper()} ", "Next for you: #4, then the docs."),
    ],
)
def test_a_tester_is_shown_the_task_a_line_to_it_names(
    monkeypatch: pytest.MonkeyPatch, work: Path, to: str, text: str
) -> None:
    """tester-ms1 (21102): 132 of the 182 notes to a tester on rlx's own board named its task in
    the text alone, and `fleet tell`, which files a note to the label, has no --task."""
    task = _tester(monkeypatch, work)
    team_service.add_note(text, to_role=to, session_ref=MANAGER)
    _hook("user-prompt-submit", work, TESTER, prompt="go")

    assert _shown_to_the_tester(work, task, "New local head 5d6e7f8, two fixes.")


@pytest.mark.parametrize("to", ["tester", "tester-qb", OTHERS["coder"][:8]])
def test_a_task_named_to_others_is_not_the_testers(
    monkeypatch: pytest.MonkeyPatch, work: Path, to: str
) -> None:
    """The control: a line to every tester, or to another agent, that names a task makes it no
    more this tester's than a note to the role on the task does."""
    task = _tester(monkeypatch, work)
    team_service.add_note("Next: #4, then task 4's docs.", to_role=to, session_ref=MANAGER)
    _hook("user-prompt-submit", work, TESTER, prompt="go")

    assert not _shown_to_the_tester(work, task, "New local head 9a8b7c6.")


def test_a_tester_is_shown_the_task_it_opened_to_check(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """A tell typed into a waiting tester's pane leaves no line on the board, and the tester's
    first step is to read the task (MS1 round 3)."""
    task = _tester(monkeypatch, work)
    opened = CliRunner().invoke(app, ["task", "show", "4", "--as", TESTER])
    assert opened.exit_code == 0, opened.output

    assert _shown_to_the_tester(work, task, "New local head 5d6e7f8, two fixes.")


def test_a_task_opened_outside_review_is_not_one_it_checks(
    monkeypatch: pytest.MonkeyPatch, work: Path
) -> None:
    """The control: reading a task that waits for no check takes nothing on."""
    _tester(monkeypatch, work)
    opened = CliRunner().invoke(app, ["task", "show", "1", "--as", TESTER])
    assert opened.exit_code == 0, opened.output

    assert not _shown_to_the_tester(work, team_service.show_task("1").id, "Rebased task one.")


@pytest.mark.parametrize(
    ("status", "shown"),
    [
        ("todo", True),
        ("doing", True),
        ("review", True),
        ("blocked", True),
        ("done", False),
        ("dropped", False),
    ],
)
def test_a_task_added_for_its_role_is_shown_while_the_task_is_open(
    monkeypatch: pytest.MonkeyPatch, work: Path, status: str, shown: bool
) -> None:
    """tester-ms1 (21102): with ``review`` left out of the open statuses every test still
    passed. Another coder's task, added for every coder, reaches this one while it is open."""
    tasks = _team(monkeypatch, work)
    three, other = tasks[3], OTHERS["coder"]
    if status != "todo" and status != "dropped":
        team_service.claim_task(three, session_ref=other)
    if status == "review":
        team_service.review_task(three, session_ref=other)
    elif status == "blocked":
        team_service.block_task(three, reason="waits on CI", session_ref=other)
    elif status == "done":
        team_service.finish_task(three, session_ref=OTHERS["tester"])
    elif status == "dropped":
        team_service.drop_task(three, session_ref=MANAGER)
    assert team_service.show_task(three).status == status, "the premise"
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "relevant")
    add = {"by": "manager", "kind": "task_added", "to": "coder", "task": 3, "text": "Task three"}

    seq = _emit(work, add, tasks)

    assert (f"#{seq} " in _hook("user-prompt-submit", work, ME, prompt="go")) is shown


@pytest.mark.parametrize("to", [ME[:8], ME, f" {ME[:8].upper()} "])
def test_a_cold_reader_is_handed_a_note_sent_to_its_session_id_at_its_turn_end(
    monkeypatch: pytest.MonkeyPatch, work: Path, to: str
) -> None:
    """reviewer-ms1 (14931): ``none``, the reviewer's default, reads no board, but a note to it
    reaches it at its turn's end; one sent to its session's id never did."""
    _team(monkeypatch, work)
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    team_service.add_note("Your round 2 is ready.", to_role=to, session_ref=MANAGER)

    decision = team_service.hook_stop(ME, work)

    assert decision is not None and "Your round 2 is ready." in decision.reason


_PIECES = (
    *("#", "##", "#0", "task ", "TASK ", "tAsK ", "task", "subtask ", "ta\u017fk ", "tas\u212a "),
    *("0", "1", "2", "9", "12", "07", " ", "\t", "\n", "x", "_", "-", "(", "*", "?", "[", "é", "İ"),
)


def test_a_line_names_the_tasks_the_relevant_query_finds() -> None:
    """A line to an agent names the tasks the ``relevant`` query's GLOB would find in its text,
    no more and no fewer: one reader, read in two places (MS1 round 3). Any number the GLOB
    finds is a run of the text's digits, so those are all the numbers to ask it about."""
    import random
    import sqlite3

    from aisquare.core.store import Relevance, _relevant_clause, task_numbers_named

    rng = random.Random(179)
    db = sqlite3.connect(":memory:")
    try:
        for _ in range(4000):
            text = "".join(rng.choice(_PIECES) for _ in range(rng.randint(0, 10)))
            digits = [run for run in "".join(c if c.isdigit() else " " for c in text).split()]
            asked = {
                int(run[i:j])
                for run in digits
                for i in range(len(run))
                for j in range(i + 1, len(run) + 1)
                if run[i] != "0"
            }
            found = set()
            for number in asked:
                clause, params = _relevant_clause(Relevance(numbers=(number,), decisions=False))
                query = f"SELECT 1 FROM (SELECT ? AS text) WHERE 1 {clause}"
                if db.execute(query, (text, *params)).fetchone():
                    found.add(number)
            assert task_numbers_named(text) == found, repr(text)
    finally:
        db.close()


# --- the default -----------------------------------------------------------------------------


def test_coders_and_testers_read_what_concerns_them_by_default() -> None:
    roles = AppConfig().fleet.roles
    assert {name: role.board_context for name, role in roles.items()} == {
        "manager": "all",
        "coder": "relevant",
        "tester": "relevant",
        "reviewer": "none",
        "validator": "all",
        "ui-tester": "all",
        "agent": "all",
    }


def _config(tmp_path: Path, version: int, **contexts: str) -> Path:
    """A config as 0.10.5 saved one with any setting in it: its role tables whole."""
    roles = {role: {"permission_mode": "auto", "board_context": c} for role, c in contexts.items()}
    target = tmp_path / "config.toml"
    target.write_text(
        tomli_w.dumps({"config_version": version, "fleet": {"roles": roles}}), encoding="utf-8"
    )
    return target


def test_a_config_saved_before_gets_the_new_default_once(tmp_path: Path) -> None:
    """0.10.5 wrote ``board_context = "all"`` for every role into any file with a role table,
    chosen or not: kept, the default would have changed for nobody who ever saved a setting."""
    contexts = {"coder": "all", "tester": "all", "validator": "all", "reviewer": "none"}
    target = _config(tmp_path, 3, **contexts)
    loaded = load_config(target)
    read = {role: loaded.fleet.roles[role].board_context for role in contexts}
    assert read == {**contexts, "coder": "relevant", "tester": "relevant"}

    loaded.fleet.roles["coder"].board_context = "all"  # `config set`, after the step
    save_config(loaded, target)
    assert tomllib.loads(target.read_text(encoding="utf-8"))["config_version"] == CONFIG_VERSION
    assert load_config(target).fleet.roles["coder"].board_context == "all", "a choice stays"


def test_a_context_someone_chose_before_is_kept(tmp_path: Path) -> None:
    loaded = load_config(_config(tmp_path, 3, coder="none", tester="relevant"))
    assert loaded.fleet.roles["coder"].board_context == "none"
    assert loaded.fleet.roles["tester"].board_context == "relevant"


def test_a_rollback_reads_its_own_default(tmp_path: Path) -> None:
    """tester-ms1 (15618): a save wrote ``board_context = "relevant"`` into the coder's and the
    tester's tables, which are written whole. Rolled back, 0.10.5 kept it, and read it with its
    narrower filter, which drops what a manager tells everyone. The default lives in code now:
    a save names it only where the person set it."""
    target = _config(tmp_path, 3, coder="all", tester="all", reviewer="none")  # as 0.10.5 saved
    loaded = load_config(target)
    loaded.accounts.switch_at = 70  # any save
    save_config(loaded, target)

    roles = tomllib.loads(target.read_text(encoding="utf-8"))["fleet"]["roles"]
    assert "board_context" not in roles["coder"] and "board_context" not in roles["tester"]
    assert roles["reviewer"]["board_context"] == "none", "every other role's stays whole"
    assert roles["coder"]["permission_mode"] == "auto", "and the rest of the table"
    # 0.10.5 lays each table over its own defaults, where a coder's and a tester's was `all`.
    older = {role: {"board_context": "all", **roles[role]} for role in ("coder", "tester")}
    assert {role: table["board_context"] for role, table in older.items()} == {
        "coder": "all",
        "tester": "all",
    }
    assert load_config(target).fleet.roles["coder"].board_context == "relevant", "this build's"


@pytest.mark.parametrize("context", ["relevant", "all"])
def test_a_context_set_is_written_even_at_the_default(
    tmp_path: Path, context: Literal["relevant", "all"]
) -> None:
    """``config set`` of the default's own value is a choice, and is written (CF1)."""
    target = _config(tmp_path, 3, coder="all")
    loaded = load_config(target)
    loaded.fleet.roles["coder"].board_context = context
    save_config(loaded, target, chosen=["fleet.roles.coder.board_context"])
    roles = tomllib.loads(target.read_text(encoding="utf-8"))["fleet"]["roles"]
    assert roles["coder"]["board_context"] == context
