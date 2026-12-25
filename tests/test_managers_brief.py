"""A manager's brief can be read again, whole (MM1): what a person gave it to do is its first
message, and later sessions of its start with a fair part of it and the command for the rest."""

from __future__ import annotations

import json

import pytest

from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import managers
from aisquare.services import team as team_service
from tests.test_managers_add import _run, _starts_at_once, one
from tests.test_managers_fleet import (
    Pair,
    _hears_its_start,
    claude_box,
    claude_on_path,
    pair,
    project,
    repo,
    tmux,
)
from tests.test_managers_heard import _close_docs
from tests.test_managers_limits import _as

__all__ = ["_starts_at_once", "claude_box", "claude_on_path", "one", "pair", "project", "repo"]
__all__ += ["tmux"]

pytestmark = pytest.mark.usefixtures("claude_box")

LONG = "Write the guide.\n\n" + "\n".join(f"- page {n}: what a reader asks" for n in range(200))


def _briefed(pair: Pair, brief: str, name: str = "docs") -> None:
    with store_session() as store:
        store._conn.execute(  # type: ignore[attr-defined]
            "UPDATE manager_board SET brief = ? WHERE name = ?", (brief, name)
        )
        store._conn.commit()  # type: ignore[attr-defined]


def _pack(pair: Pair, label: str = "docs", source: str = "clear") -> str:
    said = _hears_its_start(pair.now()[label], pair.project, pair.monkeypatch, source)
    assert said is not None
    return said


@pytest.mark.parametrize("source", ["startup", "clear", "compact"])
def test_a_start_shows_a_fair_part_and_names_what_prints_the_rest(source: str, pair: Pair) -> None:
    _briefed(pair, LONG)
    said = _pack(pair, source=source)
    shown = [line for line in LONG.splitlines() if line and line in said]
    assert sum(map(len, shown)) >= 1_000
    assert "- page 199:" not in said and " docs` prints it all" in said
    assert team_service.hook_size(said) <= team_service.START_CAP


def test_a_short_brief_is_shown_whole_and_names_no_command(pair: Pair) -> None:
    _briefed(pair, "The guide.\n\nAsk the person before a page is dropped.")
    said = _pack(pair)
    assert "The guide." in said and "Ask the person before a page is dropped." in said
    assert "fleet brief" not in said


def test_a_brief_of_one_endless_line_is_cut_too(pair: Pair) -> None:
    _briefed(pair, "é" * 9_000)
    said = _pack(pair)
    assert 500 <= said.count("é") <= 1_500 and " docs` prints it all" in said
    assert team_service.hook_size(said) <= team_service.START_CAP


@pytest.mark.parametrize("who", ["docs", "coder-2"])
def test_a_manager_and_its_agent_read_its_whole_brief(who: str, pair: Pair) -> None:
    _briefed(pair, LONG)
    code, said = _as(pair, who, "fleet", "brief")
    assert code == 0 and " ".join(LONG.split()) in said, said


@pytest.mark.parametrize("who", ["a person", "manager", "coder-1"])
def test_anyone_reads_it_by_its_name(who: str, pair: Pair) -> None:
    _briefed(pair, LONG)
    code, said = _as(pair, who, "fleet", "brief", "docs")
    assert code == 0 and " ".join(LONG.split()) in said, said


def test_one_that_is_closed_can_still_be_read(pair: Pair) -> None:
    _briefed(pair, LONG)
    _close_docs(pair)
    code, said = _as(pair, "a person", "fleet", "brief", "docs")
    assert code == 0 and " ".join(LONG.split()) in said, said


def test_a_person_says_whose(pair: Pair) -> None:
    code, said = _as(pair, "a person", "fleet", "brief")
    assert code != 0 and "manager, docs" in said, said
    code, said = _as(pair, "a person", "fleet", "brief", "api")
    assert code != 0 and "no manager called 'api'" in said and "manager, docs" in said, said


def test_one_that_was_given_none_says_so(pair: Pair) -> None:
    code, said = _as(pair, "manager", "fleet", "brief")
    assert code == 0 and "manager was given no brief" in said, said
    code, said = _as(pair, "manager", "--json", "fleet", "brief")
    assert code == 0 and json.loads(said) == {"manager": "manager", "work": None, "brief": None}


def test_with_one_manager_there_is_none(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, said = _run(project, monkeypatch, "fleet", "brief")
    assert code == 0 and "manager was given no brief" in said, said


def test_what_a_person_gave_it_is_what_it_reads(
    one: FleetAgent, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet_service.add_manager(project, "docs", "the guide", brief=LONG)
    name, part = managers.given(project, "docs")
    assert part is not None and (name, part.work) == ("docs", "the guide")
    assert part.brief.endswith(LONG.strip())
    code, said = _run(project, monkeypatch, "--json", "fleet", "brief", "docs")
    assert code == 0 and json.loads(said)["brief"] == part.brief
