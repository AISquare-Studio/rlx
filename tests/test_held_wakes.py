"""NW2: a manager slept through 36 hours of results, and nobody was told.

Claude Code drew its session survey above the input box of a manager that had just ended a turn.
rlx rightly types into no question that stands in a window, so it held the wake back, tried again
every few seconds, and said nothing of it.

- No window that rlx starts shows that survey any more.
- A wake that is held for 15 minutes, by whatever it is, is told: a manager's to the person, any
  other agent's to its manager, and to the person where none can take it.
- ``rlx watch`` tells no manager of itself alone.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from aisquare.cli.ui import app as ui_app
from aisquare.core.config import WatchSettings
from aisquare.core.store import store_session
from aisquare.models import BOSSMAN, FleetAgent, FleetAgentStatus, ProjectInfo, TeamEvent
from aisquare.services import delivery, held_wakes, needs, questions, remote_needs, watch
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_delivery_guards as guards
from tests import test_managers_fleet as managers_suite
from tests import test_note_wakes as notes
from tests import test_questions as asking_suite
from tests.captain_screens import MARK
from tests.test_fleet_service import FakeTmux, _board_session, _window_env
from tests.test_managers_fleet import Pair

tmux = guards.tmux
clock = guards.clock
claude_on_path = guards.claude_on_path
repo = guards.repo
project = guards.project
codex_on_path = notes.codex_on_path
pair = managers_suite.pair

NO_SURVEY = ("CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY", "1")
RULE = "─" * 60
SURVEY = [
    "⏺ How is Claude doing this session? (optional)",
    "  1: Bad    2: Fine   3: Good   0: Dismiss",
    "",
    RULE,
    f"{MARK}\xa0",
    RULE,
    "  ⏵⏵ auto mode on (shift+tab to cycle)",
]
"""The end of a manager's window as it stood for a night (Claude Code 2.1.358), its rules cut."""


# --- no window shows the survey -------------------------------------------------------------------


@pytest.mark.parametrize("role", ["manager", "coder", "reviewer", "tester"])
def test_every_window_of_claude_codes_starts_without_the_survey(
    tmux: FakeTmux, claude_on_path: object, project: ProjectInfo, role: str
) -> None:
    tmux.draws_box = tmux.box_at_once = True  # at its box, where a restart types /exit
    agent = fleet_service.spawn(project, role, worktree=False).agent
    assert NO_SURVEY in _window_env(tmux).items()

    fleet_service.restart(project, agent.label)

    assert len(tmux.spawned) == 2
    assert NO_SURVEY in _window_env(tmux).items(), "and so does its next one"


def test_a_codex_window_is_told_nothing_of_it(
    tmux: FakeTmux, codex_on_path: object, project: ProjectInfo
) -> None:
    fleet_service.spawn(project, "coder", worktree=False, agent="codex")

    assert NO_SURVEY[0] not in _window_env(tmux)


# --- a wake that is held is told ------------------------------------------------------------------


class Held:
    """Two managers, `manager` with `coder-1` and `docs` with `coder-2`, and what the looks do."""

    def __init__(self, pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pair, self.project, self.monkeypatch = pair, pair.project, monkeypatch

    def shows(self, label: str, rows: list[str]) -> None:
        self.pair.tmux.screens[self.pair.now()[label].pane_id] = rows

    def note(self, label: str, text: str = "the new head is up") -> None:
        """One from a person, or to a manager from its coder, which wakes it at once."""
        by = self.pair.coder.session_id if label == "manager" else None
        team_service.add_note(text, to_role=label, session_ref=by, cwd=self.project.root)

    def holds(self, label: str, rows: list[str] | None = None) -> None:
        """A note comes for ``label``, whose window shows ``rows``: its wake is held back."""
        self.shows(label, SURVEY if rows is None else rows)
        self.note(label)
        assert self.pair.nudged() == [], "nothing is typed there"

    def look(self, *, after: float = 0) -> int:
        """A look ``after`` so many minutes."""
        now = datetime.now(tz=UTC) + timedelta(minutes=after)
        with self.monkeypatch.context() as then:
            then.setattr(held_wakes, "_next_look", 0.0)
            then.setattr(held_wakes, "_utc", lambda: now)
            return held_wakes.look()

    def status(self, label: str) -> FleetAgentStatus:
        rows = fleet_service.list_agents(self.project)
        return next(row for row in rows if row.agent.label == label)

    def need(self, label: str) -> str | None:
        return needs.agent_need(self.status(label))

    def told(self) -> list[TeamEvent]:
        with store_session() as store:
            found = store.recent_events(self.project.id, limit=100)
        return [event for event in found if held_wakes.CANT_BE_WOKEN in event.text]

    def marks(self) -> dict[str, str]:
        with store_session() as store:
            return held_wakes.marks(store)


@pytest.fixture
def held(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> Held:
    return Held(pair, monkeypatch)


SOMETHING = {
    "the survey": (SURVEY, "the session-rating prompt", "a survey is up"),
    "a draft": (guards._box("please leave"), "a draft is in its input box", "a draft is there"),
}


@pytest.mark.parametrize("case", list(SOMETHING))
def test_a_managers_held_wake_is_the_persons_after_15_minutes(case: str, held: Held) -> None:
    """Its notes lay unread for 36 hours, and its row said that it waits."""
    rows, why, few = SOMETHING[case]
    held.holds("manager", rows)
    assert held.look() == 0
    assert held.look(after=14) == 0 and held.need("manager") is None

    assert held.look(after=16) == 1
    status = held.status("manager")
    assert (status.state, status.detail) == ("attention", f"can't be woken: {why}")
    assert needs.agent_need(status) == needs.WAITING and needs.WAITING in needs.RINGS
    assert needs.waiting_said(status) == f"manager can't be woken, {few}: open it"
    assert needs.short_said(needs.waiting_said(status)) == "manager can't be woken: open it"
    assert held.need("docs") is None

    assert held.look(after=90) == 0, "once"
    assert held.told() == [], "no line on the board: nobody there can clear it"
    assert held.pair.tmux.typed == [], "no key is pressed"


def test_it_is_gone_once_the_wake_goes_out(held: Held) -> None:
    held.holds("manager")
    held.look()
    held.look(after=16)
    assert held.need("manager") == needs.WAITING

    held.shows("manager", guards._box())
    assert fleet_service.retry_deferred_nudges() == 1 and held.pair.nudged() == ["manager"]
    row = held.pair.now()["manager"]
    assert "the new head is up" in team_service.hook_prompt_heartbeat(
        row.session_id or "", held.project.root
    )
    assert held.need("manager") is None
    held.look(after=17)
    assert held.marks() == {}


def test_the_next_one_that_is_held_is_told_again(held: Held) -> None:
    held.holds("manager")
    held.look()
    held.look(after=16)
    row = held.pair.now()["manager"]
    team_service.hook_prompt_heartbeat(row.session_id or "", held.project.root)
    _board_session(row, "waiting")
    held.note("manager", "and another")

    assert held.need("manager") is None
    assert held.look(after=17) == 0 and held.look(after=33) == 1
    assert held.need("manager") == needs.WAITING


def test_a_wake_that_another_rlx_held_days_ago_is_told_too(held: Held) -> None:
    """Its window runs on after the update, and the mark is all there is of it."""
    held.holds("manager")
    session = held.pair.now()["manager"].session_id
    with store_session() as store:
        days = (datetime.now(tz=UTC) - timedelta(days=2)).isoformat()
        store.set_meta(f"{fleet_service.NUDGE_DEFERRED}{session}", days)

    assert held.look() == 0 and held.look(after=16) == 1
    assert held.need("manager") == needs.WAITING


def test_any_other_agents_is_told_to_its_manager_once(held: Held) -> None:
    held.holds("coder-2", guards._box("please leave"))
    held.look()

    assert held.look(after=16) == 1
    (told,) = held.told()
    assert told.to_role == "manager" and told.manager == "docs" and told.kind == "note"
    assert told.text.startswith(
        "coder-2 can't be woken: a draft is in its input box. A message to it has waited there for "
        "15 minutes"
    )
    assert "fleet peek" in told.text and told.text.endswith(
        "coder-2`. If only your person can clear it, ask them"
    )
    assert held.pair.nudged() == ["docs"], "whose agent it is"
    assert held.look(after=30) == 0 and held.need("coder-2") is None, "nothing rings"

    managers_suite._read_up(held.pair.now()["docs"])
    assert held.look(after=32) == 1 and len(held.told()) == 1
    assert held.need("coder-2") == needs.WAITING, "its manager could not clear it either"
    assert held.look(after=90) == 0


def _stopped(held: Held) -> None:
    fleet_service.stop(held.project, "manager", force=True)


def _paused(held: Held) -> None:
    fleet_service.pause_agent(held.project, "manager")


def _at_its_limit(held: Held) -> None:
    with store_session() as store:
        store.mark_limited(
            held.pair.manager.session_id or "", datetime.now(tz=UTC) + timedelta(hours=2)
        )


def _at_a_question(held: Held) -> None:
    _board_session(held.pair.now()["manager"], "attention")


def _cannot_be_woken(held: Held) -> None:
    held.holds("manager")
    held.look()
    assert held.look(after=16) == 1


NOBODY: dict[str, Callable[[Held], None]] = {
    "no manager runs": _stopped,
    "its manager is paused": _paused,
    "its manager is at its limit": _at_its_limit,
    "its manager is at a question": _at_a_question,
    "its manager cannot be woken itself": _cannot_be_woken,
}


@pytest.mark.parametrize("case", list(NOBODY))
def test_it_is_the_persons_where_no_manager_can_take_it(case: str, held: Held) -> None:
    NOBODY[case](held)
    held.pair.tmux.typed.clear()
    held.holds("coder-1")
    held.look()

    assert held.look(after=32) == 1 and held.told() == []
    assert held.need("coder-1") == needs.WAITING


def test_nothing_is_told_while_a_person_types_there(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    held.holds("manager", guards._box("please le"))
    held.look()
    with monkeypatch.context() as typing:
        typing.setattr(delivery, "human_typing", lambda *_, **__: True)
        assert held.look(after=16) == 0
    assert held.need("manager") is None
    assert held.look(after=17) == 1


def test_nor_of_an_agent_that_works_or_asks(held: Held) -> None:
    """Its wake is held for a turn's end, or its question is told of in its own way."""
    held.holds("manager")
    row = held.pair.now()["manager"]
    held.pair.tmux.output_at[row.pane_id] = datetime.now(tz=UTC)
    for state in ("working", "attention"):
        _board_session(row, state)
        assert held.look() == 0 and held.marks() == {}, state
    _board_session(row, "waiting")
    held.look()
    _board_session(row, "attention")
    assert held.look(after=16) == 0


def test_nor_of_a_wake_that_waits_for_a_schedule_or_a_paused_fleet(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person chose both, and both pass. The 15 minutes begin where something is in the way."""
    held.holds("manager")
    held.holds("coder-1")
    with monkeypatch.context() as patched:
        later = team_service.Pending(None, held=True, scheduled=True)
        patched.setattr(team_service, "pending_wake", lambda *_: later)
        patched.setattr(team_service, "fleet_paused", lambda *_: True)
        assert held.look() == 0 and held.look(after=300) == 0
        assert held.marks() == {}

    assert held.look(after=301) == 0
    assert held.look(after=317) == 2


def _past_its_limit(held: Held, *, hour: int = 0, rows: list[str] | None = None) -> None:
    """A note of another agent's for ``coder-2``, which had all the wakes of that hour."""
    row = held.pair.now()["coder-2"]
    another = [r for r in held.pair.now().values() if r.role == "tester"] or [
        held.pair.start("tester", spawned_by=held.pair.docs.session_id)
    ]
    held.pair.tmux.typed.clear()
    when = datetime.now(tz=UTC) + timedelta(hours=hour)
    with store_session() as store:
        key = team_service.continuation_key(row.session_id or "", when)
        store.set_meta(key, str(team_service.continuation_cap()))
    held.shows("coder-2", guards._box() if rows is None else rows)
    with held.monkeypatch.context() as then:
        then.setattr(team_service, "_now", lambda: when)
        team_service.add_note(
            f"thank you, {hour}",
            to_role="coder-2",
            session_ref=another[0].session_id,
            cwd=held.project.root,
        )
    assert held.pair.nudged() == []


def test_one_past_the_hours_limit_is_told_to_its_manager_alone(held: Held) -> None:
    """Nothing is in its window. Two that thank one another have come to rest: no need of a
    person's."""
    _past_its_limit(held)
    held.look()

    assert held.look(after=16) == 1
    (told,) = held.told()
    assert told.text.startswith("coder-2 can't be woken: it has had all its wakes of this hour.")
    assert ". Only if it cannot wait: `" in told.text and "fleet tell" in told.text
    assert told.text.endswith(' "…"` reaches it now'), "its quotes are the shell's"
    assert "fleet peek" not in told.text
    for later in (32, 90, 130, 150, 480, 500):
        managers_suite._read_up(held.pair.now()["docs"])
        assert held.look(after=later) == 0 and held.need("coder-2") is None, later

    fleet_service.stop(held.project, "docs", force=True)
    assert held.look(after=501) == 1 and held.need("coder-2") == needs.WAITING


def test_the_hours_limit_is_told_once_while_it_lasts(held: Held) -> None:
    """Each hour of a night cost its manager a note and a turn."""
    told = 0
    for hour in range(5):
        _past_its_limit(held, hour=hour)
        for minute in (0, 16, 40):
            told += held.look(after=60 * hour + minute)
            managers_suite._read_up(held.pair.now()["docs"])
        row = held.pair.now()["coder-2"]
        team_service.hook_prompt_heartbeat(row.session_id or "", held.project.root)
        _board_session(row, "waiting")
        told += held.look(after=60 * hour + 50)
    assert told == 1 and len(held.told()) == 1

    _past_its_limit(held, hour=9)
    assert held.look(after=541) == 0 and held.look(after=557) == 1, "hours later it is news again"


def test_what_stands_in_a_window_past_the_limit_is_said_too(held: Held) -> None:
    """It said that a tell reaches it now, and the draft was in the way of that as well."""
    _past_its_limit(held, rows=guards._box("please leave"))
    held.look()

    assert held.look(after=16) == 1
    (told,) = held.told()
    assert "with its next prompt. And a draft is in its input box. See its window: `" in told.text
    assert "fleet peek" in told.text and "fleet tell" not in told.text


def test_a_draft_that_holds_its_managers_note_past_the_limit_is_told_anew(held: Held) -> None:
    _past_its_limit(held, rows=guards._box("please leave"))
    held.look()
    assert held.look(after=16) == 1
    managers_suite._read_up(held.pair.now()["docs"])
    held.note("coder-2", "from a person")

    assert held.look(after=17) == 0 and held.look(after=33) == 1
    said = [event.text for event in held.told()]
    assert len(said) == 2
    assert any("can't be woken: a draft is in its input box" in text for text in said)


def test_the_person_has_it_as_soon_as_the_manager_that_was_told_is_gone(held: Held) -> None:
    held.holds("coder-1")
    held.look()
    assert held.look(after=16) == 1 and held.need("coder-1") is None

    _stopped(held)

    assert held.look(after=17) == 1 and held.need("coder-1") == needs.WAITING


def test_a_window_that_prints_for_a_moment_does_not_ring_it_again(held: Held) -> None:
    """One that printed once in ten minutes rang twelve times in two hours for one survey."""
    _cannot_be_woken(held)
    row = held.pair.now()["manager"]
    with store_session() as store:
        then = (datetime.now(tz=UTC) - timedelta(minutes=40)).isoformat()
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET last_seen_at = ? WHERE id = ?", (then, row.session_id)
        )
        store._conn.commit()  # type: ignore[attr-defined]
    held.pair.tmux.output_at[row.pane_id] = datetime.now(tz=UTC)
    with store_session() as store:
        bare = fleet_service.status_of(row)
    assert bare.state == "working"

    assert held.need("manager") == needs.WAITING


def test_one_that_goes_out_in_the_same_pass_is_not_told(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its manager read that the window takes no message, of an agent that was at work again."""
    held.holds("coder-1")
    held.look()
    row = held.pair.now()["coder-1"]
    keys = held.pair.tmux.send_keys

    def begins_a_turn(pane_id: str, *pressed: str) -> None:
        keys(pane_id, *pressed)
        if pane_id == row.pane_id and pressed == ("Enter",):
            team_service.hook_prompt_heartbeat(row.session_id or "", held.project.root)

    monkeypatch.setattr(held.pair.tmux, "send_keys", begins_a_turn)
    held.shows("coder-1", guards._box())
    later = datetime.now(tz=UTC) + timedelta(minutes=16)
    monkeypatch.setattr(held_wakes, "_next_look", 0.0)
    monkeypatch.setattr(held_wakes, "_utc", lambda: later)

    assert fleet_service.retry_deferred_nudges() == 1 and held.told() == []


@pytest.mark.parametrize("step", ["_held_for", "_look_at"])
def test_one_agent_that_cannot_be_asked_hides_no_other(held: Held, step: str) -> None:
    held.holds("coder-1")
    held.holds("coder-2")
    held.look()
    assert len(held.marks()) == 2
    asked = getattr(held_wakes, step)

    def fails(*given: object) -> object:
        about = next(each for each in given if hasattr(each, "label") or hasattr(each, "row"))
        row = getattr(about, "row", about)
        if row.label == "coder-1":  # type: ignore[attr-defined]
            raise RuntimeError("it cannot be read")
        return asked(*given)

    with held.monkeypatch.context() as broken:
        broken.setattr(held_wakes, step, fails)
        assert held.look(after=16) == 1
    (told,) = held.told()
    assert told.text.startswith("coder-2 ")
    assert held.look(after=17) == 1, "and its time went on meanwhile"


def test_a_pause_of_the_fleet_does_not_have_the_same_draft_told_again(held: Held) -> None:
    held.holds("coder-1", guards._box("please leave"))
    held.look()
    assert held.look(after=16) == 1
    with held.monkeypatch.context() as paused:
        paused.setattr(team_service, "fleet_paused", lambda *_: True)
        assert held.look(after=18) == 0
    managers_suite._read_up(held.pair.now()["manager"])
    for later in (19, 30, 36):
        held.look(after=later)
    assert len(held.told()) == 1, "and the person has it by now"
    assert held.need("coder-1") == needs.WAITING


def test_bossmans_is_the_persons_too(held: Held) -> None:
    """His wakes leave no mark: he is found by the post that he has not read."""
    held.pair.start(BOSSMAN)
    held.pair.read_all()
    held.holds(BOSSMAN, guards._box("please leave"))
    fleet_service.tend_managers()
    held.look()

    assert held.look(after=16) == 1 and held.need(BOSSMAN) == needs.WAITING
    row = held.pair.now()[BOSSMAN]
    team_service.hook_prompt_heartbeat(row.session_id or "", held.project.root)
    assert held.need(BOSSMAN) is None


@pytest.mark.parametrize("label", ["manager", "docs", BOSSMAN])
def test_a_turn_that_ends_on_an_error_leaves_a_managers_wake_too(held: Held, label: str) -> None:
    """News came during it, and no Stop ran to hand it over: a manager slept on, as no later look
    asked again. Nothing is typed from the hook, and one that failed with no news is left alone."""
    if label == BOSSMAN:
        held.pair.start(BOSSMAN)
        held.pair.read_all()
    row = held.pair.now()[label]
    _board_session(row, "working")
    team_service.hook_stop_failure(
        row.session_id or "", error="overloaded", message=None, details=None
    )
    assert fleet_service.retry_deferred_nudges() == 0 and held.pair.nudged() == []

    _board_session(row, "working")
    held.note(label)
    assert held.pair.nudged() == []
    team_service.hook_stop_failure(
        row.session_id or "", error="overloaded", message=None, details=None
    )
    assert held.pair.nudged() == []
    if label == BOSSMAN:
        fleet_service.tend_managers()  # his own look, every so often
    else:
        assert fleet_service.retry_deferred_nudges() == 1
    assert held.pair.nudged() == [label]


def test_so_it_is_where_one_manager_runs(
    tmux: FakeTmux, claude_on_path: object, project: ProjectInfo
) -> None:
    """No tick asks again there what each manager has not read."""
    manager = guards._waiting(tmux, project, news=False)
    coder = guards._waiting(tmux, project, "coder")
    _board_session(manager, "working")
    team_service.add_note("done", kind="result", session_ref=coder.session_id, cwd=project.root)
    team_service.hook_stop_failure(
        manager.session_id or "", error="overloaded", message=None, details=None
    )
    assert tmux.typed == []

    assert fleet_service.retry_deferred_nudges() == 1
    assert [key for pane, _, key in tmux.typed if pane == manager.pane_id][-1] == "Enter"


def test_two_that_look_at_once_tell_once(held: Held, monkeypatch: pytest.MonkeyPatch) -> None:
    held.holds("coder-1")
    held.look()
    with store_session() as store:
        (one,) = held_wakes._held(store)[0].values()
    raw = held.marks()[one.row.id]
    mark = held_wakes.read_mark(raw)
    assert mark is not None

    assert [held_wakes._tell_of(one, mark, raw) for _ in range(2)] == [True, False]
    assert len(held.told()) == 1


def test_a_line_that_could_not_be_written_is_tried_again(
    held: Held, monkeypatch: pytest.MonkeyPatch
) -> None:
    held.holds("coder-1")
    held.look()

    def fails(*_: object, **__: object) -> None:
        raise RuntimeError("the store is locked")

    with monkeypatch.context() as patched:
        patched.setattr(team_service, "add_note", fails)
        assert held.look(after=16) == 0
    assert held.look(after=17) == 1 and len(held.told()) == 1


def test_an_agents_question_is_not_left_to_a_manager_that_cannot_be_woken(held: Held) -> None:
    _cannot_be_woken(held)
    row = held.pair.now()["coder-1"]
    held.shows("coder-1", asking_suite._asks())
    _board_session(row, "attention")

    assert held.need("coder-1") == needs.WAITING
    assert questions.with_its_manager(held.status("coder-1")) is False


def test_remote_gets_one_card_for_it(held: Held) -> None:
    _cannot_be_woken(held)
    cards = [
        remote_needs.needs_from_agent(
            held.status("manager"),
            project=held.project,
            events=[],
            tail=None,
            now=datetime.now(tz=UTC) + timedelta(minutes=later),
            manager_live=True,
        )
        for later in (0, 5)
    ]

    assert [card.reason for card in cards[0]] == ["manager can't be woken: clear its window"]
    assert cards[0][0].excerpt == "can't be woken: the session-rating prompt"
    assert cards[0][0].id == cards[1][0].id, "the same one at the next scan"


def test_the_service_and_an_asq_without_one_look_and_rlx_watch_does_not(
    tmux: FakeTmux, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[str] = []
    monkeypatch.setattr(held_wakes, "look", lambda: looked.append("looked"))
    fleet_service.retry_deferred_nudges(scheduled_only=True)
    ui_app._read_fleet(False, nudges=False)
    assert looked == []
    fleet_service.retry_deferred_nudges()
    ui_app._read_fleet(False, nudges=True)
    assert looked == ["looked"] * 2


def test_a_tell_to_a_window_with_the_survey_names_the_key_that_closes_it(held: Held) -> None:
    """It said Esc, which does nothing there."""
    held.shows("coder-1", SURVEY)
    told = fleet_service.tell(held.project, "coder-1", "the new head is up")

    assert "the session-rating prompt" in told.how and "close it with 0 in its pane" in told.how


# --- what `rlx watch` says of a manager itself ----------------------------------------------------


def _watched(held: Held, *found: tuple[str, str, str]) -> None:
    """One tick that saw ``found``: the agent, the kind and the words of each."""
    items = [
        watch.WatchItem(
            id=f"{'stale' if kind == 'stale' else 'needs'}:{label}:{words}",
            project_id=held.project.id,
            project_name="w",
            kind=kind,
            summary=f"{label} {words}",
            detail={"agent": label},
        )
        for label, kind, words in found
    ]
    held.monkeypatch.setattr(watch.Watcher, "look_all", lambda *_: items)
    watch.Watcher(WatchSettings(auto_stop=False), stale=False).tick()


def _lines(held: Held, kind: str) -> list[tuple[str | None, str | None]]:
    with store_session() as store:
        found = store.recent_events(held.project.id, limit=100)
    return [(event.to_role, event.manager) for event in found if event.kind == kind]


def test_a_line_about_a_manager_itself_goes_to_the_person_once(held: Held) -> None:
    """It went to that manager alone, who of all agents could not read it."""
    for _ in range(2):
        _watched(held, ("manager", "stale", "is unknown"), ("manager", "permission", "asks"))

    assert _lines(held, "watch") == [] and held.pair.nudged() == []
    with store_session() as store:
        said = [e.text for e in store.recent_events(held.project.id) if e.kind == "notice"]
    assert said == ["watch: manager is unknown"], "the other is a need, which rang already"


def test_with_bossman_it_goes_to_him_and_wakes_him(held: Held) -> None:
    held.pair.start(BOSSMAN)
    held.pair.read_all()
    _watched(held, ("manager", "stale", "is unknown"), (BOSSMAN, "stale", "is unknown"))

    assert [to for to, _ in _lines(held, "watch")] == [BOSSMAN]
    fleet_service.tend_managers()
    assert held.pair.nudged() == [BOSSMAN]
    row = held.pair.now()[BOSSMAN]
    assert "watch: 1 new (1 stale)" in team_service.hook_prompt_heartbeat(
        row.session_id or "", held.project.root
    )
    with store_session() as store:
        said = [e.text for e in store.recent_events(held.project.id) if e.kind == "notice"]
    assert said == ["watch: bossman is unknown"], "and one about himself to the person"


def test_a_line_about_any_other_agent_goes_to_its_manager_as_before(held: Held) -> None:
    _watched(held, ("coder-2", "stale", "is lost"), ("manager", "stale", "is lost"))

    assert _lines(held, "watch") == [("manager", "docs")] and held.pair.nudged() == ["docs"]


def test_so_it_is_with_one_manager(
    tmux: FakeTmux,
    claude_on_path: object,
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager: FleetAgent = guards._waiting(tmux, project, news=False)
    only = Held.__new__(Held)
    only.project, only.monkeypatch = project, monkeypatch
    _watched(only, ("manager", "stale", "is lost"))

    assert _lines(only, "watch") == [] and tmux.typed == [], manager.label
    assert _lines(only, "notice") == [(None, None)]
