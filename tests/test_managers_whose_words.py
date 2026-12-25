"""Whose words started a manager's turn (MM1; MM0, 8): only what a person wrote is theirs, and
only in a turn it started may the manager do what a person decides. What rlx writes itself is
not, whoever ran the command and whatever the turn is recorded as; nor what another agent wrote.
Each prompt here is what rlx put into the agent, handed to the agent's own prompt hook."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from aisquare.cli.ui.views.captain import WHAT_IS_UP, _send_whats_up
from aisquare.cli.ui.views.doctor import ask_text
from aisquare.core import prompt_origin
from aisquare.core.store import store_session
from aisquare.models import CheckStatus, DoctorCheck, FleetAgent
from aisquare.services import come_back, delivery, hooks, managers, quit_choices, remote_actions
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from aisquare.services.captain import actions, brain
from aisquare.services.captain import state as captain_state
from tests.test_managers_add import _run, _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _after_a_crash,
    _at_rest,
    _paused_and_resumed,
    _restarted,
    _restarted_fresh,
    _resumable,
    _resumed,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as

__all__ = [
    "_starts_at_once",
    "claude_box",
    "claude_on_path",
    "pair",
    "project",
    "repo",
    "tmux",
]

pytestmark = pytest.mark.usefixtures("claude_box")

ASKED = "Add a manager for the API, please."
LONG = "Add a manager for the API.\nIt takes the routes.\n\tThen the tests.\nTell me when it runs."


@contextmanager
def _in_its_window(row: FleetAgent) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", row.id)
        inside.setenv("AISQUARE_ROLE", row.role)
        if row.role == fleet_service.CAPTAIN_ROLE:
            inside.setenv("AISQUARE_TEAM_HUB", str(captain_state.home_project().root))
        yield


def _submits(row: FleetAgent, text: str) -> None:
    """``row``'s agent takes ``text`` as its prompt, and its hook says so to rlx."""
    with _in_its_window(row):
        hooks.prompt_submitted(text, row.cwd, session_id=row.session_id)


def _first_line(row: FleetAgent) -> str:
    """What ``row`` was started with, as its launch reads it."""
    return (delivery.prompts_dir() / f"{row.id}.txt").read_text(encoding="utf-8")


def _folded(text: str) -> str:
    """``text`` as Claude Code submits a long paste."""
    return f'<pasted_content id="9ece">\n{text}\n</pasted_content id="9ece">'


def _typed_into(pair: Pair, row: FleetAgent) -> str:
    """The one text that was typed at ``row``'s prompt."""
    [text] = [text for pane, how, text in pair.tmux.typed if pane == row.pane_id and how != "key"]
    return text


def _may(row: FleetAgent) -> bool:
    """Whether ``row``, a manager, may do now what only a person decides."""
    with store_session() as store:
        return managers.asked_by_a_person(store, row.session_id)


def _recorded(row: FleetAgent) -> str | None:
    """What ``row``'s newest turn is recorded as, for the weekly report."""
    with store_session() as store:
        return store.turn_metrics(session_id=row.session_id, limit=1)[0].origin


# --- rlx's own first line --------------------------------------------------------------------


def _quit_and_back(pair: Pair, label: str, tmp_path: Path) -> None:
    """Stop agents and quit rlx, then its next start."""
    row = pair.now()[label]
    _resumable(row, tmp_path)
    fleet_service.pause_agent(pair.project, label, agent_id=row.id)
    result = quit_choices.bring_back([come_back.Kept(row.id, row.project_id, label, row.role)])
    assert (result.back, result.failed) == (1, [])


def _shut_down_and_back(pair: Pair, label: str, tmp_path: Path) -> None:
    row = pair.now()[label]
    _resumable(row, tmp_path)
    fleet_service.stop(pair.project, label)
    kept = come_back.Kept(row.id, row.project_id, label, row.role, paused=False)
    assert quit_choices.bring_back([kept]).back == 1


def _stopped_and_started(pair: Pair, label: str, tmp_path: Path) -> None:
    fleet_service.stop(pair.project, label)
    code, said = _as(pair, "a person", "fleet", "restart", label, "--fresh")
    assert code == 0, said


@pytest.mark.parametrize(
    "again",
    [
        _restarted,
        _restarted_fresh,
        _resumed,
        _after_a_crash,
        _paused_and_resumed,
        _quit_and_back,
        _shut_down_and_back,
        _stopped_and_started,
    ],
)
def test_the_line_rlx_starts_a_manager_with_is_no_persons(
    again: Callable[[Pair, str, Path], None], pair: Pair, tmp_path: Path
) -> None:
    """A person ran the command, and is said to have in the report as ever. They wrote nothing."""
    again(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, _first_line(docs))
    assert _recorded(docs) == "human:spawn"
    assert not _may(docs)
    code, said = _as(
        pair, "docs", "fleet", "spawn", "manager", "--label", "api", "--work", "the API"
    )
    assert code != 0 and "a person's decision" in said, said
    _submits(docs, ASKED)
    assert _may(docs)


@pytest.mark.parametrize("again", [_restarted, _restarted_fresh, _paused_and_resumed])
def test_that_line_is_no_persons_when_nothing_is_known_of_it(
    again: Callable[[Pair, str, Path], None], pair: Pair, tmp_path: Path
) -> None:
    """It stood behind a start dialog for an hour, and what says who wrote it is gone: a text
    nobody spoke for reads as typed, and the first one an agent takes is what it was given."""
    again(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    for marker in prompt_origin.origin_markers_dir().glob("*.json"):
        marker.unlink()
    _submits(docs, _first_line(docs))
    assert not _may(docs)
    _submits(docs, ASKED)
    assert _may(docs), "the next is theirs"


def test_the_brief_a_manager_is_added_with_asks_for_no_other(pair: Pair) -> None:
    code, said = _as(
        pair, "a person", "fleet", "spawn", "manager", "--label", "api", "--work", "the API"
    )
    assert code == 0, said
    api = _at_rest(pair.now()["api"], pair.tmux)
    _submits(api, _first_line(api))
    assert not _may(api)


def test_a_task_a_manager_is_started_on_is_no_message_of_a_persons(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.stop(pair.project, "docs")
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    code, said = _run(
        pair.project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs",
        "--task", task.id,
    )  # fmt: skip
    assert code == 0, said
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    assert "the guide" in _first_line(docs)
    _submits(docs, _first_line(docs))
    assert not _may(docs)


# --- a person's own words, by each of their doors ----------------------------------------------


@pytest.mark.parametrize("with_a_task", [False, True])
def test_the_prompt_a_person_starts_a_manager_with_is_theirs(
    with_a_task: bool, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.stop(pair.project, "docs")
    task, _ = team_service.add_task("the guide", session_ref=pair.docs.session_id)
    code, said = _run(
        pair.project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs",
        "--prompt", LONG, *(("--task", task.id) if with_a_task else ()),
    )  # fmt: skip
    assert code == 0, said
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, _first_line(docs))
    assert _may(docs)


def test_a_prompt_among_the_agents_own_arguments_is_theirs_once(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A restart gives the agent the arguments it was started with, that prompt among them."""
    fleet_service.stop(pair.project, "docs")
    code, said = _run(
        pair.project, monkeypatch, "fleet", "spawn", "manager", "--label", "docs", "--", ASKED
    )
    assert code == 0, said
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, ASKED)
    assert _may(docs)
    _resumed(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, ASKED)
    assert not _may(docs)


@pytest.mark.parametrize("text", [ASKED, LONG])
@pytest.mark.parametrize("folds", [False, True])
@pytest.mark.parametrize(("who", "may"), [("a person", True), ("coder-2", False)])
def test_a_tell_is_whoever_wrote_its(
    who: str, may: bool, folds: bool, text: str, pair: Pair
) -> None:
    """Also one that Claude Code folds as it is pasted: an agent's of four lines read as a
    person's typing."""
    code, said = _as(pair, who, "fleet", "tell", "docs", text)
    assert code == 0, said
    typed = _typed_into(pair, pair.docs)
    _submits(pair.docs, _folded(typed) if folds else typed)
    assert _may(pair.docs) is may
    assert _recorded(pair.docs) == ("human:tell" if may else "agent:tell")


def test_a_tell_under_a_sessions_name_is_that_sessions(pair: Pair) -> None:
    its = pair.writer.session_id or ""
    code, said = _as(pair, "a person", "fleet", "tell", "docs", ASKED, "--as", its)
    assert code == 0, said
    _submits(pair.docs, _typed_into(pair, pair.docs))
    assert not _may(pair.docs)


def test_what_a_person_types_or_pastes_themselves_is_theirs(pair: Pair) -> None:
    for text in (ASKED, _folded(LONG), "/review the API"):
        _submits(pair.docs, text)
        assert _may(pair.docs), text


def test_the_phones_tell_is_its_holders(pair: Pair) -> None:
    remote_actions._human_tell(pair.project, "docs", ASKED, None)
    _submits(pair.docs, _typed_into(pair, pair.docs))
    assert _may(pair.docs)


# --- what rlx or another agent wrote ------------------------------------------------------------


def _doctor(pair: Pair) -> str:
    """The Doctor view's Ask manager: a person pressed it, rlx wrote it."""
    check = DoctorCheck(
        name="hooks", status=CheckStatus.warn, detail="old", fix="rlx refresh-hooks"
    )
    fleet_service.tell(pair.project, "docs", ask_text(check))
    return _typed_into(pair, pair.docs)


def _persona(pair: Pair) -> str:
    fleet_service.attach_persona(pair.project, "docs", "skeptic")
    [text] = [text for _, how, text in pair.tmux.typed if how != "key" and "skeptic" in text]
    return text


def _news(pair: Pair) -> str:
    team_service.add_note("read this", to_role="docs", session_ref=pair.manager.session_id)
    return _typed_into(pair, pair.docs)


def _from_another_session(pair: Pair) -> str:
    return f'<cross-session-message from="api">\n{ASKED}\n</cross-session-message>'


def _task_notice(pair: Pair) -> str:
    return "<task-notification>\nthe build is done\n</task-notification>"


@pytest.mark.parametrize("written", [_doctor, _persona, _news, _from_another_session, _task_notice])
def test_what_no_person_wrote_is_no_persons(written: Callable[[Pair], str], pair: Pair) -> None:
    _submits(pair.docs, written(pair))
    assert not _may(pair.docs)


def test_the_next_turn_is_no_persons_any_more(pair: Pair) -> None:
    """What they wrote started one turn: not the one a wake starts after it."""
    _submits(pair.docs, ASKED)
    hooks.turn_stopped(pair.project.root, session_id=pair.docs.session_id, last_message="Done.")
    assert not _may(pair.docs)
    _submits(pair.docs, _news(pair))
    assert not _may(pair.docs)


# --- through the captain -----------------------------------------------------------------------


@pytest.fixture
def captain(pair: Pair) -> FleetAgent:
    """The captain, running, and its Actions called from its own window."""
    home = captain_state.home_project()
    brain.brain_dir().mkdir(parents=True, exist_ok=True)
    row = fleet_service.spawn(
        home, fleet_service.CAPTAIN_ROLE, label=fleet_service.CAPTAIN_LABEL, cwd=brain.brain_dir()
    ).agent
    with _in_its_window(row):
        team_service.hook_session_start(row.session_id or "", row.cwd, "startup")
    _at_rest(row, pair.tmux)
    pair.tmux.typed.clear()
    return row


def _captain_does(pair: Pair, captain: FleetAgent, how: str, text: str) -> str:
    """The captain passes ``text`` on to docs: what docs' prompt then is."""
    with _in_its_window(captain):
        if how == "tell":
            json.loads(actions.tell(pair.project.id, "docs", text))
        else:
            json.loads(actions.paste(pair.project.id, "docs", text, submit=True))
    return _typed_into(pair, pair.docs)


@pytest.mark.needs_captain
@pytest.mark.parametrize("how", ["tell", "paste"])
def test_what_the_captain_passes_on_is_the_owners_in_a_turn_they_wrote(
    how: str, captain: FleetAgent, pair: Pair
) -> None:
    """As its spawn is (MM1): the owner has just written, in that turn."""
    _submits(captain, "tell docs to add a manager for the API")
    _submits(pair.docs, _captain_does(pair, captain, how, ASKED))
    assert _may(pair.docs)


def _no_turn(captain: FleetAgent) -> None:
    pass


def _over(captain: FleetAgent) -> None:
    _submits(captain, "good morning")
    with _in_its_window(captain):
        hooks.turn_stopped(captain.cwd, session_id=captain.session_id, last_message="Yes?")


def _by_a_notice(captain: FleetAgent) -> None:
    _over(captain)
    _submits(captain, "<task-notification>\nthe build is done\n</task-notification>")


@pytest.mark.needs_captain
@pytest.mark.parametrize("how", ["tell", "paste"])
@pytest.mark.parametrize("turn", [_no_turn, _over, _by_a_notice])
def test_what_the_captain_says_of_itself_is_its_own(
    turn: Callable[[FleetAgent], None], how: str, captain: FleetAgent, pair: Pair
) -> None:
    turn(captain)
    _submits(pair.docs, _captain_does(pair, captain, how, ASKED))
    assert not _may(pair.docs)


@pytest.mark.needs_captain
def test_whats_up_is_a_press_and_not_the_owners_words(
    captain: FleetAgent, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(brain, "send", lambda text: None)
    _send_whats_up()
    began = prompt_origin.began_by(WHAT_IS_UP)
    assert began == (prompt_origin.HUMAN_TYPED, False)
    _send_whats_up()
    _submits(captain, WHAT_IS_UP)
    _submits(pair.docs, _captain_does(pair, captain, "tell", ASKED))
    assert not _may(pair.docs)
