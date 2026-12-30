"""One day with three managers, lived twice: the person talks to each of them, and the person
talks to Bossman (BM1). No manager is woken more often for it, and Bossman only for what is said
to it."""

from __future__ import annotations

from collections import Counter

import pytest

from aisquare.models import BOSSMAN
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers_add import _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _read_up,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_heard import _third
from tests.test_managers_limits import _as
from tests.test_managers_whose_words import _stops, _submits

__all__ = ["_starts_at_once", "claude_box", "claude_on_path", "pair", "project", "repo", "tmux"]

pytestmark = pytest.mark.usefixtures("claude_box")

DAY: tuple[tuple[str, str], ...] = (
    ("manager", "Start with the routes."),
    ("news", "manager"),
    ("docs", "The guide needs a page on gift cards."),
    ("news", "docs"),
    ("news", "api"),
    ("news", "manager"),
    ("all", "The release is on Tuesday."),
    ("news", "api"),
    ("api", "Does Tuesday hold for the API?"),
    ("news", "docs"),
    ("news", "manager"),
    ("news", "api"),
)
"""What happens: news of one manager's agent, or what the person says and to whom."""


def _turns(pair: Pair) -> Counter[str]:
    """How many turns were begun in each agent's pane since the last look: one for each line
    typed there. All of them read what there is and are at rest again."""
    labels = {row.pane_id: row.label for row in pair.now().values()}
    began = Counter(labels[pane] for pane, how, _ in pair.tmux.typed if how != "key")
    pair.read_all()
    return began


def _day(pair: Pair, *, through: bool) -> Counter[str]:
    """:data:`DAY`, its person's words said to each manager or ``through`` Bossman."""
    names = ("manager", "docs", "api")
    agents = {name: pair.start("coder", spawned_by=pair.now()[name].session_id) for name in names}
    boss = pair.start(BOSSMAN) if through else None
    pair.read_all()
    turns: Counter[str] = Counter()
    for what, words in DAY:
        if what == "news":
            team_service.add_note(
                "One more is done.", kind="result", session_ref=agents[words].session_id
            )
            turns += _turns(pair)
            continue
        to = names if what == "all" else (what,)
        if boss is not None:
            _submits(boss, words)
            turns[BOSSMAN] += 1
        for name in to:
            who, said = ("a person", (words,)) if boss is None else (BOSSMAN, ("--quote", words))
            code, out = _as(pair, who, "fleet", "tell", name, *said)
            assert code == 0, out
        if boss is not None:
            _stops(boss)
            _read_up(boss)
        turns += _turns(pair)
        if boss is None:
            continue  # each answers in its own pane, where the person is
        for name in to:
            session = pair.now()[name].session_id
            team_service.add_note("It does.", session_ref=session, to_role=BOSSMAN)
            turns += _turns(pair)
    fleet_service.tend_managers()
    return turns + _turns(pair)


@pytest.mark.parametrize("through", [False, True], ids=["before", "after"])
def test_a_day_wakes_no_manager_more_often_with_bossman(through: bool, pair: Pair) -> None:
    _third(pair)
    turns = _day(pair, through=through)
    print("TURNS", "after" if through else "before", dict(sorted(turns.items())))
    managers = {name: turns.pop(name) for name in ("manager", "docs", "api")}
    # Each is woken for its own agents' news and for what the person has to say to it.
    assert managers == {
        name: sum(what in (name, "all") or (what, whose) == ("news", name) for what, whose in DAY)
        for name in managers
    }
    said = sum(what != "news" for what, _ in DAY)
    answers = said + 2  # all three answer what was said to all
    assert dict(turns) == ({BOSSMAN: said + answers} if through else {})
