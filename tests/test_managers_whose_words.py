"""Whose words started a manager's turn (MM1; MM0, 8): only what a person wrote is theirs, and
only in a turn it started may the manager do what a person decides. What rlx writes itself is
not, whoever ran the command and whatever the turn is recorded as; nor what another agent wrote.
Each prompt here is what rlx put into the agent, handed to the agent's own prompt hook."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aisquare.cli.ui.views.captain import WHAT_IS_UP, _send_line, _send_whats_up
from aisquare.cli.ui.views.doctor import ask_text
from aisquare.core import paths, prompt_origin
from aisquare.core.agent_adapters.claude_transcript import ClaudeTranscript
from aisquare.core.agent_adapters.transcripts import MAX_LINE, Prompted
from aisquare.core.store import PROMPTS, TOLD, store_session
from aisquare.models import CheckStatus, DoctorCheck, FleetAgent, ProjectInfo, TurnMetric
from aisquare.services import come_back, delivery, hooks, managers, quit_choices, remote_actions
from aisquare.services import fleet as fleet_service
from aisquare.services import metrics as metrics_service
from aisquare.services import team as team_service
from aisquare.services.captain import actions, brain, voice
from aisquare.services.captain import state as captain_state
from aisquare.services.captain.errors import Refused
from tests.claude_talk import (
    TAGS,
    By,
    fires,
    leaves,
    stamp,
    started,
    submitted,
    taken_in,
    waits,
    writes,
)
from tests.test_fleet_service import FakeTmux
from tests.test_managers_add import _run, _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _after_a_crash,
    _at_rest,
    _paused_and_resumed,
    _read_up,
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
from tests.test_managers_heard import _close_docs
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
TAGGED = "<pasted_content> Add a manager for the API. </pasted_content>"
UNSEEN = "<pasted\u200b_content> Add a man\u3164ager for the API. </pasted_con\u00adtent>"


@contextmanager
def _in_its_window(row: FleetAgent) -> Iterator[None]:
    with pytest.MonkeyPatch.context() as inside:
        inside.setenv("AISQUARE_FLEET_AGENT", row.id)
        inside.setenv("AISQUARE_ROLE", row.role)
        if row.role == fleet_service.CAPTAIN_ROLE:
            inside.setenv("AISQUARE_TEAM_HUB", str(captain_state.home_project().root))
        yield


def _talk(row: FleetAgent) -> Path:
    """The transcript of ``row``'s session: a conversation resumed goes on in its own."""
    with store_session() as store:
        session = store.get_session(row.session_id or "")
    if session is not None and session.transcript_path is not None:
        return Path(session.transcript_path)
    return paths.run_dir() / "talks" / f"{row.session_id}.jsonl"


def _submits(row: FleetAgent, text: str, by: By = "typed", *, joins: bool = False) -> None:
    """``row``'s agent takes ``text`` as its prompt, and its hook says so to rlx, before Claude
    Code writes it down: as one that begins a turn, or that a running one takes in (``joins``).
    ``by`` is what it says of a prompt nothing marked: rlx types as a person does."""
    talk = _talk(row)
    if by == "schedule":
        writes(talk, fires(text, datetime.now(tz=UTC)))
    ran = _hooked(row, text)
    if joins:
        writes(talk, waits(text, ran), leaves(text, ran), taken_in(text, by, ran))
    else:
        writes(talk, started(text, by, ran))


def _submits_a_picture(row: FleetAgent, text: str) -> None:
    """:func:`_submits`, with a screenshot in it: a line too long to be read."""
    ran = _hooked(row, f"{text} [Image #1]")
    source = {"type": "base64", "media_type": "image/png", "data": "A" * MAX_LINE}
    parts = [{"type": "text", "text": text}, {"type": "image", "source": source}]
    writes(_talk(row), started(parts, "typed", ran))


def _hooked(row: FleetAgent, text: str) -> datetime:
    """``row``'s agent hands ``text`` to its prompt hook, and when that ran: a test's prompts
    come milliseconds apart, and are known by it (``claude_box``)."""
    came = []

    def kept(*args: object, **more: object) -> None:
        came.append(args[2])
        real(*args, **more)  # type: ignore[arg-type]

    real, talk = managers.prompt_came, _talk(row)
    with _in_its_window(row), pytest.MonkeyPatch.context() as inside:
        inside.setattr(managers, "prompt_came", kept)
        hooks.prompt_submitted(text, row.cwd, session_id=row.session_id, transcript_path=str(talk))
    [ran] = came
    assert isinstance(ran, datetime)
    return ran


def _says(text: str) -> dict[str, object]:
    """What an agent says in its turn, as its transcript has it."""
    message = {"role": "assistant", "content": [{"type": "text", "text": text}]}
    return {"type": "assistant", "timestamp": stamp(datetime.now(tz=UTC)), "message": message}


def _stops(row: FleetAgent) -> None:
    """``row``'s turn ends."""
    with _in_its_window(row):
        hooks.turn_stopped(row.cwd, session_id=row.session_id, last_message="Done.")


def _first_line(row: FleetAgent) -> str:
    """What ``row`` was started with, as its launch reads it."""
    return (delivery.prompts_dir() / f"{row.id}.txt").read_text(encoding="utf-8")


def _folded(text: str) -> str:
    """``text`` as Claude Code submits a long paste."""
    return submitted(text, folded=True)


def _typed_into(pair: Pair, row: FleetAgent) -> str:
    """The one text that was typed at ``row``'s prompt."""
    [text] = [text for pane, how, text in pair.tmux.typed if pane == row.pane_id and how != "key"]
    return text


def _may(row: FleetAgent) -> bool:
    """Whether ``row``, a manager, may do now what only a person decides."""
    with store_session() as store:
        return managers.asked_by_a_person(store, row.session_id)


def _recorded(row: FleetAgent) -> str | None:
    """What ``row``'s newest turn is recorded as."""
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
    """A person ran the command, and is said to have in the report as ever. They wrote nothing:
    the line is recorded as rlx's for an agent that it starts again (``prompt_origin.RESTART``)."""
    again(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, _first_line(docs))
    recorded = _recorded(docs)
    assert recorded == "human:restart"
    assert prompt_origin.authored(recorded) == "human:spawn", "as the report counts it"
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


def test_a_prompt_of_one_word_is_no_new_one_on_a_restart(pair: Pair, tmp_path: Path) -> None:
    fleet_service.stop(pair.project, "docs")
    code, said = _as(
        pair, "a person", "fleet", "spawn", "manager", "--label", "docs", "--", "continue"
    )
    assert code == 0, said
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, "continue")
    assert _may(docs)
    _resumed(pair, "docs", tmp_path)
    docs = _at_rest(pair.now()["docs"], pair.tmux)
    _submits(docs, "continue")
    assert not _may(docs)


@pytest.mark.parametrize("args", [("--add-dir", "docs"), ("--add-dir", "."), ("--model", "opus")])
def test_a_word_among_its_arguments_does_not_make_rlxs_line_theirs(
    args: tuple[str, ...], pair: Pair
) -> None:
    fleet_service.stop(pair.project, "docs")
    work = "docs. It runs on opus, too"
    code, said = _as(
        pair, "a person", "fleet", "spawn", "manager", "--label", "api", "--work", work, "--", *args
    )
    assert code == 0, said
    api = _at_rest(pair.now()["api"], pair.tmux)
    line = _first_line(api)
    assert args[1] in line
    _submits(api, line)
    assert not _may(api)
    for word in args:
        _submits(api, word)
        assert _may(api), "typed, it is a person's answer"
        assert _recorded(api) == "human:typed", "and no prompt that it was started with"


def test_only_the_whole_of_what_they_wrote_is_theirs() -> None:
    wrote = "Fix it.\n\nMind the tests."
    with prompt_origin.persons_words(wrote):
        assert prompt_origin.are_persons(wrote)
        assert not prompt_origin.are_persons("Mind the tests."), "a part of it is another's line"
        first = f"Your work:\n\n{wrote}\n\nGo on until it is done."
        assert not prompt_origin.are_persons(first)
        assert prompt_origin.are_persons(first, or_holds=True), "an agent's first message"
        first = "Your work:\n\nMind the tests."
        assert not prompt_origin.are_persons(first, or_holds=True)


@pytest.mark.parametrize("text", [ASKED, LONG, TAGGED, UNSEEN])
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
    _submits(pair.docs, submitted(typed, folded=folds))
    assert _may(pair.docs) is may
    assert _recorded(pair.docs) == ("human:tell" if may else "agent:tell")


@pytest.mark.parametrize("folds", [False, True], ids=["short", "folds"])
def test_the_words_of_a_tell_are_found_in_what_claude_code_submits(folds: bool) -> None:
    """The same comparison as its mark's, here by the words alone."""
    for name, (written, _) in TAGS.items():
        text = f"It reads {written} there"
        whole = managers._spoken_words(text)
        came = managers._spoken_words(submitted(text, folded=folds) + " What is that?")
        assert came == [*whole, "what", "is", "that"], name


@pytest.mark.parametrize("folds", [False, True], ids=["short", "folds"])
@pytest.mark.parametrize("tagged", [False, True], ids=["plain", "with tags"])
@pytest.mark.parametrize("more", ["", " What is that?"], ids=["alone", "a person wrote after it"])
@pytest.mark.parametrize("only", [False, True], ids=["several", "one manager"])
def test_what_may_be_an_agents_tell_is_not_taken_for_a_persons_word(
    only: bool, more: str, tagged: bool, folds: bool, pair: Pair
) -> None:
    """Nothing says whose the prompt is, and it holds what an agent told this manager: it adds
    none for it, and nothing its person was asked is answered. What they write next is theirs."""
    if only:
        _close_docs(pair)
    manager, since = pair.manager, datetime.now(tz=UTC)
    text = UNSEEN if tagged else LONG if folds else ASKED
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", text)
    assert code == 0, said
    typed = _typed_into(pair, manager)
    for marker in prompt_origin.origin_markers_dir().glob("*.json"):
        marker.unlink()
    _submits(manager, submitted(typed, folded=folds) + more)
    assert not _may(manager)
    with store_session() as store:
        assert not managers.person_wrote_since(store, manager.session_id, since)
    _submits(manager, "Yes, one for the docs too.")
    assert _may(manager)
    if not only:  # what answers its question is kept for one of several, which may wrap up
        with store_session() as store:
            assert managers.person_wrote_since(store, manager.session_id, since)


def _told(row: FleetAgent) -> list[object]:
    """The tells that are waited for at the prompt of ``row``."""
    with store_session() as store:
        kept = store.get_meta(TOLD + (row.session_id or ""))
    return json.loads(kept) if kept else []


@pytest.mark.parametrize("only", [False, True], ids=["several", "one manager"])
def test_a_tell_that_came_folded_costs_a_person_nothing(only: bool, pair: Pair) -> None:
    """It is waited for no longer, so what they write next is theirs, also where their words
    cannot be read or are the tell's."""
    if only:
        _close_docs(pair)
    manager = pair.manager
    for writes_next in (_submits_a_picture, _submits):
        pair.tmux.typed.clear()
        _read_up(manager)
        code, said = _as(pair, "coder-1", "fleet", "tell", "manager", LONG)
        assert code == 0, said
        assert len(_told(manager)) == 1
        _submits(manager, _folded(_typed_into(pair, manager)))
        assert _told(manager) == [] and not _may(manager)
        writes_next(manager, LONG)
        assert _may(manager)
        _stops(manager)


@pytest.mark.parametrize("only", [False, True], ids=["several", "one manager"])
def test_a_tell_that_never_came_is_waited_for_until_the_next_turn(
    only: bool, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    if only:
        _close_docs(pair)
    manager = pair.manager
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", "ok")
    assert code == 0, said
    _submits(manager, "Good morning.")
    assert _may(manager)
    monkeypatch.setattr(managers, "_ON_ITS_WAY", 0.0)  # half a minute later
    _submits(manager, "Ok, add a manager for the API.")
    assert _may(manager) and _told(manager) == []


def test_a_tell_typed_as_a_persons_prompt_came_is_still_waited_for(pair: Pair) -> None:
    """That prompt's hook runs after it, and a notice's says nothing of the box."""
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", ASKED)
    assert code == 0, said
    _submits(pair.manager, "Good morning.")
    _submits(pair.manager, NOTICE, "notice")
    for marker in prompt_origin.origin_markers_dir().glob("*.json"):
        marker.unlink()
    _submits(pair.manager, f"{ASKED} What is that?")
    assert not _may(pair.manager)


def test_a_long_one_is_still_waited_for_half_a_minute_later_and_once(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It may lie in the box, unsent, where a prompt passed it: what is sent next may be the two."""
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", ASKED)
    assert code == 0, said
    _submits(pair.manager, "Good morning.")
    monkeypatch.setattr(managers, "_ON_ITS_WAY", 0.0)  # half a minute later
    for marker in prompt_origin.origin_markers_dir().glob("*.json"):
        marker.unlink()
    _submits(pair.manager, f"{ASKED} What is that?")
    assert not _may(pair.manager) and _told(pair.manager) == []
    _submits(pair.manager, f"{ASKED} I mean it.")
    assert _may(pair.manager)


@pytest.mark.parametrize("only", [False, True], ids=["several", "one manager"])
def test_where_rlx_cannot_tell_it_says_so_and_what_helps(only: bool, pair: Pair) -> None:
    if only:
        _close_docs(pair)
    manager, since = pair.manager, datetime.now(tz=UTC)
    adds = ("fleet", "spawn", "manager", "--label", "api", "--work", "the API")
    _submits(manager, fleet_service.NUDGE_TEXT)
    code, said = _as(pair, "manager", *adds)
    assert code != 0 and "cannot tell" not in said, "a turn that is surely none of theirs"
    _stops(manager)
    _read_up(manager)
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", "ok")
    assert code == 0, said
    _submits(manager, "Ok, add a manager for the API.")
    code, said = _as(pair, "manager", *adds)
    said = " ".join(said.split())
    assert code != 0 and "cannot tell" in said and managers.WRITE_IT_AGAIN in said, said
    if not only:  # it may as well be theirs, for who would act against what they said before it
        with store_session() as store:
            assert managers.may_have_taken_back(store, manager.session_id or "", since)
    _submits(manager, "Ok, add a manager for the API.")
    code, said = _as(pair, "manager", *adds)
    assert code == 0, "written again, it is theirs: " + said


def test_a_person_may_ask_in_the_words_an_agent_used_before(pair: Pair) -> None:
    code, said = _as(pair, "coder-1", "fleet", "tell", "manager", ASKED)
    assert code == 0, said
    _submits(pair.manager, _typed_into(pair, pair.manager))
    assert not _may(pair.manager)
    _submits(pair.manager, ASKED)
    assert _may(pair.manager)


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
    ask_docs(pair.project, "docs")
    return _typed_into(pair, pair.docs)


def ask_docs(project: ProjectInfo, label: str) -> None:
    """The Doctor view's Ask manager, of ``label``: a person pressed it, rlx wrote it."""
    check = DoctorCheck(
        name="hooks", status=CheckStatus.warn, detail="old", fix="rlx refresh-hooks"
    )
    fleet_service.tell(project, label, ask_text(check))


def _persona(pair: Pair) -> str:
    fleet_service.attach_persona(pair.project, "docs", "skeptic")
    [text] = [text for _, how, text in pair.tmux.typed if how != "key" and "skeptic" in text]
    return text


def _news(pair: Pair) -> str:
    team_service.add_note("read this", to_role="docs", session_ref=pair.manager.session_id)
    return _typed_into(pair, pair.docs)


ANOTHERS = f'<cross-session-message from="api">\n{ASKED}\n</cross-session-message>'
NOTICE = "<task-notification>\nthe build is done\n</task-notification>"


@pytest.mark.parametrize("written", [_doctor, _persona, _news])
def test_what_no_person_wrote_is_no_persons(written: Callable[[Pair], str], pair: Pair) -> None:
    _submits(pair.docs, written(pair))
    assert not _may(pair.docs)


@pytest.mark.parametrize(
    ("text", "by"), [(ANOTHERS, "peer"), (NOTICE, "notice"), (ASKED, "schedule"), (ASKED, "peer")]
)
def test_what_claude_code_hands_on_is_no_persons(text: str, by: By, pair: Pair) -> None:
    """Another session's message, its own notice, and its own schedule, whose prompt is the very
    words that were once typed."""
    _submits(pair.docs, text, by)
    assert not _may(pair.docs)
    _stops(pair.docs)
    _submits(pair.docs, ASKED)
    assert _may(pair.docs), "the same words, typed"


def test_a_schedule_adds_no_manager(pair: Pair) -> None:
    _submits(pair.docs, ASKED, "schedule")
    code, said = _as(
        pair, "docs", "fleet", "spawn", "manager", "--label", "api", "--work", "the API"
    )
    assert code != 0 and "a person's decision" in said, said


def test_one_whose_transcript_cannot_be_read_is_no_persons(pair: Pair) -> None:
    _submits(pair.docs, ASKED)
    _talk(pair.docs).unlink()
    assert not _may(pair.docs)


def test_an_older_claude_code_does_not_say_who_typed_and_a_person_did(pair: Pair) -> None:
    _submits(pair.docs, ASKED, "older")
    assert _may(pair.docs)


@pytest.mark.parametrize(
    ("agent", "kind", "may"),
    [
        ("kimi", "user", True),
        ("kimi", "cron_job", False),
        ("kimi", "cron_missed", False),
        ("codex", "", True),
        ("no-agent-of-ours", "", False),
    ],
)
def test_each_agent_is_asked_as_it_can_answer(agent: str, kind: str, may: bool, pair: Pair) -> None:
    talk = _talk(pair.docs)
    _submits(pair.docs, ASKED)
    talk.unlink()
    now = int(datetime.now(tz=UTC).timestamp() * 1000)
    said = {"input": [{"type": "text", "text": ASKED}], "origin": {"kind": kind}}
    writes(talk, {"type": "turn.prompt", "agentId": "main", "time": now, **said})
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET agent = ? WHERE id = ?", (agent, pair.docs.session_id)
        )
        store._conn.commit()  # type: ignore[attr-defined]
    assert _may(pair.docs) is may


def test_the_hook_does_not_open_the_transcript(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    """It grows to hundreds of megabytes, the agent waits for the hook, and the prompt is not in
    it yet."""
    asked: list[object] = []

    def who_typed(*args: object) -> Prompted:
        asked.append(args)
        return Prompted(True)

    monkeypatch.setattr(ClaudeTranscript, "who_typed", who_typed)
    _submits(pair.docs, ASKED)
    assert asked == []
    assert _may(pair.docs) and len(asked) == 1


def test_a_new_talk_may_have_no_file_yet(pair: Pair) -> None:
    """Its first prompt is at the beginning, however much was written since."""
    assert not _talk(pair.docs).exists()
    _submits(pair.docs, ASKED)
    writes(_talk(pair.docs), *[_says("x" * 1000)] * 1_000)
    assert _may(pair.docs)


def test_the_file_that_is_asked_is_the_one_measured(pair: Pair, tmp_path: Path) -> None:
    """A resume under another account names a file that Claude Code never writes, and goes on in
    the long one it had."""
    talk, now = tmp_path / "long.jsonl", datetime.now(tz=UTC)
    with talk.open("wb") as handle:
        handle.truncate(20_000_000)
        handle.seek(20_000_000)
        handle.write(b"\n")
    with store_session() as store:
        store.set_transcript_path(pair.docs.session_id or "", str(talk))
    never = str(tmp_path / "never.jsonl")
    with _in_its_window(pair.docs):
        hooks.prompt_submitted(
            ASKED, pair.docs.cwd, session_id=pair.docs.session_id, transcript_path=never
        )
    writes(talk, started(ASKED, "typed", now), *[_says("x" * 1000)] * 1_000)
    assert _may(pair.docs)


# --- in the middle of a turn --------------------------------------------------------------------


@pytest.mark.parametrize("tell", [False, True])
def test_what_a_persons_turn_takes_in_leaves_it_theirs(tell: bool, pair: Pair) -> None:
    """A background task that ends, another session's message and another agent's line, in the
    turn that they asked for."""
    if tell:
        code, said = _as(pair, "a person", "fleet", "tell", "docs", ASKED)
        assert code == 0, said
    _submits(pair.docs, ASKED)
    for text, by in ((NOTICE, "notice"), (ANOTHERS, "peer"), ("the build is green", "peer")):
        _submits(pair.docs, text, by, joins=True)  # type: ignore[arg-type]
        assert _may(pair.docs), text
    _stops(pair.docs)
    assert not _may(pair.docs), "over"
    _submits(pair.docs, NOTICE, "notice", joins=True)
    assert not _may(pair.docs), "what comes later does not bring it back"


@pytest.mark.parametrize("by", ["notice", "peer", "schedule"])
def test_the_turn_it_begins_is_not_theirs(by: By, pair: Pair) -> None:
    """After an Esc, too, which tells rlx of no end."""
    _submits(pair.docs, ASKED)
    _submits(pair.docs, NOTICE if by == "notice" else "the build is green", by)
    assert not _may(pair.docs)
    _submits(pair.docs, NOTICE, "notice", joins=True)
    assert not _may(pair.docs)


def test_a_stop_that_keeps_it_going_ends_what_they_asked(pair: Pair) -> None:
    """The board's news goes on with the turn in rlx's words, and what it takes in after that
    was not in the turn they asked for."""
    _submits(pair.docs, ASKED)
    _submits(pair.docs, NOTICE, "notice", joins=True)
    metrics_service.open_turn(
        TurnMetric(
            trace_id="trc_goes_on",
            session_id=pair.docs.session_id,
            project_id=pair.project.id,
            started_at=datetime.now(tz=UTC),
            arm="baseline",
            client_reason="disabled",
            origin=prompt_origin.AGENT_CONTINUATION,
        )
    )
    assert not _may(pair.docs)
    _submits(pair.docs, NOTICE, "notice", joins=True)
    assert not _may(pair.docs)


def test_what_a_person_writes_into_a_running_turn_makes_it_theirs(pair: Pair) -> None:
    _submits(pair.docs, _news(pair))
    assert not _may(pair.docs)
    _submits(pair.docs, ASKED, joins=True)
    assert _may(pair.docs)


def test_no_more_is_kept_than_it_takes(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent no person writes to costs a read, and a talk that goes on no more than so much:
    what they wrote last. What came since, its turns' rows say."""

    def kept() -> str | None:
        with store_session() as store:
            return store.get_meta(PROMPTS + (pair.docs.session_id or ""))

    _submits(pair.docs, NOTICE, "notice")
    assert kept() is None
    _submits(pair.docs, ASKED)
    for _ in range(managers.PROMPTS_KEPT - 1):
        _submits(pair.docs, NOTICE, "notice", joins=True)
    assert _may(pair.docs)
    assert len(kept() or "") < 4000
    for _ in range(2):
        _submits(pair.docs, NOTICE, "notice", joins=True)
    was = kept()
    assert was is not None and len(was) < 200 and _may(pair.docs)
    _submits(pair.docs, NOTICE, "notice", joins=True)
    assert kept() == was
    monkeypatch.setattr(managers, "_TURNS_READ", 20)
    assert not _may(pair.docs), "too long ago to know that it is their turn still"
    _submits(pair.docs, ASKED)
    assert _may(pair.docs)


def test_a_turn_that_was_not_recorded_is_no_persons(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing says then whether it runs still."""
    _submits(pair.docs, _news(pair))
    _stops(pair.docs)
    monkeypatch.setattr(metrics_service, "open_turn", lambda metric: None)
    _submits(pair.docs, ASKED)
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
    return captain_up(pair.tmux)


def captain_up(tmux: FakeTmux) -> FleetAgent:
    """The captain, running, and its Actions called from its own window."""
    home = captain_state.home_project()
    brain.brain_dir().mkdir(parents=True, exist_ok=True)
    row = fleet_service.spawn(
        home, fleet_service.CAPTAIN_ROLE, label=fleet_service.CAPTAIN_LABEL, cwd=brain.brain_dir()
    ).agent
    with _in_its_window(row):
        team_service.hook_session_start(row.session_id or "", row.cwd, "startup")
    _at_rest(row, tmux)
    tmux.typed.clear()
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
    _stops(captain)


def _by_a_notice(captain: FleetAgent) -> None:
    _over(captain)
    _submits(captain, NOTICE, "notice")


def _by_its_schedule(captain: FleetAgent) -> None:
    _submits(captain, "good morning", "schedule")


@pytest.mark.needs_captain
@pytest.mark.parametrize("how", ["tell", "paste"])
@pytest.mark.parametrize("turn", [_no_turn, _over, _by_a_notice, _by_its_schedule])
def test_what_the_captain_says_of_itself_is_its_own(
    turn: Callable[[FleetAgent], None], how: str, captain: FleetAgent, pair: Pair
) -> None:
    turn(captain)
    _submits(pair.docs, _captain_does(pair, captain, how, ASKED))
    assert not _may(pair.docs)


@pytest.mark.needs_captain
@pytest.mark.parametrize("marked", [False, True], ids=["no mark", "its mark"])
@pytest.mark.parametrize(
    "text", [ASKED, "Add a man\x1fager\x01 for the API."], ids=["plain", "controls"]
)
@pytest.mark.parametrize("how", ["tell", "paste"])
def test_what_may_be_the_captains_own_is_not_taken_for_its_owners(
    how: str, text: str, marked: bool, captain: FleetAgent, pair: Pair
) -> None:
    """As another agent's tell, where nothing says whose it is. No control character is typed, nor
    in what is looked for."""
    _over(captain)
    typed = _captain_does(pair, captain, how, text)
    assert typed.isprintable()
    if not marked:
        for marker in prompt_origin.origin_markers_dir().glob("*.json"):
            marker.unlink()
    _submits(pair.docs, typed)
    assert not _may(pair.docs)
    assert not marked or _recorded(pair.docs) == "agent:tell"


@pytest.mark.needs_captain
def test_a_paste_of_the_captains_that_was_refused_is_waited_for_no_longer(
    captain: FleetAgent, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: object, **__: object) -> None:
        raise delivery.TypedCommand("it is a command of its agent's")

    _over(captain)
    monkeypatch.setattr(delivery, "paste", refused)
    with _in_its_window(captain), pytest.raises(Refused, match="command of its agent"):
        actions.paste(pair.project.id, "docs", "/auto", submit=True)
    assert _told(pair.docs) == []


def _said_to(captain: FleetAgent, pair: Pair) -> None:
    """The line that was typed at the captain's prompt, submitted."""
    _submits(captain, _typed_into(pair, captain))
    pair.tmux.typed.clear()


@pytest.mark.needs_captain
def test_whats_up_is_a_press_and_not_the_owners_words(captain: FleetAgent, pair: Pair) -> None:
    _send_whats_up()
    assert prompt_origin.began_by(WHAT_IS_UP) == ("human:tell", False)
    pair.tmux.typed.clear()
    _send_whats_up()
    _said_to(captain, pair)
    _submits(pair.docs, _captain_does(pair, captain, "tell", ASKED))
    assert not _may(pair.docs)


def _in_the_app(pair: Pair, who: str) -> None:
    _send_line(ASKED)


def _at_a_shell(pair: Pair, who: str) -> None:
    _, said = _as(pair, who, "captain", "say", ASKED)
    assert "Hello." in said, said


def _by_voice(pair: Pair, who: str) -> None:
    voice.deliver_to_captain(ASKED)


@pytest.mark.needs_captain
@pytest.mark.parametrize(
    ("door", "who", "theirs"),
    [
        (_in_the_app, "a person", True),
        (_at_a_shell, "a person", True),
        (_at_a_shell, "coder-2", False),
        (_by_voice, "a person", True),
    ],
)
def test_the_captain_is_told_whose_line_it_gets(
    door: Callable[[Pair, str], None],
    who: str,
    theirs: bool,
    captain: FleetAgent,
    pair: Pair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An agent can say something to it as well as the owner."""
    monkeypatch.setattr(brain, "_await_reply", lambda *_: brain.Reply("Hello."))
    door(pair, who)
    _said_to(captain, pair)
    _submits(pair.docs, _captain_does(pair, captain, "tell", "add it"))
    assert _may(pair.docs) is theirs
