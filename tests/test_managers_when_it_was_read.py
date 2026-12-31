"""From when a person's message counts, for a manager that does what only they decide (MM1; MM0, 8):
from where its transcript has it, which is when the agent read it, and not from when it was sent.
And what is kept of a prompt for that: its time and whose it is, and nothing of its words."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import prompt_origin
from aisquare.core.store import PROMPTS, store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import hooks, managers
from aisquare.services.captain import actions
from tests.claude_talk import (
    By,
    leaves,
    next_up,
    stamp,
    started,
    taken_back,
    taken_in,
    waits,
    writes,
)
from tests.test_fleet_service import FakeTmux
from tests.test_managers_add import _run, _starts_at_once, one
from tests.test_managers_fleet import (
    Pair,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as
from tests.test_managers_whose_words import (
    ASKED,
    NOTICE,
    _hooked,
    _in_its_window,
    _may,
    _news,
    _stops,
    _submits,
    _talk,
    ask_docs,
    captain,
    captain_up,
)

__all__ = [
    "_starts_at_once",
    "captain",
    "claude_box",
    "claude_on_path",
    "one",
    "pair",
    "project",
    "repo",
    "tmux",
]

pytestmark = pytest.mark.usefixtures("claude_box")


def _sends(row: FleetAgent, text: str, *, written: bool = True) -> datetime:
    """Its person sends ``text`` while ``row``'s turn runs: its hook runs then, and Claude Code
    has it wait, and writes that down once the hook has passed (``written``)."""
    ran = _hooked(row, text)
    if written:
        writes(_talk(row), waits(text, ran))
    return ran


def _is_next(row: FleetAgent, text: str, by: By = "queued") -> None:
    """The turn before is over, and ``row``'s agent begins the next with what waited."""
    now = datetime.now(tz=UTC)
    writes(_talk(row), next_up(now), started(text, by, now))


def _takes(row: FleetAgent, text: str, sent: datetime) -> None:
    """``row``'s running turn takes in what waited."""
    writes(_talk(row), leaves(text, datetime.now(tz=UTC)), taken_in(text, "typed", sent))


def _kept(row: FleetAgent) -> list[list[object]]:
    with store_session() as store:
        said = store.get_meta(PROMPTS + (row.session_id or ""))
    kept: list[list[object]] = json.loads(said or "[]")
    return kept


def _a_while_ago(row: FleetAgent, ago: timedelta) -> None:
    """All that is recorded of ``row``'s session so far was that much earlier."""

    def then(at: object) -> str:
        return (datetime.fromisoformat(str(at)) - ago).isoformat()

    session, kept = row.session_id or "", [[then(at), *more] for at, *more in _kept(row)]
    with store_session() as store:
        turns = store._conn.execute(  # type: ignore[attr-defined]
            "SELECT trace_id, started_at, ended_at FROM metric WHERE session_id = ?", (session,)
        ).fetchall()
        for turn in turns:
            store._conn.execute(  # type: ignore[attr-defined]
                "UPDATE metric SET started_at = ?, ended_at = ? WHERE trace_id = ?",
                (then(turn[1]), then(turn[2]) if turn[2] else None, turn[0]),
            )
        store._conn.commit()  # type: ignore[attr-defined]
        store.set_meta(PROMPTS + session, json.dumps(kept))
    talk = _talk(row)
    dated = re.compile(r'(?<="timestamp": ")[^"]+')
    text = dated.sub(
        lambda at: stamp(datetime.fromisoformat(then(at.group()))), talk.read_text(encoding="utf-8")
    )
    talk.write_text(text, encoding="utf-8")


# --- one that waited ---------------------------------------------------------------------------


@pytest.mark.parametrize("ago", [0.0, 45.0, 334.0, 1785.0])
def test_what_they_send_in_its_last_words_is_its_next_turns(ago: float, pair: Pair) -> None:
    """docs still writes the end of a turn that a wake began. The Stop of that turn closes the
    newest row that is open, which is their message's; and on 9 December one waited 334 seconds."""
    _submits(pair.docs, _news(pair))
    _sends(pair.docs, ASKED)
    assert not _may(pair.docs), "it waits: this turn is not theirs"
    _a_while_ago(pair.docs, timedelta(seconds=ago))
    _stops(pair.docs)
    assert not _may(pair.docs), "docs has not read it"
    _is_next(pair.docs, ASKED)
    assert _may(pair.docs)
    code, said = _as(
        pair, "docs", "fleet", "spawn", "manager", "--label", "api", "--work", "the API"
    )
    assert code == 0, said
    _stops(pair.docs)
    assert not _may(pair.docs), "over"


def test_two_that_wait_are_two_turns(pair: Pair) -> None:
    """Theirs, and the schedule's after it."""
    _submits(pair.docs, _news(pair))
    _sends(pair.docs, ASKED)
    _sends(pair.docs, "Look at the build.")
    _stops(pair.docs)
    _is_next(pair.docs, ASKED)
    assert _may(pair.docs)
    _stops(pair.docs)
    assert not _may(pair.docs)
    _is_next(pair.docs, "Look at the build.", "schedule")
    assert not _may(pair.docs)


def test_one_that_a_turn_takes_in_after_its_wait_makes_it_theirs(pair: Pair) -> None:
    _submits(pair.docs, _news(pair))
    sent = _sends(pair.docs, ASKED)
    assert not _may(pair.docs)
    _takes(pair.docs, ASKED, sent)
    assert _may(pair.docs)
    _stops(pair.docs)
    assert not _may(pair.docs)


@pytest.mark.parametrize("theirs", [True, False])
def test_one_they_took_back_says_nothing(theirs: bool, pair: Pair) -> None:
    _submits(pair.docs, ASKED if theirs else _news(pair))
    _sends(pair.docs, "Add another, too.")
    writes(_talk(pair.docs), taken_back("Add another, too.", datetime.now(tz=UTC)))
    assert _may(pair.docs) is theirs


@pytest.mark.parametrize("theirs", [True, False])
def test_what_waits_leaves_the_running_turn_whose_it_was(theirs: bool, pair: Pair) -> None:
    """A second message of theirs, by whichever door, while a command of the first one's runs."""
    _submits(pair.docs, ASKED if theirs else _news(pair))
    _sends(pair.docs, "And tell me when it runs.")
    assert _may(pair.docs) is theirs
    code, said = _as(pair, "a person", "fleet", "tell", "docs", "Look at the docs, too.")
    assert code == 0, said
    _sends(pair.docs, "Look at the docs, too.")
    assert _may(pair.docs) is theirs


# --- one that is not written down yet ------------------------------------------------------------


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """How long is waited between two looks at the transcript."""
    waited: list[float] = []
    monkeypatch.setattr(managers, "_sleep", waited.append)
    return waited


def test_what_is_not_written_down_yet_is_looked_for_again(
    looks: list[float], pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They write a second message just as a command of the turn that the first one began runs."""
    _submits(pair.docs, ASKED)
    ran = _sends(pair.docs, "And tell me.", written=False)

    def written(seconds: float) -> None:
        looks.append(seconds)
        if len(looks) == 3:
            writes(_talk(pair.docs), waits("And tell me.", ran))

    monkeypatch.setattr(managers, "_sleep", written)
    assert _may(pair.docs) and len(looks) == 3


def test_it_is_looked_for_only_for_a_moment(looks: list[float], pair: Pair) -> None:
    _submits(pair.docs, ASKED)
    _sends(pair.docs, "And tell me.", written=False)
    assert not _may(pair.docs)
    assert looks and 0.5 <= sum(looks) <= 1.5
    looks.clear()
    _a_while_ago(pair.docs, timedelta(seconds=30))
    assert not _may(pair.docs) and looks == [], "it will not come any more"


# --- what is kept -------------------------------------------------------------------------------


def test_nothing_of_its_words_is_kept(pair: Pair) -> None:
    """Of a short one a digest says as much as the words."""
    _submits(pair.docs, "yes")
    _submits(pair.docs, NOTICE, "notice", joins=True)
    kept = _kept(pair.docs)
    assert [(whose, type(size)) for _, whose, size in kept] == [("typed", int), ("other", int)]
    assert prompt_origin.origin_digest("yes") not in json.dumps(kept)


def test_its_place_is_where_its_own_transcript_ended(pair: Pair, tmp_path: Path) -> None:
    """A resume under another account has the hook name a file that Claude Code never writes."""
    _submits(pair.docs, ASKED)
    assert _kept(pair.docs)[-1][2] == 0, "a new talk has no file yet: its beginning"
    written = _talk(pair.docs).stat().st_size
    with store_session() as store:
        store.set_transcript_path(pair.docs.session_id or "", str(_talk(pair.docs)))
    another = tmp_path / "another.jsonl"
    another.write_text("x" * 5_000, encoding="utf-8")
    with _in_its_window(pair.docs):
        hooks.prompt_submitted(
            "And one more.",
            pair.docs.cwd,
            session_id=pair.docs.session_id,
            transcript_path=str(another),
        )
    assert _kept(pair.docs)[-1][2] == written > 0


@pytest.fixture
def coder(
    one: FleetAgent, project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> FleetAgent:
    """An agent of the project's one manager."""
    from tests.test_managers_fleet import _started

    return _started(project, tmux, monkeypatch, "coder", spawned_by=one.session_id)


def test_with_one_manager_nothing_is_kept_of_what_is_typed(
    one: FleetAgent, coder: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whose turn it is, its row and its transcript say."""
    for row in (one, coder):
        _submits(row, ASKED)
        _submits(row, NOTICE, "notice", joins=True)
        assert _kept(row) == []
    assert _may(one) and not _may(coder)
    _stops(one)
    assert not _may(one)
    _submits(one, ASKED, "schedule")
    assert not _may(one)
    _submits(one, "Add one for the API and one for the docs.")
    for name in ("api", "docs"):
        assert _adds(one, project, monkeypatch, name) == "", "both in the one turn"


def _adds(row: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch, name: str) -> str:
    """Why the manager ``row`` may not add ``name``."""
    with monkeypatch.context() as inside, _in_its_window(row):
        code, said = _run(
            project, inside, "fleet", "spawn", "manager", "--label", name, "--work", "x"
        )
    return "" if code == 0 else said


def test_of_an_only_manager_the_time_of_a_persons_tell_is_kept(
    one: FleetAgent,
    coder: FleetAgent,
    project: ProjectInfo,
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A tell of theirs is recorded as what rlx types under a press of theirs is."""
    for row in (one, coder):
        code, said = _run(project, monkeypatch, "fleet", "tell", row.label, ASKED)
        assert code == 0, said
        ran = _hooked(row, ASKED)
        writes(_talk(row), started(ASKED, "typed", ran))
        assert _kept(row) == ([[ran.isoformat(), "person", None]] if row is one else [])
    _submits(one, NOTICE, "notice", joins=True)
    assert len(_kept(one)) == 1 and _may(one) and not _may(coder)
    assert _adds(one, project, monkeypatch, "docs") == ""
    assert _may(one), "with two of them now"


def test_an_only_manager_adds_none_at_what_rlx_wrote(
    one: FleetAgent, project: ProjectInfo, tmux: FakeTmux, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask_docs(project, "manager")
    fleet_service.attach_persona(project, "manager", "skeptic")
    texts = [text for _, how, text in tmux.typed if how != "key"]
    assert len(texts) == 3, "the finding, the wake for the persona, and its briefing"
    for text in texts:
        _submits(one, text)
        assert _kept(one) == [] and not _may(one)
        assert "a person's decision" in _adds(one, project, monkeypatch, "docs")


def test_the_first_line_of_an_only_manager_is_no_persons(
    one: FleetAgent, project: ProjectInfo
) -> None:
    """What said who wrote it is gone, and it reads as typed: it stood behind a dialog."""
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE fleet_agent SET first_prompt = 'acked' WHERE id = ?", (one.id,)
        )
        store._conn.commit()  # type: ignore[attr-defined]
    _submits(one, "You are the manager.")
    assert not _may(one)
    _submits(one, ASKED)
    assert _may(one)


def test_an_only_managers_second_message_waits(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both by a tell: the first one's turn is theirs still while the second waits in it."""
    for text in (ASKED, "And tell me when it runs."):
        code, said = _run(project, monkeypatch, "fleet", "tell", "manager", text)
        assert code == 0, said
        ran = _hooked(one, text)
        writes(_talk(one), started(text, "typed", ran) if text == ASKED else waits(text, ran))
        assert _may(one)


@pytest.mark.needs_captain
@pytest.mark.parametrize("asked", [True, False])
def test_an_only_manager_is_asked_through_the_captain(
    asked: bool,
    one: FleetAgent,
    project: ProjectInfo,
    tmux: FakeTmux,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captain = captain_up(tmux)
    _submits(captain, "have a second manager added", "typed" if asked else "schedule")
    with _in_its_window(captain):
        json.loads(actions.tell(project.id, "manager", ASKED))
    _submits(one, ASKED)
    assert _may(one) is asked
    assert (_adds(one, project, monkeypatch, "docs") == "") is asked


@pytest.mark.needs_captain
def test_the_captain_reads_one_that_waited_too(captain: FleetAgent, pair: Pair) -> None:
    """Its turns are not recorded: its session says that it waits, as of the Stop before."""
    _submits(captain, NOTICE, "notice")
    _submits(captain, "good morning")
    sent = "tell docs to add one for the API"
    _sends(captain, sent)
    _stops(captain)
    with store_session() as store:
        assert not managers.in_a_persons_turn(store, captain.session_id or "")
    _is_next(captain, sent)
    with store_session() as store:
        assert managers.in_a_persons_turn(store, captain.session_id or "")
    _stops(captain)
    with store_session() as store:
        assert not managers.in_a_persons_turn(store, captain.session_id or "")
