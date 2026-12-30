"""``services.share`` (SHR1): what a week came to, its words, its card, when rlx points it out, and
where the card can go. Its agent is ``tests/test_share_maker.py``'s.

The figures are read from made-up turns in the test's own store. No test opens a browser, writes a
clipboard, starts an agent or asks GitHub: each way out is a stand-in here, and the package's one
rule, that nothing of the work is named unless the person turned it on, is checked on every text.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from aisquare.core import clipboard, drawing, folders, paths
from aisquare.core.ids import new_task_id
from aisquare.core.store import store_session
from aisquare.models import FleetAgent, TeamSession, TeamTask
from aisquare.services import star
from aisquare.services.share import card, highlight, maker, places, state, words
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import Before, Highlight, Hour, Worked
from tests.share_weeks import MONDAY, week
from tests.test_drawing import read_png
from tests.test_outcomes import _at, _event, _turn, _user_text
from tests.test_ui_shell import seed
from tests.usage_stats_support import IST, write

NOW = datetime(2026, 10, 29, 15, 0, tzinfo=IST)
"""Thursday of 2026-W44."""

APPROVED: dict[card.Shape, str] = {
    "wide": "0bfc7413838534ca",
    "square": "2d92acbf5780a28a",
    "portrait": "5a77d9ffddd3cf2f",
    "story": "82c55d0d24df5b73",
}
"""The card's pixels at each shape, as commit c8701d0d6 drew the tests' week: the look that was
approved, taken from that commit's own code."""


# --- the figures ------------------------------------------------------------------------------


def test_a_week_is_measured_from_the_turns_and_the_tasks() -> None:
    """Two prompts of yours, an agent's own turn after the first, one overnight: the hours, the
    prompts, the lights, the night and the longest stretch without a prompt."""
    _turn("s1", "prj_a", _at(26, 10), _at(26, 11), origin="human:typed")
    _turn("s2", "prj_a", _at(26, 10, 30), _at(26, 12), origin="agent:tell")
    _turn("s2", "prj_a", _at(26, 12, 5), _at(26, 14), origin="agent:wake")
    _turn("s1", "prj_a", _at(27, 23), _at(28, 1), origin="human:typed")
    _turn("s3", "prj_a", _at(22, 9), _at(22, 10), origin="human:typed")  # the week before
    _event("prj_a", "task_done", "tsk_1", _at(26, 13))
    found = highlight.measure("week", now=NOW, tz=IST)

    assert (found.label, found.key, found.this) == ("week 44", "2026-W44", "this week")
    assert found.agent_hours == pytest.approx(1 + 1.5 + 115 / 60 + 2, abs=0.01)
    assert (found.prompts, found.tasks_done, found.side_by_side) == (2, 1, 2)
    assert found.prs_merged is None, "not asked of GitHub: not measured, never 0"
    assert found.night_hours == pytest.approx(2)
    assert found.hands_off == timedelta(hours=4), "from 10:00 to 14:00: the 5 minutes are no gap"
    monday, tuesday, wednesday = found.hours[:3]
    assert monday[10] == Hour(1.5, True), "one for the hour, another for half of it"
    assert monday[11] == Hour(1.0, False)
    assert monday[12].agents == pytest.approx(55 / 60)
    assert tuesday[23] == Hour(1.0, True)
    assert wednesday[0] == Hour(1.0, False), "past midnight is the next day's"
    assert found.hours[4] == (Hour(),) * 24


def test_the_agent_that_makes_the_card_is_not_in_its_figures(tmp_path: Path) -> None:
    """*Make it your own* works, and is typed to, in a week it then writes about."""
    _turn("s1", "prj_a", _at(26, 10), _at(26, 11), origin="human:typed")
    alone = highlight.measure("week", now=NOW, tz=IST)
    own = maker.project()
    with store_session() as store:
        store.ensure_project(own)
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_yourweek", project_id=own.id, label=maker.LABEL, role="agent",
                pane_id="%9", session_id="s9", cwd=own.root, created_at=_at(27, 9),
            )
        )  # fmt: skip
    _turn("s9", own.id, _at(27, 9), _at(27, 13), origin="human:typed")
    assert highlight.measure("week", now=NOW, tz=IST) == alone
    with store_session() as store:
        assert highlight.OnRecord(store, NOW, IST).least_before(NOW) == 1.0


def test_the_hours_they_worked_while_you_typed_nothing() -> None:
    """Agent time in the clock hours with no prompt of yours: not 10:00's, which has one."""
    _turn("s1", "prj_a", _at(26, 10, 30), _at(26, 13), origin="human:typed")
    _turn("s2", "prj_a", _at(26, 11), _at(26, 12), origin="agent:wake")
    found = highlight.measure("week", now=NOW, tz=IST)
    assert found.agent_hours == pytest.approx(3.5)
    assert found.unattended_hours == pytest.approx(3.0), "11:00 twice over, and 12:00"


def test_a_week_still_running_is_held_to_the_same_point_of_the_one_before() -> None:
    """Thursday 15:00: the week before counts to its own Thursday 15:00, and no further."""
    _turn("s1", "prj_a", _at(27, 9), _at(27, 14), origin="human:typed")
    _turn("s1", "prj_a", _at(20, 9), _at(20, 11), origin="human:typed")
    _turn("s1", "prj_a", _at(23, 9), _at(23, 19), origin="agent:wake")  # its Friday
    _event("prj_a", "task_done", "tsk_old", _at(20, 13))
    running = highlight.measure("week", now=NOW, tz=IST)
    assert running.before == highlight.Before(2.0, 1, None)
    over = highlight.measure("week", back=1, now=NOW, tz=IST)
    assert (over.agent_hours, over.before) == (12.0, None), "nothing on record before it"


def test_what_got_done_is_listed_by_project_and_by_name(tmp_path: Path) -> None:
    projects = seed(tmp_path, ("prj_a", "atlas-api", "able-ant"), ("prj_b", "harbor", "brisk-bee"))
    with store_session() as store:
        titles = [
            store.upsert_task(
                TeamTask(
                    id=new_task_id(),
                    project_id=project.id,
                    key=key,
                    title=title,
                    created_at=_at(26, 8),
                    updated_at=_at(26, 8),
                )
            )[0]
            for project, key, title in (
                (projects[0], "one", "Rate-limit  the public API"),
                (projects[0], "two", "Sign in with a passkey"),
                (projects[1], "three", "Undo for a deleted filter"),
            )
        ]
    for hour, task in enumerate(titles, start=9):
        _event(task.project_id, "task_done", task.id, _at(26, hour))
    _event(titles[0].project_id, "task_done", titles[0].id, _at(27, 9))  # reopened, done again
    found = highlight.measure("week", now=NOW, tz=IST)
    assert {project.name: project.tasks for project in found.done} == {
        "atlas-api": ("Rate-limit the public API", "Sign in with a passkey"),
        "harbor": ("Undo for a deleted filter",),
    }


def test_records_and_firsts_are_said_only_when_they_are_so() -> None:
    _weeks_of(12)
    first = highlight.measure("week", now=NOW, tz=IST)
    assert first.notes == ("Your agents' first full week on record.",)
    _weeks_of(5, 6, 8, 0)
    record = highlight.measure("week", now=NOW, tz=IST)
    assert "Your agents' biggest week on record." in record.notes
    earlier = highlight.measure("week", back=1, now=NOW, tz=IST)
    assert earlier.notes == (), "8 hours, above two weeks of 5 and 6: not three to beat, nor 10 h"


def test_a_record_is_held_against_what_each_weeks_own_page_says() -> None:
    """Five weeks alike, each with a turn the person interrupted (no Stop: it ran until their next
    one). The earlier weeks were once timed by their ended turns alone, and every week was the
    biggest on record."""
    for back in range(5):
        monday = _at(26, 9) - timedelta(days=7 * back)
        for at in range(3):
            _turn(f"w{back}s{at}", "prj_a", monday, None, origin="human:typed")
            later = monday + timedelta(hours=1)
            _turn(f"w{back}s{at}", "prj_a", later, later + timedelta(hours=4), origin="human:typed")
    for back in range(5):
        found = highlight.measure("week", back=back, now=NOW, tz=IST)
        assert found.agent_hours == 15.0
        assert not any("biggest" in note for note in found.notes), back
        assert not any(one.key == "record" for one in words.suggestions(found))
    assert state.milestone(now=NOW, tz=IST) is None


def test_a_smaller_week_is_never_the_biggest_yet() -> None:
    """Three weeks of 20 hours on their own pages, 16 of them in turns with no Stop; this one 12."""
    for back in (1, 2, 3):
        tuesday = _at(27, 1) - timedelta(days=7 * back)
        _turn(f"s{back}", "prj_a", tuesday, None, origin="agent:wake")
        ended = tuesday + timedelta(hours=16)
        _turn(f"s{back}", "prj_a", ended, ended + timedelta(hours=4), origin="agent:wake")
    _weeks_of(12)
    assert highlight.measure("week", back=1, now=NOW, tz=IST).agent_hours == 20.0
    assert highlight.measure("week", now=NOW, tz=IST).notes == ()
    assert state.milestone(now=NOW, tz=IST) is None


def test_an_interrupt_a_transcript_shows_ends_its_turn_in_a_past_week_too(tmp_path: Path) -> None:
    """The hours a week is remembered by are the page's, whatever they were read from."""
    log = tmp_path / "s9.jsonl"
    tuesday = _at(27, 1) - timedelta(days=7)
    stopped = tuesday + timedelta(hours=2)
    write(log, _user_text(stopped, cwd=tmp_path, text="[Request interrupted by user]"))
    with store_session() as store:
        store.upsert_session(
            TeamSession(
                id="s9", agent="claude-code", project_id="prj_a", started_at=tuesday,
                last_seen_at=tuesday, transcript_path=str(log),
            )
        )  # fmt: skip
    _turn("s9", "prj_a", tuesday, None, origin="human:typed")
    _turn("s9", "prj_a", _at(23, 1), _at(23, 2), origin="human:typed")  # its Friday
    page = highlight.measure("week", back=1, now=NOW, tz=IST)
    assert page.agent_hours == 3.0, "to the interrupt, not to Friday"
    with store_session() as store:
        record = highlight.OnRecord(store, NOW, IST)
        since, until = highlight.window("week", now=NOW, tz=IST, back=1)
        assert (record.least(since, until), record.hours(since, until)) == (1.0, 3.0)


def test_a_round_number_is_noted_in_the_period_that_passed_it() -> None:
    _weeks_of(60, 41)
    assert (
        "Your agents have now worked 100 hours in all."
        in highlight.measure("week", now=NOW, tz=IST).notes
    )
    assert not any(
        "in all" in note for note in highlight.measure("week", back=1, now=NOW, tz=IST).notes
    )


def test_the_busiest_day_needs_a_day_to_beat() -> None:
    _turn("s1", "prj_a", _at(26, 9), _at(26, 10), origin="human:typed")
    assert highlight.measure("week", now=NOW, tz=IST).busiest_day is None
    _turn("s1", "prj_a", _at(27, 9), _at(27, 12), origin="human:typed")
    assert highlight.measure("week", now=NOW, tz=IST).busiest_day == ("Tuesday", 3.0)


def test_the_week_before_and_a_month_are_their_own_windows() -> None:
    _turn("s1", "prj_a", _at(22, 9), _at(22, 10), origin="human:typed")
    _turn("s1", "prj_a", _at(26, 9), _at(26, 12), origin="human:typed")
    last = highlight.measure("week", back=1, now=NOW, tz=IST)
    assert (last.agent_hours, last.this, last.in_progress) == (1.0, "last week", False)
    month = highlight.measure("month", now=NOW, tz=IST)
    assert (month.agent_hours, month.label, month.key) == (4.0, "October", "2026-10")
    september = highlight.measure("month", back=1, now=NOW, tz=IST)
    assert september.empty
    assert september.since == datetime(2026, 9, 1, tzinfo=IST)


def test_the_lights_add_up_to_the_hours() -> None:
    turns = [_worked(1.25, 3.5), _worked(2, 1.1, session="t"), _worked(23.5, 2)]
    grid = highlight.hours_of(turns)
    assert sum(one.agents for day in grid for one in day) == pytest.approx(3.5 + 1.1 + 2)


def _worked(start: float, hours: float, *, yours: bool = False, session: str = "s") -> Worked:
    return Worked(session, MONDAY + timedelta(hours=start), hours * 3600, yours)


@pytest.mark.parametrize(
    ("turns", "hours"),
    [
        ([], 0.0),
        ([_worked(1, 2)], 2.0),
        ([_worked(1, 2), _worked(3.2, 1)], 2.2 + 1),  # a 12-minute pause is the same stretch
        ([_worked(1, 2), _worked(3.5, 1)], 2.0),  # half an hour is not
        ([_worked(1, 4), _worked(2, 1, yours=True, session="t")], 3.0),  # your prompt splits it
        ([_worked(1, 1, yours=True), _worked(1.5, 5, session="t")], 5.5),
    ],
)
def test_the_longest_stretch_without_a_prompt(turns: list[Worked], hours: float) -> None:
    assert highlight.hands_off(turns).total_seconds() / 3600 == pytest.approx(hours, abs=0.01)


def test_a_month_lights_an_hour_by_its_mean_week() -> None:
    once = [_worked(24 * 7 * at + 10, 1, yours=at == 0) for at in range(2)]
    grid = highlight.hours_of(once, weeks=4.0)
    assert grid[0][10] == Hour(0.5, False), "worked 2 Mondays of 4, typed on 1"
    assert highlight.hours_of(once[:1], weeks=1.0)[0][10] == Hour(1.0, True)


# --- the words --------------------------------------------------------------------------------


def test_the_headline_offers_only_what_the_figures_bear_out() -> None:
    assert [a.key for a in words.angles(week())] == [
        "hours",
        "hands-off",
        "night",
        "prompt",
        "tasks",
        "merged",
    ]
    quiet = week(
        agent_hours=3.2,
        hands_off=timedelta(0),
        night_hours=0,
        minutes_per_prompt=None,
        tasks_done=1,
        prs_merged=None,
    )
    assert [a.said for a in words.angles(quiet)] == ["My agents worked 3 hours."]


def test_pull_requests_are_never_said_to_be_the_agents() -> None:
    """GitHub counts every one you authored, hand-made ones too."""
    merged = next(a for a in words.angles(week()) if a.key == "merged")
    assert merged.said == "14 pull requests merged."


NUMBER = re.compile(r"\d[\d,]*")


def _figures(found: Highlight) -> set[str]:
    """Every whole number the period's figures hold, rounded down as the page rounds them."""
    values = [
        found.agent_hours,
        found.unattended_hours,
        found.night_hours,
        found.hands_off.total_seconds() / 3600,
        found.prompts,
        found.tasks_done,
        found.prs_merged or 0,
        found.busiest_day[1] if found.busiest_day else 0,
    ]
    return {str(int(value)) for value in values}


@pytest.mark.parametrize("angle", ["hours", "hands-off", "night", "prompt", "tasks", "merged"])
def test_every_suggestion_is_the_persons_own_figure(angle: str) -> None:
    """Up to five, each a figure of this period and no number that is not one; none of them what
    the first line says already."""
    found = words.suggestions(week(), angle)
    assert 1 <= len(found) <= words.SUGGESTIONS
    assert len({one.line for one in found}) == len(found)
    first = next(a.said for a in words.angles(week()) if a.key == angle)
    for one in found:
        assert len(one.line) <= words.LINE_LIMIT, one.line
        numbers = {number.replace(",", "") for number in NUMBER.findall(one.line)}
        assert numbers <= _figures(week()), one.line
        assert "!" not in one.line
        if angle not in ("hours", "prompt"):
            assert not numbers & set(NUMBER.findall(first)), one.line


def test_the_suggestions_are_made_of_the_week_and_not_of_slogans() -> None:
    assert [one.line for one in words.suggestions(week())] == [
        "71 of them while I typed nothing.",
        "7 hours straight without a prompt from me.",
        "Their biggest week yet.",
        "Thursday alone was 20 hours.",
        "14 pull requests merged.",
    ]
    other = week(
        unattended_hours=0.0, hands_off=timedelta(0), notes=(), busiest_day=None, prs_merged=None
    )
    assert [one.line for one in words.suggestions(other)] == [
        "22 of them overnight.",
        "23 tasks done.",
        "I typed 123 prompts.",
    ]


def test_after_another_first_line_a_figure_stands_on_its_own() -> None:
    """*of them* is of the hours: after *14 pull requests merged.* it would be of those."""
    assert words.suggestions(week(), "merged")[0].line == "71 hours while I typed nothing."


@pytest.mark.parametrize(
    ("typed", "line"),
    [
        ("made ramen", "made ramen."),
        ("  I   made ramen ", "I made ramen."),
        ("Was it worth it?", "Was it worth it?"),
        ("", ""),
        ("   ", ""),
    ],
)
def test_a_line_of_theirs_is_kept_as_they_typed_it(typed: str, line: str) -> None:
    assert words.second_line(typed) == line


# --- the outcomes in words --------------------------------------------------------------------


def test_the_outcomes_say_what_got_done_first_and_how_it_stands() -> None:
    assert [(o.figure, o.what, o.change) for o in words.outcomes_of(week())] == [
        ("14", "pull requests merged", "3 more than the week before"),
        ("23", "tasks done", "5 more than the week before"),
        ("96", "hours of agent work", "18 more than the week before"),
        ("71", "of those while you typed nothing", ""),
        ("7", "hours straight with no prompt from you", ""),
    ]


def test_a_quieter_week_is_said_plainly_and_what_was_not_measured_is_not() -> None:
    quiet = week(
        tasks_done=1, prs_merged=None, agent_hours=0.6, unattended_hours=0.2,
        hands_off=timedelta(minutes=20), in_progress=True, before=Before(3.0, 4, None),
    )  # fmt: skip
    assert [(o.figure, o.what, o.change) for o in words.outcomes_of(quiet)] == [
        ("1", "task done", "3 fewer than the week before by now"),
        ("36", "minutes of agent work", ""),
    ]
    assert [o.change for o in words.outcomes_of(week(before=None))] == [""] * 5


def test_the_summary_is_the_whole_week_as_text() -> None:
    said = words.summary(week())
    assert said.startswith("Week 50\n\n- 14 pull requests merged (3 more than the week before)\n")
    assert "atlas-api: 9 pull requests merged\n- Rate-limit the public API\n" in said
    assert "harbor-web: 5 pull requests merged\n- Undo for a deleted filter\n" in said


EVERY_POST = [
    (network, voice) for network in places.NETWORKS for voice in words.voices_for(network)
]


@pytest.mark.parametrize(("network", "voice"), EVERY_POST)
@pytest.mark.parametrize("line", ["I made ramen.", "", "x" * words.LINE_LIMIT])
@pytest.mark.parametrize("period", ["week", "month"])
def test_every_post_fits_its_network_and_names_and_sells_nothing(
    network: words.Network, voice: words.Voice, line: str, period: highlight.Period
) -> None:
    for changed in ({}, {"minutes_per_prompt": None, "prompts": 0}, {"hands_off": timedelta(0)}):
        found = week(period=period, **changed)
        text = words.post(found, network, voice, line=line, helped="smaller tasks")
        assert places.left(network, text) >= 0, text
        tagged = network in words.TAGGED
        assert text.endswith(f"\n\n{words.TAG}") is tagged and text.count("#") == int(tagged)
        unmarked = words.post(found, network, voice, line=line, helped="smaller tasks", mark=False)
        assert unmarked == text.removesuffix(f"\n\n{words.TAG}"), "the tag goes with the mark"
        assert "atlas-api" not in text and words.LINK not in text
        assert (
            "None" not in text and "  " not in text and ". ." not in text and "0 prompt" not in text
        )


def test_no_post_opens_on_what_the_picture_already_says() -> None:
    """Ten people's posts, the same headline on each picture, must not read as one campaign."""
    found = week()
    texts = [words.post(found, n, v, line="I made ramen.") for n, v in EVERY_POST]
    picture = {angle.said for angle in words.angles(found)}
    assert not any(text.startswith(said) for text in texts for said in picture)
    assert not any(words.QUESTION in text for text in texts), "the picture asks it"
    assert not any("!" in text for text in texts)
    assert len({text.split("\n")[0] for text in texts}) == len(
        {(n, v) for n, v in EVERY_POST if n != "tiktok"}
    ), "each voice opens in its own way (a caption is the same on both its networks)"


def test_the_playful_line_changes_from_week_to_week_and_is_always_their_figures() -> None:
    """No slogan anyone could post: each opening holds a figure of the week's."""
    weeks = [week(since=MONDAY + timedelta(days=7 * at)) for at in range(3)]
    openings = [words.post(one, "linkedin", "playful").split("\n")[0] for one in weeks]
    assert len(set(openings)) == 3
    for said in openings:
        assert re.search(r"\b(96|7|22) hours\b", said), said
    short = week(hands_off=timedelta(minutes=5), night_hours=0.0)
    assert words.post(short, "linkedin", "playful").startswith("My agents put in 96 hours")
    assert "96 hours" in words.post(week(), "instagram", "playful")


def test_a_line_that_is_part_of_the_hours_follows_the_hours() -> None:
    """``71 of them while I typed nothing.`` after a sentence on the night is 71 of nothing."""
    line = words.suggestions(week())[0].line
    assert line.startswith("71 of them")
    for at in range(3):
        found = week(since=MONDAY + timedelta(days=7 * at))
        for network, voice in EVERY_POST:
            before, there, _ = words.post(found, network, voice, line=line).partition(line)
            if there:
                assert "96 hours" in before.replace("\n\n", " ")[-90:], (network, voice, before)


def test_no_post_asks_for_an_answer_or_says_who_was_replaced() -> None:
    for at in range(3):
        found = week(since=MONDAY + timedelta(days=7 * at))
        for network, voice in EVERY_POST:
            text = words.post(found, network, voice, line="I made ramen.").lower()
            assert "?" not in text
            assert not any(word in text for word in ("junior", "promoted", "replace", "team"))


@pytest.mark.parametrize(("network", "voice"), EVERY_POST)
@pytest.mark.parametrize("helped", ["", "smaller tasks"])
def test_every_number_in_a_post_is_the_figure_it_is_said_to_be(
    network: words.Network, voice: words.Voice, helped: str
) -> None:
    """By hand from the week's own fields: 96.4 hours, 123 prompts, 47 minutes each, and so on."""
    measured = {
        ("96", "hours"), ("71", "hours"), ("7", "hours"), ("22", "hours"), ("20", "hours"),
        ("123", "prompts"), ("47", "minutes"), ("14", "pull requests"), ("23", "tasks"),
        ("1", "prompts"),  # what each prompt bought
    }  # fmt: skip
    claims = 0
    for at in range(3):
        found = week(since=MONDAY + timedelta(days=7 * at))
        for one in ("", *(suggested.line for suggested in words.suggestions(found))):
            text = words.post(found, network, voice, line=one, helped=helped)
            for counted in maker.counted_in(text):
                value, unit = counted.value, counted.unit
                assert (value, unit or "hours") in measured, (counted.said, text)
                claims += 1
    assert claims >= 3


def test_a_week_of_tasks_and_no_agent_time_claims_no_time() -> None:
    """Three tasks closed by hand. It read "My agents worked 1 minute." on the card and in the
    post: zero was measured, so nothing of hours is said anywhere."""
    for at, task in enumerate(("tsk_1", "tsk_2", "tsk_3"), start=9):
        _event("prj_a", "task_done", task, _at(26, at))
        _event("prj_a", "task_done", f"{task}_before", _at(20, at))
    found = highlight.measure("week", now=NOW, tz=IST)
    assert (found.agent_hours, found.tasks_done, found.empty) == (0.0, 3, False)
    (angle,) = words.angles(found)
    assert (angle.key, angle.said) == ("tasks", "My agents finished 3 tasks.")
    said = [angle.said, words.small_line(found), words.small_line(found, "tasks")]
    said += [words.alt_text(found), words.summary(found)]
    said += [one.line for one in words.suggestions(found, angle.key)]
    for network, voice in EVERY_POST:
        text = words.post(found, network, voice)
        assert text.startswith("3 tasks done this week."), text
        said.append(text)
    said += [f"{label}: {value}" for label, value in maker.given(found)]
    assert "The week before: 3 tasks done" in said
    brief = maker.first_message(found)
    assert '"first_line": "tasks"' in brief
    for text in said:
        assert not re.search(r"hour|minute|worked|typed|prompt", text), text
    assert "minute" not in brief.partition("THE CARD")[0]
    done_alone = replace(found, tasks_done=1)
    assert words.angles(done_alone)[0].said == "My agents finished 1 task."


def test_the_calm_post_says_what_got_done_and_never_twice() -> None:
    assert "Also last week: 14 pull requests merged, 23 tasks done." in words.post(
        week(), "linkedin", "calm", line="I made ramen."
    )
    said = words.post(week(), "linkedin", "calm", line="14 pull requests merged.")
    assert said.count("14 pull requests merged") == 1 and "Also last week: 23 tasks done." in said
    nothing = words.post(week(tasks_done=0, prs_merged=None), "linkedin", "calm")
    assert "Also" not in nothing


def test_less_than_a_minute_is_never_said_to_be_one() -> None:
    assert words.hours_said(0.01) == words.minutes_long(0.4) == "under a minute"
    assert words.minutes_said(0.4) == "under 1 min"
    assert (words.hours_said(1 / 60), words.minutes_said(1), words.minutes_long(1.9)) == (
        "1 minute", "1 min", "1 minute",
    )  # fmt: skip


def test_what_helped_is_said_only_when_there_is_something() -> None:
    said = words.post(week(), "linkedin", "numbers", helped=" a reviewer agent ")
    assert "What helped most: a reviewer agent." in said
    assert "What helped" not in words.post(week(), "linkedin", "numbers")
    assert "What helped" not in words.post(week(), "linkedin", "calm", helped="x")


def test_projects_are_named_only_when_asked() -> None:
    assert "On atlas-api, harbor-web." in words.post(week(), names=True)
    assert "atlas-api" not in words.post(week(), "x", names=True), "no room for them there"


def test_the_words_say_nothing_of_the_lights_when_the_hours_are_off() -> None:
    for network, voice in EVERY_POST:
        assert "light" not in words.post(week(), network, voice, hours=False)
    assert "light" not in words.alt_text(week(), hours=False)


def test_the_alt_text_says_the_card_in_words() -> None:
    said = words.alt_text(week(), line="I made ramen.")
    assert "My agents worked 96 hours. I made ramen." in said
    assert "agents were at work in 91 of its 168 hours, and I typed in 10" in said
    assert "The lights on the water are the week, hour by hour" in said
    month = words.alt_text(week(period="month"))
    assert "The lights on the water are an average week of the month, hour by hour" in month


@pytest.mark.parametrize(
    ("changed", "style"),
    [
        ({}, "Steady hand"),
        ({"night_hours": 60.0}, "Night shift"),
        ({"side_by_side": 9}, "Conductor"),
        ({"minutes_per_prompt": 75.0}, "Long leash"),
        ({"minutes_per_prompt": 6.0}, "Close collaborator"),
        ({"hours": tuple((Hour(1.0 if day > 4 else 0.1),) * 24 for day in range(7))}, "Weekender"),
    ],
)
def test_a_style_is_a_rule_anyone_can_check(changed: dict[str, object], style: str) -> None:
    assert words.style_of(week(**changed)) == style


# --- the card ---------------------------------------------------------------------------------


@pytest.mark.parametrize("shape", list(card.SIZES))
def test_the_card_is_drawn_at_its_networks_size(shape: card.Shape) -> None:
    width, height, rows = read_png(card.draw_card(week(), shape, CardChoices(line="I made ramen.")))
    assert (width, height) == card.SIZES[shape]
    place = card.place_of(shape)
    sun = round(place.sun[0]) * 3
    body = rows[place.horizon - 6][sun : sun + 3]
    assert body[0] > 230 and body[0] > body[2] + 60, "a warm sun on the horizon"


@pytest.mark.parametrize("shape", list(card.SIZES))
@pytest.mark.parametrize("sky", list(card.SKIES))
def test_no_word_is_ever_set_on_the_sun(shape: card.Shape, sky: card.Sky) -> None:
    """Whatever the line, the sun (the moon, at night) is drawn as it is with no line at all: an
    orange word across an orange sun cannot be read."""
    place = card.place_of(shape)
    across, radius = card._sun_at(place.width, place.sun, card.SKIES[sky])
    left, right = round(across - radius) * 3, round(across + radius) * 3
    top = round(place.horizon - radius * (card.SKIES[sky].up + 1))

    def sun(line: str) -> list[bytes]:
        rows = read_png(card.draw_card(week(), shape, CardChoices(line=line, sky=sky)))[2]
        return [row[left:right] for row in rows[top : place.horizon]]

    bare = sun("")
    for line in ("80 of them while I typed nothing.", "Wgjpqy " * 12):
        assert sun(line) == bare, line


@pytest.mark.parametrize("shape", list(card.SIZES))
@pytest.mark.parametrize("period", ["week", "month"])
def test_every_word_on_the_card_is_one_of_these(
    monkeypatch: pytest.MonkeyPatch, shape: card.Shape, period: highlight.Period
) -> None:
    """What the lights are in full is the page's to say (``views.your_week.KEY``): the card keeps
    its own few words, and no axis or label is drawn beside the lights."""
    drawn: list[str] = []
    text = drawing.Canvas.text

    def note(self: drawing.Canvas, x: float, y: float, words: str, *args: Any, **kw: Any) -> None:
        drawn.append(words)
        text(self, x, y, words, *args, **kw)

    monkeypatch.setattr(drawing.Canvas, "text", note)
    found = week(period=period)
    card.draw_card(found, shape, CardChoices(line="I made ramen."))
    days = "Mon to Sun" if period == "week" else "a typical week"
    assert drawn == [
        "aisquare.studio/rlx",
        card.period_line(found),
        "1 prompt = 47 min of work",
        "My agents",
        "worked 96 hours.",
        "I made ramen.",
        f"{days}, hour by hour. lit: agents, white: me",
        "Relax",
        "How do you relax at work?",
    ]


@pytest.mark.parametrize(("shape", "pixels"), APPROVED.items())
def test_the_card_is_the_picture_that_was_approved(shape: card.Shape, pixels: str) -> None:
    """Pixel for pixel (its file may be packed otherwise): a change to the page, or to how a longer
    line is set, leaves it as it was. Redraw these only for a change of the card that is meant."""
    rows = read_png(card.draw_card(week(), shape, CardChoices(line="I made ramen.")))[2]
    assert hashlib.sha256(b"".join(rows)).hexdigest()[:16] == pixels


def test_the_same_week_is_the_same_picture_and_another_is_not() -> None:
    first = card.draw_card(week(), "wide")
    assert card.draw_card(week(), "wide") == first
    assert card.draw_card(week(hours=highlight.NO_HOURS), "wide") != first


def _lights(shape: card.Shape, day: int) -> tuple[list[int], list[bytes], int]:
    """The middle column of each hour, the picture's rows, and the middle row of ``day``."""
    place = card.place_of(shape)
    rows = read_png(card.draw_card(week(), shape))[2]
    depths = [card.ROW_GROWTH**at for at in range(7)]
    unit = (place.water_end - place.horizon) / sum(depths)
    middle = round(place.horizon + unit * (sum(depths[:day]) + depths[day] * 0.6))
    cell = (place.width - 2 * place.margin) / 24
    return [round(place.margin + cell * (hour + 0.5)) for hour in range(24)], rows, middle


def _bright(rows: list[bytes], x: int, y: int) -> int:
    return sum(rows[y][x * 3 : x * 3 + 3])


def test_the_lights_are_the_hours_and_off_they_are_nobodys() -> None:
    """Friday: white at 09:00, lit at 10:00, dark at 06:00; with the hours off, two people's
    water is the same."""
    hours, rows, middle = _lights("portrait", 4)
    assert _bright(rows, hours[9], middle) > 720
    assert 250 < _bright(rows, hours[10], middle) < 660
    assert _bright(rows, hours[6], middle) < 200
    off = CardChoices(hours=False)
    ours = card.draw_card(week(), "wide", off)
    assert ours == card.draw_card(week(hours=highlight.NO_HOURS), "wide", off)


def test_with_the_hours_off_there_is_nothing_to_count() -> None:
    """Seven rows of 24 lights, whoever's they were, read as someone's working day: each line of
    light is one unbroken run instead."""
    place = card.place_of("portrait")
    off = CardChoices(hours=False)
    rows = read_png(card.draw_card(week(), "portrait", off))[2]
    for row in rows[place.horizon + 4 : place.water_end]:
        blocks = [  # 10 pixels each, so the grain is no light
            sum(row[x * 3] for x in range(at, at + 10)) / 10
            for at in range(place.margin, place.width - place.margin, 10)
        ]
        middle = (max(blocks) + min(blocks)) / 2
        lit = [block > middle for block in blocks]
        runs = sum(now and not before for before, now in zip([False, *lit], lit, strict=False))
        assert runs == 1, "one unbroken light, or the sea's own shine"


@pytest.mark.parametrize("shape", list(card.SIZES))
def test_the_farthest_row_is_thick_enough_for_a_phone(shape: card.Shape) -> None:
    """Monday's light, the one nearest the horizon, measured down its middle: 3 px on a card 1200
    wide was nothing on a phone."""
    hours, rows, middle = _lights(shape, 0)
    tall = sum(
        _bright(rows, hours[9], y) > 600 for y in range(middle - 20, middle + 20)
    )  # 09:00 is white, under any sky
    assert tall >= card.THINNEST[shape] - 1


@pytest.mark.parametrize("sky", list(card.SKIES))
def test_no_agents_light_comes_near_yours(sky: card.Sky) -> None:
    """The brightest an agent's light can be, right by the sun, is well under white."""
    inks = card.SKIES[sky]
    ours = sum(drawing.mix(inks.water[0][1], inks.light, card.BRIGHTEST))
    assert sum(card.WHITE) * 0.97 - ours > 150, inks.name


def test_the_card_says_what_its_lights_are() -> None:
    assert card.lights_key(week()) == "Mon to Sun, hour by hour. lit: agents, white: me"
    assert card.lights_key(week(period="month")).startswith("a typical week, hour by hour.")


def test_names_are_on_the_card_only_when_asked() -> None:
    plain = card.draw_card(week(), "wide")
    assert plain == card.draw_card(week(projects=("another", "one")), "wide")
    named = card.draw_card(week(), "wide", CardChoices(names=True))
    assert named != plain


def test_much_work_overnight_is_the_night_shifts_sky() -> None:
    assert card.sky_of(week()) == "dusk"
    assert card.sky_of(week(night_hours=60.0)) == "night"


@pytest.mark.parametrize("shape", list(card.SIZES))
@pytest.mark.parametrize("line", ["I ran.", "I slept through it.", "w" * 44, ""])
def test_the_headline_fits_and_leaves_no_word_alone(shape: card.Shape, line: str) -> None:
    place = card.place_of(shape)
    lines = [line, *(one.line for one in words.suggestions(week()))]
    tall = min(card._room(place, inks) for inks in card.SKIES.values())
    for angle in words.angles(week()):
        for yours in lines:
            size, first, mine = card._headline(
                angle.lines, yours, most=place.headline[1], wide=place.headline[2], tall=tall
            )
            deep = (len(first) + len(mine) - 1) * card.LEADING + card.BELOW
            assert size * deep <= tall
            assert size > 30 or yours == "w" * 44, "large enough to read in a feed"
            longest = max(len(one) for one in [*first, *mine])
            assert longest * size * (drawing.advance() + card.TRACKING) <= place.headline[2] + 1
            assert " ".join(mine) == yours or yours == "w" * 44
            if size > place.headline[1] * 0.6 and len(mine) > 1:
                assert len(mine[-1]) >= card.ORPHAN


def test_what_the_font_cannot_draw_is_left_out_and_the_rest_kept() -> None:
    assert card.draw_card(week(), "wide", CardChoices(line="I ran 🏃.")) == card.draw_card(
        week(), "wide", CardChoices(line="I ran .")
    )


def test_no_second_line_is_a_card_with_one() -> None:
    bare = card.draw_card(week(), "wide", CardChoices(line=""))
    assert bare != card.draw_card(week(), "wide", CardChoices(line="I typed 123 prompts."))
    assert bare == card.draw_card(week(), "wide")


def test_without_the_mark_the_card_is_the_persons_alone() -> None:
    """rlx's sign and address, *Relax.* and the question go together: what is left under the
    water is the sea."""
    place = card.place_of("portrait")
    rows = read_png(card.draw_card(week(), "portrait", CardChoices(mark=False)))[2]
    foot = [
        max(row[place.margin * 3 : -place.margin * 3]) for row in rows[place.foot - 50 : place.foot]
    ]
    assert max(foot) < 90
    top = [max(row[place.margin * 3 : 500 * 3]) for row in rows[place.top : place.top + 55]]
    assert max(top) < 60


# --- when it is offered -----------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    now = [NOW.astimezone(UTC)]
    monkeypatch.setattr(state, "_now", lambda: now[0])
    return now


def _weeks_of(*hours: float, now: datetime = NOW) -> None:
    """One turn a week, this week's last: ``hours`` long each, on each week's Tuesday."""
    for back, long in enumerate(reversed(hours)):
        start = datetime(2026, 10, 27, 1, tzinfo=IST) - timedelta(days=7 * back)
        at = start
        left = long
        while left > 0:
            piece = min(left, 4.0)
            _turn(f"s{back}", "prj_a", at, at + timedelta(hours=piece), origin="agent:wake")
            at, left = at + timedelta(hours=piece), left - piece


def test_a_record_week_needs_weeks_to_beat_and_is_offered_once() -> None:
    _weeks_of(6, 8, 11)
    found = state.milestone(now=NOW, tz=IST)
    assert found is None, "two weeks before it are not enough"
    _weeks_of(5, 0, 0, 0)
    found = state.milestone(now=NOW, tz=IST)
    assert found is not None
    assert (found.kind, found.key, found.back) == ("record", "record:2026-W44", 0)
    assert found.headline == "Your agents' biggest week yet: 11 hours."
    assert state.milestone(now=NOW, tz=IST, asked=[found.key]) is None


def test_a_week_that_beats_nothing_is_no_milestone() -> None:
    _weeks_of(6, 20, 8, 11)
    assert state.milestone(now=NOW, tz=IST) is None


def test_the_first_full_week_is_offered_once_when_it_is_over() -> None:
    _weeks_of(12, 0)  # last week's, and nothing before it
    found = state.milestone(now=NOW, tz=IST)
    assert found is not None
    assert (found.kind, found.back) == ("first", 1)
    assert found.headline == "Your first full week: your agents worked 12 hours."
    assert state.milestone(now=NOW, tz=IST, asked=["first"]) is None
    _weeks_of(1, 1, 0, 0)
    assert state.milestone(now=NOW, tz=IST) is None, "two weeks before it: not the first"


def test_a_round_number_is_offered_once_and_never_a_lower_one_after() -> None:
    _weeks_of(40, 70, 1)
    found = state.milestone(now=NOW, tz=IST)
    assert found is not None
    assert (found.key, found.headline) == (
        "round:100",
        "Your agents have worked 100 hours for you.",
    )
    assert state.milestone(now=NOW, tz=IST, asked=["round:100"]) is None
    assert state.milestone(now=NOW, tz=IST, asked=["round:250"]) is None


def test_a_month_just_over_is_the_months_own_card() -> None:
    _weeks_of(21, 0)  # on 20 October
    first = datetime(2026, 11, 2, 9, tzinfo=IST)
    found = state.milestone(now=first, tz=IST)
    assert found is not None
    assert (found.period, found.back, found.key) == ("month", 1, "month:2026-10")
    assert found.headline == "October is over: your agents worked 21 hours."
    assert state.milestone(now=first + timedelta(days=5), tz=IST) is None


def _allowed(**moment: Any) -> list[str]:
    starred = star.StarState(first_seen=state._now() - timedelta(days=60))
    fields: dict[str, Any] = {"since_start": timedelta(minutes=5), **moment}
    return state.why_not(
        state.load_state(),
        starred,
        setting_on=True,
        silenced=False,
        moment=state.AppMoment(**fields),
    )


def test_it_is_offered_rarely_and_each_rule_says_why(clock: list[datetime]) -> None:
    assert _allowed() == []
    blocked: dict[str, dict[str, Any]] = {
        "already asked since rlx opened": {"asked_this_run": True},
        "something needs you": {"needs_you": True},
        "a dialog is open": {"dialog_open": True},
        "power saver is on": {"power_saver": True},
        "rlx opened less than 2 minutes ago": {"since_start": timedelta(seconds=30)},
    }
    for reason, moment in blocked.items():
        assert _allowed(**moment) == [reason]
    old = star.StarState(first_seen=clock[0] - timedelta(days=60))
    new = star.StarState(first_seen=clock[0] - timedelta(days=3))
    asked = star.StarState(
        first_seen=clock[0] - timedelta(days=60), last_ask_at=clock[0] - timedelta(days=2)
    )

    def why(starred: star.StarState, *, setting_on: bool = True, silenced: bool = False) -> Any:
        ready = state.AppMoment(since_start=timedelta(hours=1))
        return state.why_not(
            state.ShareState(), starred, setting_on=setting_on, silenced=silenced, moment=ready
        )

    assert why(old, setting_on=False) == ["turned off in App settings"]
    assert why(old, silenced=True) == ["silence mode is on"]
    assert why(new) == ["rlx was first used here less than a week ago"]
    assert why(asked) == ["rlx asked for a star less than a week ago"]


def test_not_now_rests_longer_each_time_and_the_third_is_the_last(clock: list[datetime]) -> None:
    found = state.Milestone("round", "round:100", "…")
    for rest in (30, 180):
        state.record_ask(found)
        state.not_now()
        clock[0] += timedelta(days=rest - 1)
        assert any(said.startswith("resting until") for said in _allowed())
        clock[0] += timedelta(days=2)
        assert _allowed() == []
    state.not_now()
    clock[0] += timedelta(days=4000)
    assert _allowed() == [
        "answered Not now 3 times in a row: rlx does not offer it again",
    ]
    state.shared()
    assert _allowed() == [], "a share of your own starts the count over"


def test_an_offer_unanswered_is_rested_a_month_and_counts_for_nothing(
    clock: list[datetime],
) -> None:
    """The app closed under it, or nobody was there: no second offer the next day, and no step
    toward never being offered again."""
    state.record_ask(state.Milestone("record", "record:2026-W44", "…"))
    clock[0] += timedelta(days=29)
    assert len(_allowed()) == 1
    assert state.load_state().asked == ["record:2026-W44"]
    assert state.load_state().not_nows == 0


def test_the_look_is_made_at_most_every_six_hours(
    clock: list[datetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    looks: list[object] = []
    monkeypatch.setattr(state, "milestone", lambda **kwargs: looks.append(kwargs))
    state.look()
    state.look()
    assert len(looks) == 1
    clock[0] += state.LOOK_EVERY
    state.look()
    assert len(looks) == 2


def test_a_state_that_cannot_be_read_is_a_fresh_one() -> None:
    paths.share_dir().mkdir(parents=True, exist_ok=True)
    state.state_path().write_text("{not json", encoding="utf-8")
    assert state.load_state() == state.ShareState()
    state.state_path().write_text(
        json.dumps({"not_nows": "many", "asked": ["a", 3], "rest_until": "soon"}), encoding="utf-8"
    )
    assert state.load_state() == state.ShareState(asked=["a"])


# --- where it goes ----------------------------------------------------------------------------


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """Every way out, a stand-in: the browser, the clipboard, the Downloads folder."""
    got: dict[str, Any] = {"opened": [], "pictures": [], "browser": True, "clipboard": True}

    def opener(url: str) -> bool:
        got["opened"].append(url)
        return bool(got["browser"])

    def picture(file: Path, png: bytes) -> bool:
        got["pictures"].append((file.name, png))
        return bool(got["clipboard"])

    monkeypatch.setattr(places, "_open_url", opener)
    monkeypatch.setattr(clipboard, "write_picture", picture)
    monkeypatch.setattr(folders, "downloads_dir", lambda: tmp_path / "Downloads")
    return got


TEXT = "96 hours & a nap?\n\n#ThenRelax 100% é"


def test_linkedin_and_x_open_with_the_words_and_the_picture_is_on_the_clipboard(
    out: dict[str, Any], tmp_path: Path
) -> None:
    for network in ("linkedin", "x"):
        done = places.take_to(network, TEXT, b"png", "a.png")
        assert (done.opened, done.copied, done.saved, done.words_wanted) == (
            True,
            True,
            None,
            False,
        )
        assert "Paste it in, then post." in done.said(network)
    linkedin, x = (urlsplit(url) for url in out["opened"])
    assert (linkedin.netloc, linkedin.path) == ("www.linkedin.com", "/feed/")
    assert parse_qs(linkedin.query) == {"shareActive": ["true"], "text": [TEXT]}
    assert (x.netloc, x.path, parse_qs(x.query)) == ("x.com", "/intent/tweet", {"text": [TEXT]})
    assert out["pictures"] == [("a.png", b"png")] * 2
    assert not (tmp_path / "Downloads").exists()


def test_linkedins_next_step_says_what_to_do_the_day_its_link_stops_working(
    out: dict[str, Any],
) -> None:
    said = places.take_to("linkedin", TEXT, b"png", "a.png").said("linkedin")
    assert "If your words are not there, Copy words brings them." in said


def test_an_instagram_story_is_saved_and_its_words_copied(out: dict[str, Any]) -> None:
    """No page of Instagram's takes a story: the picture is a file, and the rest is the phone's."""
    done = places.take_to("instagram", TEXT, b"png", "rlx-2026-W50-story.png")
    assert out["opened"] == ["https://www.instagram.com/"]
    assert out["pictures"] == []
    assert done.saved is not None and done.saved.read_bytes() == b"png"
    assert done.words_wanted
    said = done.said("instagram")
    assert "Send the picture to your phone" in said and "rlx-2026-W50-story.png" in said


def test_where_no_picture_can_be_copied_it_is_saved_and_said(out: dict[str, Any]) -> None:
    out["clipboard"] = False
    done = places.take_to("x", TEXT, b"png", "a.png")
    assert done.opened and not done.copied and done.words_wanted
    assert done.saved is not None and done.saved.name == "a.png"
    assert done.said("x").startswith("X is open with your words, copied too. It is saved at ")


def test_where_no_browser_can_be_opened_nothing_is_lost(out: dict[str, Any]) -> None:
    out["browser"] = False
    done = places.take_to("linkedin", TEXT, b"png", "a.png")
    assert not done.opened and done.words_wanted
    assert done.said("linkedin") == "No browser can be opened from here. Your words are copied."


def test_x_counts_a_link_as_23_and_an_emoji_as_2() -> None:
    assert places.weight("x", "hello there") == 11
    assert places.weight("x", "see aisquare.studio/rlx") == 4 + 23
    assert places.weight("x", "ramen 🍜") == 8
    assert places.weight("linkedin", "ramen 🍜") == 7


def test_a_picture_is_saved_beside_one_already_there_never_over_it(tmp_path: Path) -> None:
    name = places.picture_name(week(), "portrait")
    assert name == "rlx-2026-W50-portrait.png"
    first = places.save_picture(b"one", name, tmp_path / "d")
    second = places.save_picture(b"two", name, tmp_path / "d")
    assert (first.name, second.name) == (name, "rlx-2026-W50-portrait-2.png")
    assert (first.read_bytes(), second.read_bytes()) == (b"one", b"two")


def test_saves_at_once_are_as_many_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every one of them finds the first name free, and only then may any of them write."""
    many = 6
    barrier = threading.Barrier(many, timeout=20)
    real, met = Path.open, threading.local()

    def together(self: Path, mode: str = "r") -> Any:
        if not getattr(met, "yes", False):
            met.yes = True
            barrier.wait()
        return real(self, mode)

    monkeypatch.setattr(Path, "open", together)
    with ThreadPoolExecutor(many) as pool:
        jobs = [
            pool.submit(places.save_picture, b"picture %d" % at, "a.png", tmp_path)
            for at in range(many)
        ]
        saved = [job.result() for job in jobs]
    monkeypatch.undo()  # reading them back opens them too
    assert {file.name for file in saved} == {"a.png", *(f"a-{at}.png" for at in range(2, many + 1))}
    assert [file.read_bytes() for file in saved] == [b"picture %d" % at for at in range(many)]


def test_a_save_that_fails_leaves_no_half_of_a_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Full(io.BytesIO):
        def write(self, _png: object) -> int:
            raise OSError("no space left")

    def made(self: Path, _mode: str) -> Full:
        self.touch()
        return Full()

    monkeypatch.setattr(Path, "open", made)
    with pytest.raises(OSError, match="no space left"):
        places.save_picture(b"png", "a.png", tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("platform", "env", "tools", "starts", "piped"),
    [
        ("darwin", {}, (), "osascript", False),
        ("win32", {}, (), "powershell", False),
        ("linux", {"WAYLAND_DISPLAY": "w"}, ("wl-copy",), "wl-copy", True),
        ("linux", {"DISPLAY": ":0"}, ("xclip",), "xclip", False),
        ("linux", {"DISPLAY": ":0"}, (), None, False),
        ("linux", {}, ("wl-copy", "xclip"), None, False),
    ],
)
def test_the_platforms_own_tool_takes_the_picture(
    platform: str, env: dict[str, str], tools: tuple[str, ...], starts: str | None, piped: bool
) -> None:
    found = clipboard.picture_command(
        Path("/p/it's.png"),
        platform=platform,
        env=env,
        which=lambda name: name if name in tools else None,
    )
    if starts is None:
        assert found is None
        return
    assert found is not None
    assert (found[0][0], found[1]) == (starts, piped)


def test_no_quote_in_a_path_ends_powershells_string() -> None:
    """It takes the curly ones for quotes as well; doubled, each is only itself."""
    picture = Path("/Users/d\u2019Arc/it's \u201bhers\u2018.png")
    found = clipboard.picture_command(picture, platform="win32", env={})
    assert found is not None
    inside = re.search(r"FromFile\('(.*)'\)", found[0][-1])
    assert inside is not None
    said = inside[1]
    assert re.sub("(['\u2018\u2019\u201a\u201b])\\1", r"\1", said) == str(picture)
    assert all(len(run) % 2 == 0 for run in re.findall("['\u2018\u2019\u201a\u201b]+", said))


def test_over_ssh_no_clipboard_is_written(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[object] = []

    def tool(*args: object) -> bool:
        ran.append(args)
        return True

    monkeypatch.setattr(clipboard, "_picture_tool", tool)
    monkeypatch.setattr(clipboard, "session_is_remote", lambda _env: True)
    assert not places.copy_picture(b"png", "a.png")
    assert ran == []
    monkeypatch.setattr(clipboard, "session_is_remote", lambda _env: False)
    monkeypatch.setattr(clipboard, "picture_command", lambda *_a, **_k: (("tool",), True))
    assert places.copy_picture(b"png", "a.png")
    assert ran == [(("tool",), b"png")]
