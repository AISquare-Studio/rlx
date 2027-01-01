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

from aisquare.core import store as store_module
from aisquare.core.store import store_session
from aisquare.core.tmux import TmuxError
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import held_wakes, needs
from aisquare.services import team as team_service
from tests import test_delivery_guards as guards
from tests import test_note_wakes as notes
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
PASSES = (0, 1, 2, 14, 16, 17, 29, 31, 32, 33, 61, 120, 240, 480)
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
        for module, name in (
            (team_service, "_now"),
            (fleet_service, "_now"),
            (held_wakes, "_utc"),
        ):
            monkeypatch.setattr(module, name, self.now)
        monkeypatch.setattr(store_module, "_now_iso", lambda: self.now().isoformat())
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

    def hook(self, event: str) -> None:
        """What the agents of Codex and Kimi Code say of an Esc; Claude Code says nothing."""
        if self.manager.agent in ("codex", "kimi"):
            assert event == "interrupt"
            self.is_at("waiting")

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
    night.hook("interrupt")


def _esc_at_a_question(night: Night) -> None:
    night.is_at("attention")
    night.news()
    night.quiet_since(seconds=-1)
    night.hook("interrupt")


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


def _its_window_had_just_printed(night: Night) -> None:
    """After half an hour its hooks are no word any more: its window alone says that it works."""
    with store_session() as store:
        then = (night.now() - timedelta(minutes=40)).isoformat()
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE team_session SET last_seen_at = ? WHERE id = ?",
            (then, night.manager.session_id),
        )
        store._conn.commit()  # type: ignore[attr-defined]
    night.quiet_since(seconds=1)
    night.news()


class Moment(NamedTuple):
    happens: Callable[[Night], None]
    by: int
    """The pass that wakes it, at the latest."""


MOMENTS = {
    "its turn was ended with Esc": Moment(_esc_in_its_turn, 1),
    "it was at a question, closed with Esc": Moment(_esc_at_a_question, 32),
    "tmux did not answer once": Moment(_tmux_did_not_answer_once, 1),
    "the limit of the hour": Moment(_at_its_limit_of_the_hour, 1),
    "its window had just printed": Moment(_its_window_had_just_printed, 1),
}


@pytest.mark.parametrize("moment", list(MOMENTS))
def test_it_is_woken_though_its_news_found_it_busy(moment: str, night: Night) -> None:
    """Only a later post asked again, and after the last result none comes."""
    happens, by = MOMENTS[moment]
    happens(night)

    woken, told = night.walk()

    assert woken is not None and woken <= by, (woken, told)
    assert night.wakes() == 1 and not night.unread()
    if woken > 15:
        assert told is not None and told <= 1, "its question stood in the listing all the while"


def test_more_news_than_a_prompt_shows_is_read_to_its_end_past_the_limit(night: Night) -> None:
    """The rest is older than the wake that brought the first page, so nobody asked again."""
    night.is_at("working")
    for n in range(40):
        night.news(f"result {n}")
    notes._has_had_its_wakes(night.manager)

    for minute in range(1, 21):
        team_service.hook_stop(night.manager.session_id or "", night.project.root)
        night.passes(minute)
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
