"""Where one agent stands against the one model for every agent (UM1), and what leads from one
state to the next: the table ``one_model.LEADS_TO``, each line of it walked with a fleet. Random
walks across it, with Codex and Kimi Code too, are tests/test_one_model_walks.py's."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import fields, replace
from itertools import product
from pathlib import Path
from typing import Any, get_args

import pytest

from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model, settings
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import CLAUDE, OPUS, SONNET, Fleet, fleet_of
from tests.test_fleet_service import FakeTmux

HAIKU, NEWER = "claude-haiku-5-5", "claude-opus-5-7"

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture
def fleet(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


def _looks() -> dict[str, one_model.Look]:
    """Every agent as the page reads it, by its label."""
    with store_session() as store:
        return {look.row.label: look for look in one_model._all(one_model._Looking(store, _now()))}


def _now() -> Any:
    return one_model._now()


def _at(label: str) -> str | None:
    look = _looks().get(label)
    return look.state if look is not None else None


class Killed(BaseException):
    """The worker's process ends here."""


# --- each state, as a fleet comes to it ----------------------------------------------------------


def _due(fleet: Fleet) -> str:
    label = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    return label


def _switching(fleet: Fleet) -> str:
    label = _due(fleet)
    _is_stopped(fleet, label)
    return label


def _started(fleet: Fleet) -> str:
    label = _due(fleet)
    assert fleet.work() == 1
    return label


def _on(fleet: Fleet) -> str:
    label = _started(fleet)
    fleet.turn(label, OPUS)
    return label


def _strayed(fleet: Fleet) -> str:
    """One that had its move and ran the choice, and answers by another model since."""
    label = _on(fleet)
    fleet.turn(label, SONNET)
    return label


def _back(fleet: Fleet) -> str:
    label = _started(fleet)
    fleet.turn(label, HAIKU)
    return label


def _cannot(fleet: Fleet) -> str:
    """One that was never tried: the first agent of its account was, and went back."""
    first = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(first, SONNET)
    label = _due(fleet)
    assert fleet.work() == 1
    fleet.turn(first, HAIKU)
    assert fleet.work() == 1 and _at(first) == "cannot"
    return label


def _sent_back(fleet: Fleet) -> str:
    """The one that was tried, and is back on what it had."""
    label = _back(fleet)
    assert fleet.work() == 1
    return label


def _failed(fleet: Fleet) -> str:
    label = _due(fleet)
    _is_refused(fleet, label)
    return label


def _named(fleet: Fleet) -> str:
    label = _due(fleet)
    _is_named_a_model(fleet, label)
    return label


def _own(fleet: Fleet) -> str:
    label = _due(fleet)
    fleet.monkeypatch.setattr(one_model._Looking, "routed", lambda self, kind, slot: True)
    return label


STATES: dict[one_model.State, Callable[[Fleet], str]] = {
    "due": _due,
    "switching": _switching,
    "started": _started,
    "on": _on,
    "back": _back,
    "cannot": _cannot,
    "failed": _failed,
    "named": _named,
    "own": _own,
}


# --- each event ----------------------------------------------------------------------------------


def _is_stopped(fleet: Fleet, label: str) -> None:
    def dies(*args: Any, **kwargs: Any) -> Any:
        raise Killed

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "_respawn", dies)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with pytest.raises(Killed):
            fleet.work()


def _is_started(fleet: Fleet, label: str) -> None:
    fleet.work()


def _is_refused(fleet: Fleet, label: str) -> None:
    def refuses(*args: Any, **kwargs: Any) -> Any:
        raise fleet_service.FleetError("no room")

    with fleet.monkeypatch.context() as patched:
        patched.setattr(fleet_service, "restart", refuses)
        for _ in range(one_model.CUT_OFF_TRIES):
            assert fleet.work() == 0


def _exits(fleet: Fleet, label: str, status: int = 1) -> None:
    with store_session() as store:
        store.end_fleet_agent_if_live(fleet.row(label).id, exit_status=status, ended_by="died")


def _a_person_starts_it(fleet: Fleet, label: str) -> None:
    fleet_service.restart(fleet.project, label)


def _its_account(fleet: Fleet, label: str, can: bool) -> None:
    """What the first agent of its account says, another than this one."""
    look = _looks()[label]
    with store_session() as store:
        held = one_model._Looking(store, _now()).standing(look.kind)
        said = one_model._account_of(store, look.kind, look.row, held)
        said = replace(said, label="another", row="agt_another", leaves=None)
        one_model._answered(store, look.kind, look.slot, said, can=can)


def _is_named_a_model(fleet: Fleet, label: str) -> None:
    fleet_service.restart(fleet.project, label, model="haiku")


def _another_choice(fleet: Fleet, label: str) -> None:
    fleet.tick("fable", "medium")
    fleet.later()


def _a_newer_one(fleet: Fleet, label: str) -> None:
    """On its own account, or on another where its own cannot run the choice: the choice has
    been Opus 5.6 until then."""
    look = _looks()[label]
    if look.state in ("cannot", "back"):
        with store_session() as store:
            since = one_model._Looking(store, _now()).standing(look.kind).since.isoformat()
            for model in (OPUS, NEWER):
                one_model._saw(store, look.kind, one_model._Account(since), look, model)
        return
    for model in (OPUS, NEWER):
        fleet.turn(fleet.spawn().label, model)


def _tries_again(fleet: Fleet, label: str) -> None:
    settings.try_one_model_again(CLAUDE, _looks()[label].slot)


def _turn(model: str) -> Callable[[Fleet, str], None]:
    def ends(fleet: Fleet, label: str) -> None:
        fleet.turn(label, model)

    return ends


EVENTS: dict[one_model.Event, Callable[[Fleet, str], None]] = {
    "it is stopped for the switch": _is_stopped,
    "it is started again": _is_started,
    "that is refused": _is_refused,
    "it stops with an error as it starts": _exits,
    "a person starts it again": _a_person_starts_it,
    "a reply of it is by the choice": _turn(OPUS),
    "a reply of it, its account's first, is by another model": _turn(HAIKU),
    "a later reply of it is by another model": _turn(SONNET),
    "its account turns out not to run the choice": lambda f, one: _its_account(f, one, False),
    "its account turns out to run the choice": lambda f, one: _its_account(f, one, True),
    "its account, that sent it back, turns out to run the choice": lambda f, one: _its_account(
        f, one, True
    ),
    "a reply there is by a newer model": _a_newer_one,
    "a person has its account tried again": _tries_again,
    "a person names a model for it": _is_named_a_model,
    "a person changes the choice": _another_choice,
}

ANOTHER_WAY_THERE: dict[tuple[one_model.State, one_model.Event], Callable[[Fleet], str]] = {
    ("cannot", "its account, that sent it back, turns out to run the choice"): _sent_back,
    ("started", "a reply there is by a newer model"): _strayed,
    ("started", "a person has its account tried again"): _strayed,
}
"""The agent that a line of the table is of, where not each one in that state is."""
IN_THE_MIDDLE = ("switching", "that is refused for the moment")
LINES = [
    (state, event, to)
    for state, events in one_model.LEADS_TO.items()
    for event, to in events.items()
    if (state, event) != IN_THE_MIDDLE
]


@pytest.mark.parametrize(("state", "event", "to"), LINES)
def test_what_leads_from_one_state_to_the_next(
    fleet: Fleet, state: one_model.State, event: one_model.Event, to: one_model.State
) -> None:
    label = ANOTHER_WAY_THERE.get((state, event), STATES[state])(fleet)
    assert _at(label) == state
    EVENTS[event](fleet, label)
    assert _at(label) == to


def test_one_that_was_spawned_on_the_choice_has_nothing_to_go_back_to(fleet: Fleet) -> None:
    """Its first reply says that its account runs another model: neither it nor any other agent
    there is stopped to find that out."""
    other = fleet.spawn(model="sonnet", effort="low").label
    fleet.turn(other, SONNET)
    fleet.tick("opus", "high")
    label = fleet.spawn().label
    fleet.later()
    assert (_at(label), _at(other)) == ("started", "due")
    fleet.turn(label, HAIKU)
    assert (_at(label), _at(other)) == ("cannot", "cannot")
    before = {one: fleet.row(one).id for one in (label, other)}
    assert fleet.work() == 0 and {one: fleet.row(one).id for one in before} == before
    assert fleet.line().startswith("plain claude cannot use Opus: its 2 agents stay on ")


def test_a_refusal_for_the_moment_leaves_it_to_be_switched(fleet: Fleet) -> None:
    """The one line of the table that begins inside a switch whose agent still runs."""
    label, seen = _due(fleet), list[str | None]()

    def refuses(*args: Any, after_mark: Callable[[], None], **kwargs: Any) -> Any:
        after_mark()
        seen.append(_at(label))
        raise fleet_service.BesideAQuit

    fleet.monkeypatch.setattr(fleet_service, "restart", refuses)
    assert fleet.work() == 0
    seen.append(_at(label))
    state, event = IN_THE_MIDDLE
    assert seen == [state, one_model.LEADS_TO["switching"]["that is refused for the moment"]]
    assert event in one_model.LEADS_TO["switching"]


def test_one_that_was_sent_back_is_not_switched_a_second_time(fleet: Fleet) -> None:
    """Should another agent there run the choice after all, that is said: a person's restart
    puts this one on it."""
    label = _sent_back(fleet)
    _its_account(fleet, label, True)
    assert fleet.work() == 0
    assert fleet.line() == (
        f"{label} could not switch: its account could not run Opus when it tried."
    )
    _a_person_starts_it(fleet, label)
    assert fleet.launched() == ("opus", "high")
    fleet.turn(label, OPUS)
    assert _at(label) == "on"


@pytest.mark.parametrize("state", ["started", "on", "cannot", "failed", "named", "own"])
def test_nothing_else_moves_an_agent(fleet: Fleet, state: one_model.State) -> None:
    """Hours of looks, and another agent that could not be started: none is switched twice."""
    label = STATES[state](fleet)
    before = fleet.row(label).id
    other = fleet.spawn(model="sonnet", effort="low").label
    _exits(fleet, other)
    for _ in range(5):
        fleet.later(3600)
        one_model.switch_waiting()
        assert fleet.work() == 0
    assert _at(label) == state and fleet.row(label).id == before


@pytest.mark.parametrize("state", [state for state in STATES if state not in ("switching", "back")])
def test_unticking_stops_no_agent_but_the_one_on_its_way_back(
    fleet: Fleet, state: one_model.State
) -> None:
    """What becomes of that one is tests/test_one_model_owed.py's."""
    label = STATES[state](fleet)
    before = fleet.row(label).id
    fleet.untick()
    fleet.later()
    assert fleet.work() == 0 and _at(label) is None
    assert fleet.row(label).id == before


# --- the decision by itself ----------------------------------------------------------------------


def test_the_table_and_the_decision_speak_of_the_same_states() -> None:
    states, events = set(get_args(one_model.State)), set(get_args(one_model.Event))
    lines = one_model.LEADS_TO
    assert set(lines) == states == set(STATES)
    assert {event for each in lines.values() for event in each} == events
    assert {to for each in lines.values() for to in each.values()} <= states
    assert set(EVENTS) == events - {"that is refused for the moment"}
    names = [field.name for field in fields(one_model._Facts)]
    decided = [
        (one, one_model._state(one))
        for given in product((False, True), repeat=len(names))
        for one in [one_model._Facts(**dict(zip(names, given, strict=True)))]
    ]
    assert {state for _, state in decided} == states
    for facts, state in decided:
        moves = state in one_model._MOVES
        assert not (moves and (facts.own or facts.named)), "a person's, or another company's"
        if state == "back":
            assert facts.was and facts.refused and not facts.ran_it, "only from its own try"
        if state == "due":
            assert not (facts.tried or facts.asked or facts.leaves), "once"
            assert facts.ran_it or not facts.refused, "nor on an account that cannot"
        if state == "on":
            assert facts.ran_it and facts.asked, "only by a reply"
