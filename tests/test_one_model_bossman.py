"""Bossman (BM1) and the managers it talks to are switched to the one model for every agent (UM1)
as any other agent is, and that start is rlx's own: nobody asked Bossman for anything by it."""

from __future__ import annotations

import pytest

from aisquare.core.store import store_session
from aisquare.models import BOSSMAN
from aisquare.services import managers
from tests import test_fleet_service as fleet_suite
from tests import test_managers_fleet as managers_suite
from tests.one_model_fleet import SONNET, Fleet, fleet_of
from tests.test_first_prompt_delivery import _first_file
from tests.test_fleet_service import _command
from tests.test_managers_fleet import Pair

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
