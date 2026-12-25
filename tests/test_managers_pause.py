"""Pausing and resuming one of several managers with its agents at a shell (MM1): the same agents,
and the same rule for the project's signal, as picking them in the app's list."""

from __future__ import annotations

import json

import pytest

from aisquare.cli.ui.views.fleet_bulk import picked_plan
from aisquare.core.store import store_session
from aisquare.services import fleet as fleet_service
from aisquare.services import team as team_service
from tests.test_managers_add import _run, _starts_at_once
from tests.test_managers_fleet import (
    Pair,
    _at_rest,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_limits import _as

__all__ = ["_starts_at_once", "claude_box", "claude_on_path", "pair", "project", "repo", "tmux"]

pytestmark = pytest.mark.usefixtures("claude_box")


def _asleep(pair: Pair) -> set[str]:
    return {label for label, row in pair.now().items() if row.paused_at is not None}


def _signal(pair: Pair) -> bool:
    return fleet_service.is_paused(pair.project)


def test_one_manager_is_paused_with_its_agents_and_comes_back_with_them(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(pair.project, monkeypatch, "fleet", "pause", "--manager", "docs")
    assert code == 0 and "paused 2" in said, said
    assert "coder-1" not in said and "--manager docs" in said and "fleet-paused" not in said
    assert _asleep(pair) == {"docs", "coder-2"} and not _signal(pair)

    code, said = _run(pair.project, monkeypatch, "fleet", "pause", "--manager", "docs")
    assert code == 0 and "paused 0" in said, said

    code, said = _run(pair.project, monkeypatch, "fleet", "resume", "--manager", "docs")
    assert code == 0 and "resumed 2" in said, said
    now = pair.now()
    assert _asleep(pair) == set() and all(row.ended_at is None for row in now.values())
    assert now["docs"].manager == now["coder-2"].manager == "docs"
    code, said = _run(pair.project, monkeypatch, "fleet", "resume", "--manager", "docs")
    assert code == 0 and "resumed 0" in said, said


def test_it_does_what_picking_them_in_the_app_does(pair: Pair) -> None:
    here = [pair.project]
    its_labels = ["docs", "coder-2"]
    its = {pair.now()[label].id for label in its_labels}
    shown = picked_plan(fleet_service.bulk_plan("pause", projects=here), its)
    picked = fleet_service.bulk("pause", shown=shown, projects=here)
    asleep, signal = _asleep(pair), _signal(pair)
    fleet_service.bulk("resume", projects=here)
    for label in its_labels:
        _at_rest(pair.now()[label], pair.tmux)
    named = fleet_service.bulk("pause", projects=here, manager="docs")
    assert named.ok, [one.why for one in named.receipts]
    assert (_asleep(pair), _signal(pair)) == (asleep, signal) == ({"docs", "coder-2"}, False)
    assert [one.agent.label for one in named.receipts] == its_labels
    assert [one.agent.label for one in picked.of("done")] == its_labels


def test_the_other_managers_are_never_held_by_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not where they do not run, so that none of the project's agents is left out; and one
    paused by itself stays so, with nothing said of a pause of the project."""
    team_service.add_task("the parser", session_ref=pair.manager.session_id)  # its board stays
    for label in ("manager", "coder-1"):
        fleet_service.stop(pair.project, label)
    _run(pair.project, monkeypatch, "fleet", "pause", "--manager", "docs")
    assert _asleep(pair) == {"docs", "coder-2"} and not _signal(pair)
    fleet_service.restart(pair.project, "manager")
    _at_rest(pair.now()["manager"], pair.tmux)
    fleet_service.pause_agent(pair.project, "manager")
    code, said = _run(pair.project, monkeypatch, "fleet", "resume", "--manager", "docs")
    assert code == 0 and "fleet-paused" not in said, said
    assert _asleep(pair) == {"manager"} and not _signal(pair)


def test_a_project_paused_as_a_whole_stays_so_until_the_last_is_back(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(pair.project, monkeypatch, "fleet", "pause")
    assert _asleep(pair) == {"manager", "coder-1", "docs", "coder-2"} and _signal(pair)
    code, said = _run(pair.project, monkeypatch, "fleet", "resume", "--manager", "docs")
    assert code == 0 and "stays fleet-paused: 2 agents are still paused" in said, said
    assert _asleep(pair) == {"manager", "coder-1"} and _signal(pair)
    _run(pair.project, monkeypatch, "fleet", "resume", "--manager", "manager")
    assert _asleep(pair) == set() and not _signal(pair)


def test_a_manager_pauses_its_own_agents_and_no_other_managers(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    me = pair.docs.session_id or ""
    code, said = _run(
        pair.project, monkeypatch, "fleet", "pause", "--manager", "manager", "--as", me
    )
    assert code != 0 and "ask 'manager'" in said and _asleep(pair) == set(), said
    code, said = _run(pair.project, monkeypatch, "fleet", "pause", "--manager", "docs", "--as", me)
    assert code == 0 and _asleep(pair) == {"coder-2"}, said


@pytest.mark.parametrize("who", ["coder-2", "nobody's"])
def test_only_a_person_pauses_a_manager(who: str, pair: Pair) -> None:
    """Its own coder, or an agent of nobody's, does not put it to sleep."""
    if who == "nobody's":
        who = pair.start("coder").label
    code, said = _as(pair, who, "fleet", "pause", "--manager", "docs")
    assert code != 0 and "a person's decision" in said and _asleep(pair) == set(), said


@pytest.mark.parametrize("verb", ["pause", "resume"])
def test_what_it_cannot_do_is_said_and_nothing_is_done(
    pair: Pair, monkeypatch: pytest.MonkeyPatch, verb: str
) -> None:
    code, said = _run(pair.project, monkeypatch, "fleet", verb, "--manager", "ghost")
    assert code != 0 and "no manager called 'ghost': it has manager, docs" in said, said
    for other in (["--all"], ["--managers"], ["--group", "web"]):
        code, said = _run(pair.project, monkeypatch, "fleet", verb, "--manager", "docs", *other)
        assert code == 2 and "one manager of one project" in said, said
    assert _asleep(pair) == set()


def test_its_json_names_the_manager(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = fleet_service.bulk("resume", projects=[pair.project])
    assert whole.manager is None
    code, said = _run(pair.project, monkeypatch, "--json", "fleet", "pause", "--manager", "docs")
    told = json.loads(said)
    assert code == 0 and told["manager"] == "docs" and told["signals"] == []


@pytest.mark.parametrize("word", ["--manager docs", ""], ids=["one manager", "the project"])
def test_the_line_on_the_board_names_what_brings_them_back(
    word: str, pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager's own resume; the project's, where the whole of it is paused."""
    code, said = _run(pair.project, monkeypatch, "fleet", "pause", *word.split())
    assert code == 0, said
    with store_session() as store:
        events = store.recent_events(pair.project.id, limit=20)
    lines = [event.text for event in events if event.kind == "agent_paused"]
    assert len(lines) == (2 if word else 4) and all("fleet resume" in line for line in lines)
    assert {"--manager docs" in line for line in lines} == {bool(word)}, lines


def test_a_project_with_one_manager_has_no_use_for_it(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.stop_manager(pair.project, "docs")
    code, said = _run(pair.project, monkeypatch, "fleet", "pause", "--manager", "manager")
    assert code != 0 and "has one manager" in said and _asleep(pair) == set(), said
