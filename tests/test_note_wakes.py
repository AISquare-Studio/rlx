"""NW1: a note to one agent reaches it, whatever it is doing, and wakes it where it waits.

- At its prompt, an agent whose board context is ``none`` (a reviewer's default) is handed the
  notes addressed to it and nothing else. Its read mark moved past them unread before.

Driven as ``tests/test_delivery_guards.py`` drives the fleet, with its fake tmux and its boxes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo, TeamSession
from aisquare.services import team as team_service
from tests import test_delivery_guards as guards
from tests.test_fleet_service import FakeTmux

tmux = guards.tmux
clock = guards.clock
claude_on_path = guards.claude_on_path
repo = guards.repo
project = guards.project
typed_first_lines = guards.typed_first_lines

THE_NOTE = "the new head is up, please read it again"


def _post(
    project: ProjectInfo, text: str, *, to: str | None, kind: str = "note", by: str | None = None
) -> None:
    team_service.add_note(text, kind=kind, to_role=to, session_ref=by, cwd=project.root)


def _session(agent: FleetAgent) -> TeamSession:
    assert agent.session_id is not None
    with store_session() as store:
        session = store.get_session(agent.session_id)
    assert session is not None
    return session


def _prompt(agent: FleetAgent, project: ProjectInfo) -> str:
    assert agent.session_id is not None
    return team_service.hook_prompt_heartbeat(agent.session_id, project.root)


# --- at its prompt --------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["note", "question", "decision", "result"])
def test_a_reader_of_no_board_is_handed_the_note_to_it_at_its_prompt(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    """A reviewer reads no board (``none``). A note to its label showed at no prompt, and the
    prompt moved its read mark past it: it was never read at all."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    _post(project, "PASS: verified", to=None, kind="result")
    _post(project, THE_NOTE, to=reviewer.label, kind=kind)
    _post(project, "the API moved to v2", to=None, kind="decision")

    handed = _prompt(reviewer, project)

    assert THE_NOTE in handed
    assert "PASS: verified" not in handed and "moved to v2" not in handed, "nothing else"
    assert f"You are {reviewer.label}: what is addressed to {reviewer.label}" in handed
    assert THE_NOTE not in _prompt(reviewer, project), "once"


def test_it_is_found_behind_many_lines_for_its_role(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked for in the query: tasks added for its role name the role too, and a page of them
    would hide the note and take the read mark past it."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    with store_session() as store:
        for n in range(60):
            team_service._emit(store, project.id, "task_added", f"check {n}", to_role="reviewer")
    _post(project, THE_NOTE, to=reviewer.label)

    handed = _prompt(reviewer, project)

    assert THE_NOTE in handed and "check 5" not in handed


def test_more_notes_than_a_page_are_all_read_in_the_end(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read mark moves past a note only once it was shown."""
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    many = [f"finding number {n}." for n in range(team_service._DELTA_LIMIT * 2 + 1)]
    for text in many:
        _post(project, text, to=reviewer.label)

    handed = [_prompt(reviewer, project) for _ in range(3)]

    assert [text for text in many if not any(text in each for each in handed)] == []
    assert _prompt(reviewer, project) == ""


def test_with_nothing_for_it_the_prompt_is_silent_and_the_read_mark_moves(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    reviewer = guards._waiting(tmux, project, "reviewer")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", "none")
    _post(project, "for another", to="somebody-else")
    _post(project, "for everyone", to=None)

    assert _prompt(reviewer, project) == ""
    with store_session() as store:
        newest = store.latest_seq(project.id)
    assert _session(reviewer).cursor == newest


@pytest.mark.parametrize("context", ["relevant", "all"])
def test_a_reader_of_the_board_is_told_which_name_is_its_own(
    tmux: FakeTmux,
    claude_on_path: Path,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
    context: str,
) -> None:
    coder = guards._waiting(tmux, project, "coder")
    monkeypatch.setenv("AISQUARE_BOARD_CONTEXT", context)
    _post(project, "the API moved to v2", to=None, kind="decision")
    assert "You are" not in _prompt(coder, project), "only with a note to it"
    _post(project, THE_NOTE, to=coder.label)

    handed = _prompt(coder, project)

    assert THE_NOTE in handed and f"You are {coder.label}: what is addressed to" in handed
