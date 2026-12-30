"""The captain's check of its owner's words, where they call the roles by names (NT1).

It stops, restarts and spawns only on words that name what it acts on, and refuses words that name
another. A theme is dressing, so it takes and refuses with a role's name exactly what it does with
the role's own word in the plain names: the person is understood, and never for the other agent.
"""

from __future__ import annotations

import functools
from datetime import UTC, datetime
from typing import NoReturn

import pytest
from typer.testing import CliRunner

pytest.importorskip("mcp", reason="the [serve] extra is not installed")

from aisquare.cli.app import app
from aisquare.core.role_names import OWN, PLAIN, ROLES, THEMES, names_of
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, ProjectInfo
from aisquare.services import fleet
from aisquare.services import settings as settings_service
from aisquare.services.captain import actions
from aisquare.services.captain import state as captain_state
from aisquare.services.captain.errors import Ask, Refused
from tests.test_captain_actions import Fleet, _row, agents, alpha, fleet_rec, ok, projects, refused

__all__ = ["agents", "alpha", "fleet_rec", "projects"]

LABELS = ("bossman", "manager", "coder", "tester", "reviewer")
THEMED = [theme for theme in THEMES if theme != PLAIN]
MIXED = {
    "captain": "Skip",
    "bossman": "Big Boss",
    "manager": "Boss",
    "coder": "Boss Coder 2",
    "tester": "It",
    "reviewer": "O'Hara",
}
"""Own names that hold one another, and one that is a word people use."""


@pytest.fixture
def team(alpha: ProjectInfo, fleet_rec: Fleet) -> ProjectInfo:
    """alpha with one agent of each role, each called by its role alone."""
    with store_session() as store:
        for number, label in enumerate(LABELS):
            store.upsert_fleet_agent(_row(alpha, label, label, f"%{number}"))
    return alpha


SAID = (
    "Stop the {0}.",
    "please stop {0} now",
    "stop the {0}, leave the {1} running",
    "Restart the {1}",
    "no, leave the {0} alone",
    "please do not stop the {0}",
    "stop the {0}s in alpha",
)


def _verdict(project: ProjectInfo, target: str, utterance: str) -> str:
    """What the check says to these words for stopping ``target``: taken, asked again, or refused
    and for whom."""
    captain_state.clear_pending()
    answer = actions._confirmation(
        utterance, tool="stop", action=f"stop {target}", label=target, role=target, project=project
    )
    if answer is None:
        return "taken"
    kind = "asks" if isinstance(answer, Ask) else "refused"
    return f"{kind}: {str(answer).rpartition(' name ')[2][:40] if kind == 'refused' else ''}"


@pytest.mark.parametrize("theme", [*THEMED, OWN])
def test_under_every_theme_the_same_words_are_taken_and_refused(
    team: ProjectInfo, theme: str
) -> None:
    names = names_of(theme, MIXED)
    pairs = [(one, two) for one in ROLES for two in ("manager", "coder") if one != two]
    asked = [(target, said, pair) for target in LABELS for said in SAID for pair in pairs]
    plain = [_verdict(team, target, said.format(*pair)) for target, said, pair in asked]
    settings_service.set_names(theme, MIXED if theme == OWN else None)
    differ = []
    for (target, said, pair), before in zip(asked, plain, strict=True):
        if "{0}s" in said and any(len(names.called(role)) < 2 for role in pair):
            continue  # nobody says "the Ms" for several of them
        words = said.replace("{0}s", role_plural(names.called(pair[0])))
        words = words.format(*(names.called(role) for role in pair))
        if theme == OWN and "tester" in pair:
            continue  # called It: below
        now = _verdict(team, target, words)
        if now.split(":")[0] != before.split(":")[0]:
            differ.append((target, words, before, now))
    assert not differ
    assert {verdict.split(":")[0] for verdict in plain} == {"taken", "asks", "refused"}


def role_plural(name: str) -> str:
    return {"Baby": "Babies", "Boss": "Bosses", "Final Boss": "Final Bosses"}.get(name, f"{name}s")


@pytest.mark.parametrize(
    ("theme", "target", "said"),
    [
        ("family", "manager", "Stop Big Sis"),
        ("family", "coder", "Stop the Kid"),
        ("corporate", "bossman", "Stop the Senior Manager"),
        ("corporate", "manager", "Stop the Manager"),
        ("corporate", "tester", "stop QA"),
        ("game", "bossman", "stop the Boss"),
        ("game", "manager", "stop the Mini-Boss"),
        ("sizes", "tester", "stop S"),
        ("family", "manager", "stop the manager"),
    ],
)
def test_a_person_can_say_the_name_they_gave(
    team: ProjectInfo, fleet_rec: Fleet, theme: str, target: str, said: str
) -> None:
    settings_service.set_names(theme)
    ok(actions.stop("alpha", target, confirm=True, utterance=said))
    assert fleet_rec.names() == ["stop"]


@pytest.mark.parametrize(
    ("theme", "target", "said", "other"),
    [
        ("corporate", "manager", "Stop the Senior Manager", "bossman"),
        ("corporate", "bossman", "Stop the Manager", "manager"),
        ("family", "coder", "Stop Big Sis", "manager"),
        ("game", "bossman", "stop the Mini-Boss", "manager"),
        ("game", "manager", "stop the Boss", "bossman"),
        ("sizes", "coder", "stop S", "tester"),
    ],
)
def test_a_name_is_never_taken_for_another_agent(
    team: ProjectInfo, fleet_rec: Fleet, theme: str, target: str, said: str, other: str
) -> None:
    settings_service.set_names(theme)
    message = refused(lambda: actions.stop("alpha", target, confirm=True, utterance=said))
    assert f"name {other}, not {target}" in message and repr(said) in message
    assert fleet_rec.calls == []


def test_a_name_that_is_a_label_or_a_project_is_that(
    projects: dict[str, ProjectInfo], team: ProjectInfo, fleet_rec: Fleet
) -> None:
    """The agent labelled *kid-1* is not the coder a person calls Kid, on this board or another;
    nor is the project beta the tester they call Beta."""
    with store_session() as store:
        store.upsert_fleet_agent(_row(team, "kid-1", "reviewer", "%7"))
        store.upsert_fleet_agent(_row(projects["gamma"], "atlas", "coder", "%8"))
    settings_service.set_names(OWN, {"coder": "Kid", "tester": "Beta", "manager": "Atlas"})
    stop = functools.partial(actions.stop, "alpha", confirm=True)
    for target, said in (
        ("coder", "stop kid 1"),
        ("tester", "stop the one in beta"),
        ("manager", "stop atlas"),
    ):
        message = refused(functools.partial(stop, target, utterance=said))
        assert "so confirm=true is not taken" in message or message == f"Stop {target} in alpha?"
    assert fleet_rec.calls == []


NUMBERED = ("coder-1", "coder-2", "coder-cart", "tester-1")


@pytest.fixture
def numbered(alpha: ProjectInfo) -> ProjectInfo:
    """alpha with agents as rlx labels them itself, and one with a label of its own."""
    with store_session() as store:
        for number, label in enumerate(NUMBERED):
            store.upsert_fleet_agent(_row(alpha, label, label.partition("-")[0], f"%{number}"))
    return alpha


@pytest.mark.parametrize("theme", [*THEMED, OWN])
def test_the_name_a_row_says_stops_that_agent_and_no_other(
    numbered: ProjectInfo, theme: str
) -> None:
    """The row of ``coder-1`` says *Kid 1*, and so does its person."""
    names = names_of(theme, MIXED)
    settings_service.set_names(theme, MIXED if theme == OWN else None)
    for target in ("coder-1", "coder-2"):
        said = names.labelled(target, "coder")
        assert said != target
        for spelt in (said, "-".join(said.rsplit(" ", 1))):
            for other in ("coder-1", "coder-2", "coder-cart", "tester-1"):
                verdict = _verdict(numbered, other, f"Stop {spelt}.")
                assert (verdict == "taken") is (other == target), (spelt, other, verdict)
        assert _verdict(numbered, target, f"no, leave {said} alone").startswith("refused")


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("Kid 1", ": that is coder-1"),
        ("kid-2", ": that is coder-2"),
        ("Kid", ": that is coder-1 or coder-2 or coder-cart"),
        ("Baby", ": that is tester-1"),
        ("Kid 3", ""),
        ("Auntie", ""),
        ("coder-9", ""),
    ],
)
def test_a_command_given_the_name_answers_with_the_label(
    numbered: ProjectInfo, monkeypatch: pytest.MonkeyPatch, typed: str, said: str
) -> None:
    """A command takes labels only, and its answer says the label, at a shell and to the captain.
    In the plain names it answers what it always did."""

    def none_is_asked(*_a: object, **_kw: object) -> NoReturn:
        raise AssertionError("no agent is called that, so no tmux is asked")

    monkeypatch.setattr(fleet, "server", none_is_asked)

    def answers() -> list[str]:
        cli = CliRunner().invoke(app, ["fleet", "tell", typed, "hi", "--project", "alpha"])
        assert cli.exit_code != 0
        got = [" ".join(cli.output.split())]
        for act in (
            lambda: fleet.tell(numbered, typed, "hi"),
            lambda: fleet.relabel(numbered, typed, "login fix"),
            lambda: fleet.restart(numbered, typed),
        ):
            with pytest.raises(fleet.NoSuchAgent) as told:
                act()
            got.append(str(told.value))
        with pytest.raises(Refused) as to_the_captain:
            actions._live(numbered, typed)
        got.append(str(to_the_captain.value))
        return got

    plain = answers()
    assert not [one for one in plain if "that is" in one]
    settings_service.set_names("family")
    for before, after in zip(plain, answers(), strict=True):
        assert after.replace(said, "", 1) == before
        assert f"{typed!r} in " in after or f"agent {typed} in " in after
        assert (" that is " in after) is bool(said)


def test_a_role_with_many_agents_is_answered_with_three_and_those_that_run_come_first(
    numbered: ProjectInfo,
) -> None:
    settings_service.set_names("family")
    ended = datetime.now(tz=UTC)
    with store_session() as store:
        for number in range(3, 7):
            store.upsert_fleet_agent(_row(numbered, f"coder-{number}", "coder", f"%2{number}"))
        gone = _row(numbered, "reviewer-1", "reviewer", "%40")
        store.upsert_fleet_agent(gone.model_copy(update={"ended_at": ended}))
        many = fleet.called_that(store, numbered, "Kid")
        assert many.count(" or ") == 2 and many.endswith(", …")
        assert fleet.called_that(store, numbered, "Auntie 1") == ": that is reviewer-1"


def test_names_that_cannot_be_read_leave_the_answer_as_it_was(
    numbered: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: object, **_kw: object) -> None:
        raise OSError("unreadable")

    settings_service.set_names("family")
    with store_session() as store:
        monkeypatch.setattr(fleet, "load_config", broken)
        assert fleet.called_that(store, numbered, "Kid 1") == ""


def test_a_name_that_is_a_word_of_the_gates_own_names_nobody(
    team: ProjectInfo, fleet_rec: Fleet
) -> None:
    """ "Stop it" names nothing though a person calls the tester It; and a no stays a no where the
    word right after it is a name."""
    settings_service.set_names(OWN, {"tester": "It"})
    message = refused(lambda: actions.stop("alpha", "tester", confirm=True, utterance="Stop it."))
    assert message == "Stop tester in alpha?", "it asks, as in the plain names"
    said = "I would say please don't stop now"
    for name in ("Stop", "Stop Now"):
        settings_service.set_names(OWN, {"coder": name})
        message = refused(lambda: actions.stop("alpha", "coder", confirm=True, utterance=said))
        assert "the owner said no" in message, name
    assert fleet_rec.calls == []


def test_a_config_that_cannot_be_read_leaves_the_plain_words(
    team: ProjectInfo, fleet_rec: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(**_: object) -> object:
        raise OSError("unreadable")

    monkeypatch.setattr(actions, "load_config", broken)
    ok(actions.stop("alpha", "coder", confirm=True, utterance="stop the coder"))
    assert fleet_rec.names() == ["stop"]


def test_a_spawn_and_a_restart_hear_the_name_too(
    alpha: ProjectInfo, agents: dict[str, FleetAgent], fleet_rec: Fleet
) -> None:
    settings_service.set_names("family")
    ok(actions.spawn("alpha", "tester", confirm=True, utterance="start another Baby"))
    ok(actions.restart("alpha", "manager", confirm=True, utterance="restart Big Sis"))
    refused(lambda: actions.restart("alpha", "coder-1", confirm=True, utterance="restart Big Sis"))
    assert fleet_rec.names() == ["spawn", "restart"]
