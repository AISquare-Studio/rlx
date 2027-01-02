"""NW2: a manager at rest with news it has not read is woken by the next pass, or told of.

A project's one manager was asked about its news when that was written, and never again. Where the
wake was refused just then, and left no mark, it slept until somebody wrote something else, which
after the last result of a night nobody does. Each of those moments is walked here through the eight
hours after it, with the passes the service makes, for every agent program.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest

from aisquare.core import agent_adapters
from aisquare.core import store as store_module
from aisquare.core.agent_adapters.types import AgentEvent
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import agent_events, held_wakes, needs, questions
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests import test_delivery_guards as guards
from tests import test_note_wakes as notes
from tests import test_questions as question_suite
from tests.test_fleet_service import FakeTmux

tmux = guards.tmux
clock = guards.clock
claude_on_path = guards.claude_on_path
repo = guards.repo
project = guards.project
codex_on_path = notes.codex_on_path
kimi_on_path = notes.kimi_on_path
awake = notes.awake

THE_RESULT = "the last result of the night"
PASSES = (0, 1, 2, 4, 14, 16, 17, 29, 31, 32, 33, 35, 61, 120, 240, 480)
"""Minutes after the news at which the service passes: more often in truth."""


class Night:
    """One manager, a coder that reports to it, and a clock that is moved."""

    def __init__(
        self,
        tmux: FakeTmux,
        project: ProjectInfo,
        monkeypatch: pytest.MonkeyPatch,
        manager: FleetAgent,
        idle: list[str],
        in_the_way: list[str],
    ) -> None:
        self.tmux, self.project, self.monkeypatch = tmux, project, monkeypatch
        self.manager, self.idle, self.in_the_way = manager, idle, in_the_way
        self.coder = guards._waiting(tmux, project, "coder")
        self.later = timedelta()
        self.draws = False
        """Its window prints something all the time: a status line with a clock, say."""
        for module, name in (
            (team_service, "_now"),
            (fleet_service, "_now"),
            (held_wakes, "_utc"),
        ):
            monkeypatch.setattr(module, name, self.now)
        monkeypatch.setattr(store_module, "_now_iso", lambda: self.now().isoformat())
        monkeypatch.setattr(
            store_module.SqliteStore,
            "_seen_not_before_its_stamp",
            lambda *_: self.now().isoformat(),
        )
        self.shows(idle)
        self.quiet_since(minutes=5)

    def now(self) -> datetime:
        return datetime.now(tz=UTC) + self.later

    def shows(self, rows: list[str]) -> None:
        self.tmux.screens[self.manager.pane_id] = rows

    def quiet_since(self, **ago: float) -> None:
        self.tmux.output_at[self.manager.pane_id] = self.now() - timedelta(**ago)

    def is_at(self, state: str) -> None:
        with store_session() as store:
            store.touch_session(self.manager.session_id or "", state=state)

    def esc(self) -> None:
        """The person ends its turn: the window draws that, and Codex and Kimi Code say so in a
        hook; Claude Code says nothing."""
        self.quiet_since(seconds=0)
        adapter = agent_adapters.recorded_adapter(self.manager.agent)
        if adapter is not None and adapter.id in ("codex", "kimi"):
            event = AgentEvent(kind="interrupt", session_id=self.manager.session_id)
            agent_events._dispatch(adapter, event, self.project.root, self.manager.session_id)

    def news(self, text: str = THE_RESULT) -> None:
        team_service.add_note(
            text,
            kind="result",
            to_role="manager",
            session_ref=self.coder.session_id,
            cwd=self.project.root,
        )

    def passes(self, minutes: float) -> None:
        """The service's pass, so many minutes after the news."""
        self.later = timedelta(minutes=minutes)
        self.monkeypatch.setattr(fleet_service, "_tended_at", None)
        self.monkeypatch.setattr(held_wakes, "_next_look", 0.0)
        if self.draws:
            self.quiet_since(seconds=0)
        fleet_service.retry_deferred_nudges()

    def wakes(self) -> int:
        return notes._pasted(self.tmux, self.manager)

    def need(self) -> str | None:
        return needs.agent_need(
            next(
                status
                for status in fleet_service.list_agents(self.project)
                if status.agent.id == self.manager.id
            )
        )

    def unread(self) -> bool:
        with store_session() as store:
            me = store.get_session(self.manager.session_id or "")
            assert me is not None
            return team_service.pending_wake(store, me).now is not None

    def walk(self) -> tuple[int | None, int | None]:
        """The first minute at which it was woken, and at which the person was told."""
        woken = told = None
        for minute in PASSES:
            self.passes(minute)
            if told is None and self.need() is not None:
                told = minute
            if self.wakes():
                woken = minute
                break
        return woken, told


def _claude(tmux: FakeTmux, project: ProjectInfo, *_: object) -> object:
    manager = guards._waiting(tmux, project, news=False)
    return manager, guards._box(), guards._box("please leave")


PROGRAMS: dict[str, Callable[..., object]] = {
    "claude": _claude,
    "codex": notes._codex,
    "kimi": notes._kimi,
}


@pytest.fixture(params=list(PROGRAMS))
def night(
    request: pytest.FixtureRequest,
    tmux: FakeTmux,
    claude_on_path: Path,
    codex_on_path: Path,
    kimi_on_path: Path,
    project: ProjectInfo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    awake: dict[str, FleetAgent],
) -> Night:
    made = PROGRAMS[request.param](tmux, project, tmp_path, monkeypatch, "manager")
    assert isinstance(made, tuple)
    manager, idle, in_the_way = made
    for name in ("AISQUARE_FLEET_AGENT", "AISQUARE_LAUNCH_ID", "AISQUARE_ROLE", "CLAUDE_PID"):
        monkeypatch.delenv(name, raising=False)
    awake[manager.pane_id] = manager
    with store_session() as store:
        session = store.get_session(manager.session_id or "")
    assert session is not None and session.role == "manager"
    found = Night(tmux, project, monkeypatch, manager, idle, in_the_way)
    tmux.typed.clear()
    return found


# --- what left no mark ----------------------------------------------------------------------------


def _esc_in_its_turn(night: Night) -> None:
    """No Stop ran: the board says that it works."""
    night.is_at("working")
    night.news()
    night.esc()


def _esc_at_a_question(night: Night) -> None:
    night.is_at("attention")
    night.news()
    night.esc()
    night.quiet_since(seconds=-1)


def _tmux_did_not_answer_once(night: Night) -> None:
    def refuses(*_: object) -> None:
        raise TmuxError("no answer")

    with night.monkeypatch.context() as once:
        once.setattr(fleet_service.PlacedPane, "facts_or_raise", refuses)
        night.news()


def _at_its_limit_of_the_hour(night: Night) -> None:
    night.is_at("working")
    night.news()
    notes._has_had_its_wakes(night.manager)
    assert team_service.hook_stop(night.manager.session_id or "", night.project.root) is None


def _rests_for(night: Night, minutes: float) -> None:
    """Its last hook is so long ago."""
    with store_session() as store:
        then = (night.now() - timedelta(minutes=minutes)).isoformat()
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET last_seen_at = ? WHERE id = ?",
            (then, night.manager.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]


def _its_window_had_just_printed(night: Night) -> None:
    """After half an hour its hooks are no word any more: its window alone says that it works."""
    _rests_for(night, 40)
    night.quiet_since(seconds=1)
    night.news()


def _its_window_draws_a_clock(night: Night) -> None:
    _rests_for(night, 40)
    night.draws = True
    night.quiet_since(seconds=0)
    night.news()


def _esc_in_a_window_with_a_clock(night: Night) -> None:
    night.draws = True
    _esc_in_its_turn(night)


class Moment(NamedTuple):
    happens: Callable[[Night], None]
    by: int
    """The pass that wakes it, at the latest."""
    after: int = 0
    """And at the earliest: a person who pressed Esc has three minutes to read."""


MOMENTS = {
    "its turn was ended with Esc": Moment(_esc_in_its_turn, 4, after=4),
    "it was at a question, closed with Esc": Moment(_esc_at_a_question, 35, after=4),
    "tmux did not answer once": Moment(_tmux_did_not_answer_once, 1),
    "the limit of the hour": Moment(_at_its_limit_of_the_hour, 1),
    "its window had just printed": Moment(_its_window_had_just_printed, 1),
    "its window draws a clock": Moment(_its_window_draws_a_clock, 1),
    "Esc, and its window draws a clock": Moment(_esc_in_a_window_with_a_clock, 35, after=4),
}


@pytest.mark.parametrize("moment", list(MOMENTS))
def test_it_is_woken_though_its_news_found_it_busy(moment: str, night: Night) -> None:
    """Only a later post asked again, and after the last result none comes."""
    happens, by, after = MOMENTS[moment]
    happens(night)

    woken, told = night.walk()

    assert woken is not None and after <= woken <= by, (woken, told)
    assert night.wakes() == 1 and not night.unread()
    if woken > 15 and happens is _esc_at_a_question:
        assert told is not None and told <= 1, "its question stood in the listing all the while"


def test_news_that_comes_after_an_esc_waits_for_the_three_minutes_too(night: Night) -> None:
    night.is_at("working")
    night.esc()
    night.news()
    for minute in (0, 1, 2):
        night.passes(minute)
        assert night.wakes() == 0, minute

    night.passes(4)
    assert night.wakes() == 1


@pytest.mark.parametrize("later", [0, 1], ids=["news-before", "news-a-minute-after"])
@pytest.mark.parametrize(
    ("state", "hooks"),
    [
        *(("working", minutes) for minutes in (0, 20, 28, 29, 31, 40)),
        *(("attention", minutes) for minutes in (28, 29, 31, 40)),
    ],
)
def test_the_three_minutes_hold_however_old_its_last_hook_is(
    state: str, hooks: int, later: int, night: Night
) -> None:
    """Claude Code says nothing between a turn's start and its end: a turn that a person stops
    after half an hour was typed to at the next pass, as they read."""
    night.is_at(state)
    _rests_for(night, hooks)
    night.quiet_since(seconds=0)
    if not later:
        night.news()
    night.esc()
    woken = None
    for quarter in range(8 * 4):
        if later and quarter == later * 4:
            night.news()
        night.passes(quarter / 4)
        if night.wakes():
            woken = quarter / 4
            break

    assert woken is not None and 3 <= woken <= 6, woken


@pytest.mark.parametrize(("hooks", "wakes_at"), [(0, 31), (40, 4)])
def test_a_post_alone_wakes_it_after_an_esc_where_nothing_else_asks(
    hooks: int, wakes_at: int, night: Night
) -> None:
    """No app, no service, no ``rlx watch``: only a post looks. Not as the person reads."""
    night.is_at("working")
    _rests_for(night, hooks)
    night.esc()
    for minute in (0, 1, 2):
        night.later = timedelta(minutes=minute)
        night.news(f"result {minute}")
        assert night.wakes() == 0, minute

    night.later = timedelta(minutes=wakes_at)
    night.news("the last result")
    assert night.wakes() == 1


@pytest.mark.parametrize("read", [True, False], ids=["a-look-read-it", "no-look-did"])
@pytest.mark.parametrize("night", ["claude"], indirect=True)
def test_a_question_closed_with_esc_has_the_three_minutes_too(
    read: bool, night: Night, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The look at the questions takes it for closed, and the board says that the manager waits."""
    monkeypatch.setattr(questions, "_utc", night.now)

    def look() -> None:
        monkeypatch.setattr(questions, "_next_look", 0.0)
        questions.look()

    night.is_at("working")
    me = night.manager
    team_service.hook_notification(
        me.session_id or "", me.cwd, "Claude needs you", notification_type="permission_prompt"
    )
    night.shows(question_suite._asks())
    night.news()
    if read:
        look()
    night.shows(night.idle)
    night.esc()
    woken = None
    for quarter in range(1, 6 * 4):
        look()
        night.passes(quarter / 4)
        if night.wakes():
            woken = quarter / 4
            break

    assert woken is not None and 3 <= woken <= 4, woken


def test_an_esc_after_a_new_turn_has_its_own_three_minutes(night: Night) -> None:
    """What was seen idle before that turn is no measure of it."""
    night.is_at("working")
    _rests_for(night, 40)
    night.esc()
    night.news()
    night.passes(0)
    night.later = timedelta(minutes=1)
    night.is_at("working")
    night.later = timedelta(minutes=45)
    night.esc()

    for minute in (45, 46, 47):
        night.passes(minute)
        assert night.wakes() == 0, minute
    night.passes(49)
    assert night.wakes() == 1


@pytest.mark.parametrize("night", ["claude"], indirect=True)
def test_a_manager_at_its_usage_limit_is_not_typed_to_for_its_empty_box(night: Night) -> None:
    """Its hooks are old and its box is idle there too, for as long as the limit lasts."""
    with store_session() as store:
        store.mark_limited(night.manager.session_id or "", night.now() + timedelta(hours=5))
    _rests_for(night, 40)
    night.news()

    for minute in (0, 1, 4, 10, 60, 240):
        night.passes(minute)
        assert night.wakes() == 0, minute


def test_a_prompt_of_the_persons_gets_no_wake_on_top(night: Night) -> None:
    """Its hook marks the prompt first, and then hands over the news. The net came in between."""
    night.shows(night.in_the_way)
    night.news()
    night.later = timedelta(minutes=1)
    with store_session() as store:
        store.mark_prompted(night.manager.session_id or "", night.now())
    night.shows(night.idle)

    for minute in (1, 2, 3):
        night.passes(minute)
        assert night.wakes() == 0, minute
    night.passes(5)
    assert night.wakes() == 1, "its hook died there, and the news is still unread"


def test_a_draft_in_a_window_that_draws_a_clock_is_the_persons_too(night: Night) -> None:
    """It read as at work for as long as it drew: not woken, and nobody was told."""
    _rests_for(night, 40)
    night.shows(night.in_the_way)
    night.draws = True
    night.news()

    woken, told = night.walk()

    assert woken is None and told is not None and told <= 16 and night.tmux.typed == []


def test_more_news_than_a_prompt_shows_is_read_to_its_end_past_the_limit(night: Night) -> None:
    """The rest is older than the wake that brought the first page, so nobody asked again. From a
    full hour on: in a new one the turn's end hands the rest over, with no wake."""
    first = 60 - datetime.now(tz=UTC).minute
    night.later = timedelta(minutes=first)
    me = night.manager.session_id or ""
    night.is_at("working")
    for n in range(40):
        night.news(f"result {n}")
    with store_session() as store:
        key = team_service.continuation_key(me, night.now())
        store.set_meta(key, str(team_service.continuation_cap()))

    for minute in range(1, 21):
        team_service.hook_stop(me, night.project.root)
        night.passes(first + minute)
        if not night.unread():
            break

    assert not night.unread() and night.wakes() > 1


def test_what_stands_in_its_window_all_night_is_the_persons(night: Night) -> None:
    """Codex's and Kimi Code's prompt is read off the screen: with something there the wake was
    refused before it was held, and with no mark nobody was told."""
    night.shows(night.in_the_way)
    night.news()

    woken, told = night.walk()

    assert (woken, told) == (None, 16) and night.tmux.typed == [], "and no key is pressed"
    assert night.need() == needs.WAITING

    night.shows(night.idle)
    night.passes(481)
    assert night.wakes() == 1 and not night.unread() and night.need() is None


# --- and what does not go on all night ------------------------------------------------------------


def _thank_one_another(
    night: Night, awake: dict[str, FleetAgent], *, every: int
) -> dict[str, list[int]]:
    """A manager and its agent that answer each note with one, a turn each so many minutes: how
    many turns each had in every hour of eight, from the full hour on."""
    pair = {"manager": night.manager, "coder-1": night.coder}
    awake[night.coder.pane_id] = night.coder
    turns = {label: [0] * 8 for label in pair}
    first = 60 - datetime.now(tz=UTC).minute
    night.later = timedelta(minutes=first)
    team_service.add_note("thank you", to_role="coder-1", cwd=night.project.root)
    last = 0
    for minute in range(0, 8 * 60, every):
        if minute - last > 30 and minute % 15:
            continue  # both at rest for half an hour: a look each quarter will do
        night.passes(first + minute)
        for label, other in (("coder-1", "manager"), ("manager", "coder-1")):
            me = pair[label].session_id or ""
            with store_session() as store:
                session = store.get_session(me)
            if session is None or session.state != "working":
                continue
            turns[label][minute // 60] += 1
            last = minute
            team_service.add_note(
                f"thank you, {minute}", to_role=other, session_ref=me, cwd=night.project.root
            )
            team_service.hook_stop(me, night.project.root)
    return turns


@pytest.mark.parametrize("night", ["claude"], indirect=True)
@pytest.mark.parametrize(
    ("every", "hours"),
    [
        (1, [60, 1, 0, 0, 0, 0, 0, 0]),
        (2, [30, 30, 1, 0, 0, 0, 0, 0]),
    ],
    ids=["a-turn-a-minute", "every-two"],
)
def test_a_manager_and_its_agent_that_thank_one_another_come_to_rest(
    every: int, hours: list[int], night: Night, awake: dict[str, FleetAgent]
) -> None:
    """Each wake is a turn, and each turn a note to the other. A manager's wakes have no limit, and
    its note wakes its agent past the first one: they went on all night. Up to 60 notes of its own
    in three hours now: by the hour, neither of these paces was ever stopped.
    The manager reads that its note waits as it writes it. A line of its own 15 minutes later was
    a turn, in the next hour by then, and began the round anew."""
    assert team_service.continuation_cap() == 30

    turns = _thank_one_another(night, awake, every=every)

    assert turns["coder-1"] == hours, turns
    assert turns["manager"] == hours, turns
