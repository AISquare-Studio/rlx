"""Splitting a manager (MM1; MM0, 9): the new one gets a brief and a link to the conversation it
was split off, and the one it left is told what is no longer its."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from aisquare.core.store import store_session
from aisquare.models import PROJECT_BOARD, FleetAgent, ManagerBoard, ProjectInfo
from aisquare.services import conversation, managers
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers_add import _run, _starts_at_once, _turn_of, one
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    _hears_its_start,
    _resumable,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)

__all__ = [
    "_starts_at_once",
    "claude_box",
    "claude_on_path",
    "one",
    "pair",
    "project",
    "repo",
    "tmux",
]

pytestmark = pytest.mark.usefixtures("claude_box")


def _said(who: str, text: str) -> str:
    content: object = text if who == "user" else [{"type": "text", "text": text}]
    return json.dumps(
        {
            "type": who,
            "timestamp": "2026-12-24T10:00:00Z",
            "message": {"role": who, "content": content},
        }
    )


def _talked(row: FleetAgent, tmp_path: Path, *turns: tuple[str, str]) -> Path:
    """``row`` has had this conversation, on disk where its own hook said."""
    path = _resumable(row, tmp_path)
    path.write_text("".join(_said(*turn) + "\n" for turn in turns), encoding="utf-8")
    return path


def _board(project: ProjectInfo, name: str) -> ManagerBoard:
    with store_session() as store:
        return next(board for board in store.manager_boards(project.id) if board.name == name)


SPLIT = ("fleet", "spawn", "manager", "--label", "guide", "--work", "The user guide")


# --- with a brief ----------------------------------------------------------------------------


def test_a_split_gets_its_brief_and_a_link_to_the_conversation_as_it_was(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = _talked(one, tmp_path, ("user", "write a guide"), ("assistant", "the outline is agreed"))
    then = kept.stat().st_size
    code, said = _run(
        project, monkeypatch, *SPLIT, "--split-from", "manager", "--brief", "Chapter 3 is next."
    )
    assert code == 0, said
    board = _board(project, "guide")
    assert (board.split_from, board.split_session, board.split_end) == (
        "manager",
        one.session_id,
        then,
    )
    assert (board.work, board.brief) == ("The user guide", "The user guide\n\nChapter 3 is next.")

    # What was said since is not in it: the link is to the conversation at the split.
    with kept.open("a", encoding="utf-8") as more:
        more.write(_said("user", "now something else entirely") + "\n")
    link = managers.split_link(project, board)
    assert link is not None and f"--before {then}" in link
    page = conversation.read_conversation(
        project, one.session_id or "", before=board.split_end
    ).page
    assert "the outline is agreed" in "\n".join(page.lines)
    assert "something else entirely" not in "\n".join(page.lines)


def test_the_new_manager_is_told_all_that_first_and_again_at_every_start(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _talked(one, tmp_path, ("user", "write a guide"))
    seen: list[str] = []
    now = fleet_service._first_words

    def words(*args: object, **how: object) -> str:
        seen.append(now(*args, **how))  # type: ignore[arg-type]
        return seen[-1]

    monkeypatch.setattr(fleet_service, "_first_words", words)
    new = fleet_service.add_manager(
        project, "guide", "The user guide", split_from="manager", brief="Chapter 3 is next."
    ).agent
    pack = _hears_its_start(new, project, monkeypatch, "compact")
    for told in (seen[0], pack):
        assert "The user guide" in told and "Chapter 3 is next." in told
        assert "manager's conversation up to the split" in told
        assert f"fleet conversation --project {project.codename or ''}" in told.replace("  ", " ")
    assert "split off manager" in seen[0]
    assert "asked to send you" not in seen[0], "it has its brief: nothing more is coming"


def test_the_manager_it_left_is_told_and_no_other(
    pair: Pair, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.add_manager(
        pair.project, "guide", "The user guide", split_from="docs", brief="Chapter 3."
    )
    assert pair.nudged() == ["docs"]
    with store_session() as store:
        told = next(e for e in store.recent_events(pair.project.id, limit=5) if e.to_role == "docs")
    assert (told.kind, told.manager, told.session_id) == ("note", PROJECT_BOARD, None)
    assert "guide was split off you" in told.text and "The user guide" in told.text
    assert "task move <number> --to guide" in told.text
    assert "it has its brief" in told.text


# --- with none -------------------------------------------------------------------------------


def test_with_no_brief_it_starts_at_once_and_the_manager_it_left_writes_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(pair.project, monkeypatch, *SPLIT, "--split-from", "docs")
    assert code == 0 and "asked to send it what it needs to know" in said, said
    assert pair.nudged() == ["docs"]
    with store_session() as store:
        told = next(e for e in store.recent_events(pair.project.id, limit=5) if e.to_role == "docs")
    assert "it waits for what it needs to know" in told.text and "--to guide" in told.text

    new = pair.now()["guide"]
    _hears_its_start(new, pair.project, monkeypatch)
    _at_rest(new, pair.tmux)
    pair.read_all()
    team_service.add_note(
        "The outline is agreed.", to_role="guide", session_ref=pair.docs.session_id
    )
    assert pair.nudged() == ["guide"], "the brief wakes the one that waits for it"


@pytest.mark.parametrize(
    ("work", "brief", "waits"),
    [
        ("The user guide", None, True),
        ("The user guide", "  ", True),
        ("The user guide", "Chapter 3 is next.", False),
        ("The user guide\n\nChapter 3 is next, in plain words.", None, False),
    ],
)
def test_it_waits_only_where_nobody_said_more_than_one_line(
    work: str, brief: str | None, waits: bool
) -> None:
    split = managers.part_of(work, brief, "manager")
    added = managers.part_of(work, brief)
    assert split is not None and added is not None
    assert (split.work, split.waits, added.waits) == ("The user guide", waits, False)


# --- asked of the manager itself -------------------------------------------------------------


def test_a_manager_told_by_its_person_splits_itself(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    _turn_of(pair.docs, "human:typed")
    split = (*SPLIT, "--split-from", "docs", "--brief", "Chapter 3.")
    code, said = _run(pair.project, monkeypatch, *split, "--as", pair.docs.session_id or "")
    assert code == 0, said
    assert "guide has that part from here on" in said and "task move" in said
    assert pair.nudged() == [], "it was told by the command it ran"
    assert _board(pair.project, "guide").split_from == "docs"


def test_and_none_does_it_unasked(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    _turn_of(pair.docs, "agent:nudge")
    split = (*SPLIT, "--split-from", "docs", "--brief", "Chapter 3.")
    code, said = _run(pair.project, monkeypatch, *split, "--as", pair.docs.session_id or "")
    assert code != 0 and "a person's decision" in said
    assert "guide" not in pair.now()


# --- the tasks of that part ------------------------------------------------------------------


def test_the_manager_it_left_hands_it_the_tasks_of_that_part(pair: Pair) -> None:
    fleet_service.add_manager(
        pair.project, "guide", "The user guide", split_from="docs", brief="Chapter 3."
    )
    task, _ = team_service.add_task("write chapter 3", session_ref=pair.docs.session_id)
    theirs, _ = team_service.add_task("the parser", session_ref=pair.manager.session_id)
    pair.tmux.typed.clear()
    moved = team_service.move_task(task.id, to="guide", session_ref=pair.docs.session_id)
    assert moved.manager == "guide"
    with pytest.raises(managers.NotYours, match="gives no task to another"):
        team_service.move_task(theirs.id, to="guide", session_ref=pair.manager.session_id)
    back, _ = team_service.add_task("chapter 4", session_ref=pair.docs.session_id)
    team_service.move_task(back.id, to="guide")
    new = pair.now()["guide"]
    with pytest.raises(managers.NotYours, match="gives no task to another"):
        team_service.move_task(back.id, to="docs", session_ref=_seated(pair, new))


def _seated(pair: Pair, row: FleetAgent) -> str:
    _hears_its_start(row, pair.project, pair.monkeypatch)
    assert row.session_id is not None
    return row.session_id


# --- refused, and nothing to link ------------------------------------------------------------


def test_there_is_a_manager_to_split_off_or_it_is_refused(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(project, monkeypatch, *SPLIT, "--split-from", "docs")
    assert code != 0 and "has no other manager called 'docs'" in said and "manager" in said
    code, said = _run(
        project, monkeypatch, "fleet", "spawn", "manager", "--label", "guide", "--brief", "x"
    )
    assert code == 2 and "go with --work" in said
    assert managers.boards(project) == []


def test_a_conversation_that_is_not_there_is_no_link(one: FleetAgent, project: ProjectInfo) -> None:
    fleet_service.add_manager(project, "guide", "The guide", split_from="manager", brief="All.")
    board = _board(project, "guide")
    assert (board.split_from, board.split_session) == ("manager", None)
    assert managers.split_link(project, board) is None


# --- reading it ------------------------------------------------------------------------------


def test_a_conversation_is_read_a_page_at_a_time_the_newest_first(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _talked(one, tmp_path, *(("user", f"message number {n}") for n in range(1, 7)))
    code, said = _run(project, monkeypatch, "fleet", "conversation", "manager", "--limit", "2")
    assert code == 0, said
    assert "number 6" in said and "number 5" in said and "number 4" not in said
    before = said.split("--before ")[1].split()[0]
    code, said = _run(
        project, monkeypatch, "fleet", "conversation", "manager", "--limit", "9", "--before", before
    )
    assert code == 0 and "number 4" in said and "number 1" in said and "number 5" not in said
    assert "This is where it starts" in said


def test_a_key_in_it_is_not_shown(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = "sk-ant-" + "api03-" + "a1B2" * 20
    _talked(one, tmp_path, ("user", f"use {key} for it"))
    code, said = _run(project, monkeypatch, "fleet", "conversation", "manager")
    assert code == 0 and "for it" in said
    assert key not in said and key[:24] not in said


def test_only_a_conversation_of_this_project_is_read(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(project, monkeypatch, "fleet", "conversation", "nobody")
    assert code != 0 and "is called 'nobody'" in said
    code, said = _run(project, monkeypatch, "fleet", "conversation", "manager")
    assert code != 0 and "no conversation of manager is kept" in said
    other = project.model_copy(update={"id": "prj_other"})
    with pytest.raises(conversation.NoConversation, match="another project's"):
        conversation.read_conversation(other, one.session_id or "")


def test_a_path_that_an_agent_with_a_sandbox_wrote_is_not_followed(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path
) -> None:
    """Codex keeps its own tools from other files: a path only its session says, which they
    could have written, would have rlx read one of those for it."""
    talk = tmp_path / "talk.jsonl"
    talk.write_text(_said("user", "hello") + "\n", encoding="utf-8")
    with store_session() as store:
        store.set_transcript_path(one.session_id or "", str(talk))
    assert conversation.read_conversation(project, "manager").page.lines, "Claude Code's is read"
    with store_session() as store:
        for table, column in (("team_session", "id"), ("fleet_agent", "session_id")):
            store._conn.execute(  # type: ignore[attr-defined]
                f"UPDATE {table} SET agent = 'codex' WHERE {column} = ?", (one.session_id,)
            )
        store._conn.commit()  # type: ignore[attr-defined]
    with pytest.raises(conversation.NoConversation):
        conversation.read_conversation(project, "manager")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no named pipe in a folder")
def test_a_pipe_where_the_conversation_should_be_holds_nobody_up(
    one: FleetAgent, project: ProjectInfo, tmp_path: Path
) -> None:
    kept = _talked(one, tmp_path, ("user", "hello"))
    kept.unlink()
    if sys.platform != "win32":
        os.mkfifo(kept)
    with pytest.raises(conversation.NoConversation):
        conversation.read_conversation(project, "manager")
