"""``services.share`` (SHR1): the figures, the words, the card, when it is offered, where it goes,
and the writer.

The figures are read from made-up turns in the test's own store. No test opens a browser, writes a
clipboard, starts an agent or asks GitHub: each way out is a stand-in here, and the package's one
rule, that nothing of the work is named unless the person turned it on, is checked on every text.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from aisquare.core import atomic, clipboard, drawing, paths
from aisquare.services import persona_import, star
from aisquare.services.share import card, highlight, places, state, words, writer
from aisquare.services.share.card import CardChoices
from aisquare.services.share.highlight import Hour, Worked
from tests.share_weeks import MONDAY, week
from tests.test_drawing import read_png
from tests.test_outcomes import _at, _event, _turn
from tests.usage_stats_support import IST

NOW = datetime(2026, 10, 29, 15, 0, tzinfo=IST)
"""Thursday of 2026-W44."""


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


@pytest.mark.parametrize(
    ("answer", "line"),
    [
        ("made ramen", "I made ramen."),
        ("  made   ramen ", "I made ramen."),
        ("I slept!", "I slept!"),
        ("I'm at the lake", "I'm at the lake."),
        ("", "I typed 123 prompts."),
        ("   ", "I typed 123 prompts."),
    ],
)
def test_your_line_is_yours_and_empty_it_is_still_true(answer: str, line: str) -> None:
    assert words.your_line(answer, week()) == line


def test_the_hands_off_headline_never_contradicts_itself() -> None:
    """*7 hours without a prompt from me. I typed 123 prompts.* read as a mistake."""
    angle = next(a for a in words.angles(week()) if a.key == "hands-off")
    assert angle.said == "7 hours without a prompt from me."
    assert words.your_line("", week(), angle.key) == "They kept going."


EVERY_POST = [
    (network, voice) for network in places.NETWORKS for voice in words.voices_for(network)
]


@pytest.mark.parametrize(("network", "voice"), EVERY_POST)
@pytest.mark.parametrize("answer", ["made ramen", "", "x" * words.LINE_LIMIT])
@pytest.mark.parametrize("period", ["week", "month"])
def test_every_post_fits_its_network_and_names_and_sells_nothing(
    network: words.Network, voice: words.Voice, answer: str, period: highlight.Period
) -> None:
    for changed in ({}, {"minutes_per_prompt": None, "prompts": 0}, {"hands_off": timedelta(0)}):
        found = week(period=period, **changed)
        text = words.post(found, network, voice, answer=answer, helped="smaller tasks")
        assert places.left(network, text) >= 0, text
        assert text.endswith(f"\n\n{words.TAG}") and text.count("#") == 1
        assert "atlas-api" not in text and words.LINK not in text
        assert (
            "None" not in text and "  " not in text and ". ." not in text and "0 prompt" not in text
        )


def test_no_post_opens_on_what_the_picture_already_says() -> None:
    """Ten people's posts, the same headline on each picture, must not read as one campaign."""
    found = week()
    texts = [words.post(found, n, v, answer="made ramen") for n, v in EVERY_POST]
    picture = {angle.said for angle in words.angles(found)}
    assert not any(text.startswith(said) for text in texts for said in picture)
    assert not any(words.QUESTION in text for text in texts), "the picture asks it"
    assert len({text.split("\n")[0] for text in texts}) == len(
        {(n, v) for n, v in EVERY_POST if n != "tiktok"}
    ), "each voice opens in its own way (a caption is the same on both its networks)"


def test_the_playful_line_changes_from_week_to_week() -> None:
    later = week(since=MONDAY + timedelta(days=7))
    assert words.post(week()).split("\n")[0] != words.post(later).split("\n")[0]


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
    said = words.alt_text(week(), answer="made ramen")
    assert "My agents worked 96 hours. I made ramen." in said
    assert "agents were at work in 91 of its 168 hours, and I typed in 10" in said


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
    width, height, rows = read_png(card.draw_card(week(), shape, CardChoices(answer="made ramen")))
    assert (width, height) == card.SIZES[shape]
    place = card.place_of(shape)
    sun = round(place.sun[0]) * 3
    body = rows[place.horizon - 6][sun : sun + 3]
    assert body[0] > 230 and body[0] > body[2] + 60, "a warm sun on the horizon"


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
@pytest.mark.parametrize(
    "answer", ["ran", "slept through it", "w" * 44, "watched the sunset with them"]
)
def test_the_headline_fits_and_leaves_no_word_alone(shape: card.Shape, answer: str) -> None:
    place = card.place_of(shape)
    most_rows = 3 if shape in ("wide", "square") else 4
    for angle in words.angles(week()):
        yours = words.your_line(answer, week(), angle.key)
        size, first, mine = card._headline(
            angle.lines, yours, most=place.headline[1], wide=place.headline[2], rows=most_rows
        )
        longest = max(len(line) for line in [*first, *mine])
        assert longest * size * (drawing.advance() + card.TRACKING) <= place.headline[2] + 1
        assert " ".join(mine) == yours or answer == "w" * 44
        if size > place.headline[1] * 0.6 and len(mine) > 1:
            assert len(mine[-1]) >= card.ORPHAN


def test_a_line_the_font_cannot_draw_falls_back_to_the_measured_one() -> None:
    assert card.draw_card(week(), "wide", CardChoices(answer="")) != card.draw_card(
        week(), "wide", CardChoices(answer="made 拉麺")
    )
    assert card.draw_card(week(), "wide", CardChoices(answer="ran 🏃")) == card.draw_card(
        week(), "wide", CardChoices(answer="ran .")
    )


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
    state.shared("made ramen")
    assert _allowed() == [], "a share of your own starts the count over"
    assert state.load_state().answer == "made ramen"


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


def test_a_composer_is_opened_with_the_words_as_they_are(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def opener(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr(places, "_open_url", opener)
    text = "96 hours & a nap?\n\n#ThenRelax 100% é"
    assert places.open_composer("linkedin", text)
    assert places.open_composer("x", text)
    assert not places.open_composer("instagram", text), "no link opens one there"
    linkedin, x = (urlsplit(url) for url in opened)
    assert (linkedin.netloc, linkedin.path) == ("www.linkedin.com", "/feed/")
    assert parse_qs(linkedin.query) == {"shareActive": ["true"], "text": [text]}
    assert (x.netloc, x.path, parse_qs(x.query)) == ("x.com", "/intent/tweet", {"text": [text]})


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


# --- the writer -------------------------------------------------------------------------------

REAL_TURN = writer._turn
"""The writer's own, taken before ``tests/conftest.py`` replaces it: no test runs a model."""

DRAFT = {
    "idea": "moment",
    "linkedin": "96 hours of work. I made ramen. #ThenRelax",
    "x": "96 hours. Ramen. #ThenRelax",
    "caption": "Ramen. #ThenRelax",
    "line": "I made ramen",
}


def _answering(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> list[tuple[str, Path, threading.Event | None]]:
    sent: list[tuple[str, Path, threading.Event | None]] = []

    def turn(
        stdin: str, schema: Mapping[str, object], folder: Path, cancel: threading.Event | None
    ) -> object:
        assert schema is writer.ANSWER_SCHEMA
        sent.append((stdin, folder, cancel))
        return answer

    monkeypatch.setattr(writer, "_turn", turn)
    return sent


def test_the_writer_is_given_the_facts_and_your_lines_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _answering(monkeypatch, {"drafts": [DRAFT]})
    answers = writer.Answers("the migration went out", "made ramen")
    (draft,) = writer.write(week(), answers)
    ((stdin, folder, _),) = sent
    assert folder == paths.share_dir() / "2026-W50"
    assert '"agent_hours": 96' in stdin and "the migration went out" in stdin
    assert "atlas-api" not in stdin and "cost" in stdin, "the brief forbids it: no figure of it"
    assert str(Path.home()) not in stdin
    assert (draft.line, draft.text("x")) == ("made ramen", DRAFT["x"])
    assert draft.text("instagram") == draft.text("tiktok") == DRAFT["caption"]
    assert writer.kept_drafts(week()) == [draft]
    assert set(json.loads((folder / "facts.json").read_text("utf-8"))) == {"facts", "answers"}


def test_every_fact_has_a_label_the_app_shows_before_it_runs() -> None:
    assert set(writer.facts_for(week(), names=True)) == set(writer.FACT_LABELS)
    assert "projects" not in writer.facts_for(week())
    assert "pull_requests_of_mine_merged" not in writer.facts_for(week(prs_merged=None))


def test_a_number_it_made_up_is_said(monkeypatch: pytest.MonkeyPatch) -> None:
    made_up = {**DRAFT, "linkedin": "96 hours, 10,000 users and 3 noodles. #ThenRelax"}
    _answering(monkeypatch, {"drafts": [made_up]})
    (draft,) = writer.write(week(), writer.Answers("", "ate 3 noodles"))
    assert draft.unsure == ("10,000",)


def test_a_secret_is_scrubbed_on_the_way_in_and_on_the_way_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "ghp_" + "a1B2" * 9
    sent = _answering(monkeypatch, {"drafts": [{**DRAFT, "x": f"look {secret}"}]})
    (draft,) = writer.write(week(), writer.Answers(f"rotated {secret}", ""))
    assert secret not in sent[0][0]
    assert secret not in draft.x


@pytest.mark.parametrize(
    "answer", [None, "words", {}, {"drafts": []}, {"drafts": [{"idea": "moment"}]}, {"drafts": "x"}]
)
def test_an_answer_with_no_draft_is_a_failure_with_a_line(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    _answering(monkeypatch, answer)
    with pytest.raises(writer.WriterFailed, match="no draft"):
        writer.write(week(), writer.Answers())


def test_the_engines_failure_and_stop_are_the_writers(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(*_args: object, **_kwargs: object) -> object:
        raise persona_import.EngineUnavailable("manager engine: 'claude' is not on PATH")

    monkeypatch.setattr(writer, "_turn", REAL_TURN)
    monkeypatch.setattr(persona_import, "headless_turn", failing)
    with pytest.raises(writer.WriterFailed, match=r"^'claude' is not on PATH$"):
        writer.write(week(), writer.Answers())

    def stopped(*_args: object, **_kwargs: object) -> object:
        raise persona_import.ImportCancelled("cancelled")

    monkeypatch.setattr(persona_import, "headless_turn", stopped)
    with pytest.raises(writer.WriterStopped):
        writer.write(week(), writer.Answers())


def test_kept_drafts_that_cannot_be_read_are_none() -> None:
    assert writer.kept_drafts(week()) == []
    folder = writer.folder_for(week())
    folder.mkdir(parents=True)
    atomic.write_replacing(folder / "drafts.json", '{"drafts": [{"nope": 1}]}')
    assert writer.kept_drafts(week()) == []
