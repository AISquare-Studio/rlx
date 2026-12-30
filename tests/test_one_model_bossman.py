"""Bossman (BM1) and the managers it talks to are switched to the one model for every agent (UM1)
as any other agent is, and that start is rlx's own: nobody asked Bossman for anything by it."""

from __future__ import annotations

from dataclasses import replace

import pytest

from aisquare.core.store import store_session
from aisquare.models import BOSSMAN, FleetAgent
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services.captain import state as captain_state
from aisquare.services.fleet import FleetError
from tests import test_fleet_service as fleet_suite
from tests import test_managers_fleet as managers_suite
from tests.one_model_fleet import SONNET, Fleet, fleet_of
from tests.test_first_prompt_delivery import _first_file
from tests.test_fleet_service import _command
from tests.test_managers_fleet import Pair
from tests.test_managers_whose_words import captain_up
from tests.test_one_model_cut_off import _killed_in

claude_box = managers_suite.claude_box
claude_on_path = managers_suite.claude_on_path
clock = fleet_suite.clock
pair = managers_suite.pair
project = managers_suite.project
repo = managers_suite.repo
tmux = managers_suite.tmux


@pytest.fixture
def fleet(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> Fleet:
    pair.start(BOSSMAN)
    fleet = fleet_of(pair.tmux, pair.project, monkeypatch)
    fleet.mode = "auto"  # as each window of the pair shows
    return fleet


def _asked(fleet: Fleet, label: str) -> bool:
    with store_session() as store:
        return managers.asked_by_a_person(store, fleet.row(label).session_id)


@pytest.mark.parametrize("label", [BOSSMAN, "docs"])
def test_it_is_switched_and_what_rlx_tells_it_is_no_word_of_its_persons(
    fleet: Fleet, label: str
) -> None:
    before = fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    assert fleet.work() == 1 and fleet.launched() == ("opus", "high")
    after = fleet.row(label)
    assert after.id != before.id
    assert (after.session_id, after.role, after.manager) == (
        before.session_id,
        before.role,
        before.manager,
    )
    told = _first_file(_command(fleet.tmux)).read_text(encoding="utf-8")
    assert "restarted with your session on Opus" in told
    fleet.begin(after, told)
    assert not _asked(fleet, label), "rlx said that, not its person"
    fleet.asks(after, "stop docs, please")
    assert _asked(fleet, label), "the control"


@pytest.mark.parametrize("label", [BOSSMAN, "docs", "manager"])
def test_no_other_takes_its_seat_while_it_is_between_its_stop_and_its_start(
    fleet: Fleet, pair: Pair, label: str
) -> None:
    """There is one of each: a new one would be taken for the one that is on its way back, and
    that one's conversation be left without a word."""
    before = fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    _killed_in(fleet, "_respawn")

    def another() -> FleetAgent:
        if label == BOSSMAN:
            return pair.start(BOSSMAN)
        return pair.start("manager", manager=label)

    with pytest.raises(FleetError) as refused:
        another()
    assert f"{label} is being switched to another model ({before.id})" in str(refused.value)
    assert "fleet restart" in str(refused.value) and "fleet stop" in str(refused.value)
    fleet.work()
    assert fleet.row(label).session_id == before.session_id, "it is back, and is itself"


@pytest.mark.parametrize("label", [BOSSMAN, "docs"])
def test_its_seat_is_free_once_its_person_ends_it(fleet: Fleet, pair: Pair, label: str) -> None:
    """The way out that the refusal names, should nothing bring it back."""
    before = fleet.turn(label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    _killed_in(fleet, "_respawn")
    fleet_service.stop(fleet.project, label)
    new = pair.start(BOSSMAN) if label == BOSSMAN else pair.start("manager", manager=label)
    assert new.label == label and new.session_id != before.session_id
    assert fleet.work() == 0 and fleet.row(label).id == new.id


@pytest.mark.needs_captain
def test_the_captains_seat_is_kept_for_it_as_well(fleet: Fleet) -> None:
    captain = captain_up(fleet.tmux)
    here = replace(fleet, project=captain_state.home_project())
    before = here.turn(captain.label, SONNET)
    fleet.tick("opus", "high")
    fleet.later()
    _killed_in(fleet, "_respawn")
    with pytest.raises(FleetError, match="captain is being switched to another model"):
        captain_up(fleet.tmux)
    fleet.work()
    assert here.row(captain.label).session_id == before.session_id
