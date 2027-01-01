"""A note's wake that waits for an agent at a question, and the no its manager gives there
(``services.questions``, ``team.wake_for_notes``): the words go in, and the note is not lost."""

from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_questions import (  # noqa: F401 - fixtures, by name
    WORDS,
    Answers,
    answers,
    claude_box,
    claude_on_path,
    clock,
    pair,
    panes,
    project,
    repo,
    tmux,
    typed_first_lines,
)

NOTE = "the new head is up, please read it again"


def test_a_note_that_came_at_a_question_is_read_after_the_no(answers: Answers) -> None:  # noqa: F811
    row = answers.asks()
    answers.look()
    team_service.add_note(NOTE, to_role="coder-1", cwd=answers.project.root)
    fleet_service.retry_deferred_nudges()
    assert answers.typed() == [], "nothing is typed at a question"

    answers.gives_way()
    answers.no(WORDS)
    assert answers.typed()[:1] == [WORDS]
    fleet_service.retry_deferred_nudges()
    assert len(answers.typed()) <= 2, "one wake for the note, if any"
    assert row.session_id is not None and row.cwd is not None
    assert NOTE in team_service.hook_prompt_heartbeat(row.session_id, row.cwd)
    before = answers.typed()
    fleet_service.retry_deferred_nudges()
    assert answers.typed() == before
