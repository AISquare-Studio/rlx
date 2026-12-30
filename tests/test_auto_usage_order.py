"""OA10 — automatic usage management's order: the week that resets soonest goes first.

The tick changes only the order the balanced pick ranks its seats in: a seat whose five hours
would stall an agent after every seat with five-hour room, then the week that resets soonest
among plans big enough to take an agent, then the score, then the priority order, for every
tier alike. Room, the person's reserve and the fair share are the balanced pick's own,
unchanged. Each test feeds the pure pick figures, and pins rc's own answer beside the tick's
where the two differ, so it says what the tick changes.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core.config import AccountsSettings
from aisquare.models import ClaudeAccount, ClaudeUsage
from aisquare.services import claude_accounts as service
from aisquare.services.claude_accounts import Seat, Tier

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)

TWENTY_X = service.plan_units("max 20x")
FIVE_X = service.plan_units("max 5x")
PRO = service.plan_units("pro")


def _in(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def _auto(seats: list[Seat], tier: Tier = "normal") -> int | None:
    return service.balanced_pick(seats, tier, now=NOW, auto=True).slot


def _rc(seats: list[Seat], tier: Tier = "normal") -> int | None:
    return service.balanced_pick(seats, tier, now=NOW).slot


def test_the_week_that_resets_soonest_goes_first() -> None:
    """A Max 5x whose week resets in 10 hours with 70% left goes before one with all of its
    week left that resets in four days: what the first does not spend by tonight is lost. rc
    takes the one with the most room."""
    seats = [
        Seat(1, FIVE_X, week_used=0.0, week_resets_at=_in(96)),
        Seat(2, FIVE_X, week_used=30.0, week_resets_at=_in(10)),
    ]
    assert _rc(seats) == 1
    assert _auto(seats) == 2


def test_the_owners_measured_accounts_send_the_first_launch_to_the_week_ending_tonight() -> None:
    """The owner's four accounts as measured for #35 (2026-11-25): three Max 5x at 0-4% of
    the week resetting in 4 days, 2 days and 10 hours, and the personal Max 20x at 45%,
    resetting in 6 days. A coder goes to the Max 5x that resets in 10 hours, where rc took
    the Max 20x for its room."""
    seats = [
        Seat(1, FIVE_X, week_used=0.0, week_resets_at=_in(96)),
        Seat(2, FIVE_X, week_used=2.0, week_resets_at=_in(48)),
        Seat(3, FIVE_X, week_used=4.0, week_resets_at=_in(10)),
        Seat(4, TWENTY_X, week_used=45.0, week_resets_at=_in(144), human=True),
    ]
    assert _rc(seats) == 4
    assert _auto(seats) == 3


@pytest.mark.parametrize("tier", ["high", "normal", "low"])
def test_every_tier_takes_the_same_order(tier: Tier) -> None:
    """The manager and the captain too: a week that resets soonest refills soonest, so it is
    the safest seat while its five hours have room. rc's high tier takes the longest runway,
    the opposite."""
    seats = [
        Seat(1, FIVE_X, week_used=20.0, week_resets_at=_in(150)),
        Seat(2, FIVE_X, week_used=20.0, week_resets_at=_in(20)),
    ]
    assert _auto(seats, tier) == 2
    if tier == "high":
        assert _rc(seats, tier) == 1


def test_five_hours_past_sixty_percent_go_after_five_hours_with_room() -> None:
    """The week that resets soonest, with its five hours 70% used, is passed over for one
    whose five hours have room: an agent placed there would stall within the hour. rc's
    reset-soonest takes it all the same."""
    seats = [
        Seat(1, FIVE_X, week_used=10.0, week_resets_at=_in(5), session_used=70.0),
        Seat(2, FIVE_X, week_used=10.0, week_resets_at=_in(30), session_used=5.0),
    ]
    assert service.balanced_pick(seats, "normal", now=NOW, soonest=True).slot == 1
    assert _auto(seats) == 2


def test_five_hours_filling_faster_than_they_reset_go_after() -> None:
    """An hour into its five hours and 30% used, the window fills before it resets at the pace
    it is going, so the other account goes first; two and a half hours in, 30% is behind the
    pace, and the week that resets soonest keeps its place."""
    early = [
        Seat(
            1,
            FIVE_X,
            week_used=10.0,
            week_resets_at=_in(5),
            session_used=30.0,
            session_resets_at=_in(4),
        ),
        Seat(2, FIVE_X, week_used=10.0, week_resets_at=_in(30)),
    ]
    assert _auto(early) == 2
    late = [
        Seat(
            1,
            FIVE_X,
            week_used=10.0,
            week_resets_at=_in(5),
            session_used=30.0,
            session_resets_at=_in(2.5),
        ),
        Seat(2, FIVE_X, week_used=10.0, week_resets_at=_in(30)),
    ]
    assert _auto(late) == 1


def test_a_window_in_its_first_half_hour_is_not_judged_by_its_pace() -> None:
    """Ten minutes in, one request reads as a steep pace: the window is not judged yet."""
    seats = [
        Seat(
            1,
            FIVE_X,
            week_used=10.0,
            week_resets_at=_in(5),
            session_used=15.0,
            session_resets_at=_in(5) - timedelta(minutes=10),
        ),
        Seat(2, FIVE_X, week_used=10.0, week_resets_at=_in(30)),
    ]
    assert _auto(seats) == 1


@pytest.mark.parametrize(
    ("session_used", "session_resets_at", "stalls"),
    [
        (None, None, False),  # a plan with no five-hour window: nothing to stall
        (0.0, None, False),  # no window open
        (59.0, None, False),  # under 60%, its pace unknown
        (60.0, None, True),
        (25.0, _in(4), True),  # an hour in: 25% used of the 20% gone
        (15.0, _in(4), False),
        (99.0, _in(0.1), True),
    ],
)
def test_what_stalls(
    session_used: float | None, session_resets_at: datetime | None, stalls: bool
) -> None:
    seat = Seat(
        1,
        FIVE_X,
        week_resets_at=_in(10),
        session_used=session_used,
        session_resets_at=session_resets_at,
    )
    assert service.stalling(seat, NOW) is stalls


def test_the_persons_own_account_keeps_its_reserve() -> None:
    """The person's own account resets soonest, but only 19% of its week is left: the 20%
    kept for them while another account has room leaves it none, so the agent goes to the
    other. With no other account, it is spent."""
    personal = Seat(1, FIVE_X, week_used=81.0, week_resets_at=_in(3), human=True)
    other = Seat(2, FIVE_X, week_used=40.0, week_resets_at=_in(100))
    assert _auto([personal, other]) == 2
    assert _auto([personal]) == 1


def test_the_fair_share_still_stops_a_pile_up() -> None:
    """The account whose week resets soonest takes agents to one over its share of the room
    and no more: then the next soonest does."""
    soon = Seat(1, FIVE_X, week_used=50.0, week_resets_at=_in(6), live={"normal": 3})
    next_ = Seat(2, FIVE_X, week_used=50.0, week_resets_at=_in(40), live={"normal": 1})
    late = Seat(3, FIVE_X, week_used=50.0, week_resets_at=_in(120))
    assert _auto([soon, next_, late]) == 2
    assert _auto([replace(soon, live={"normal": 1}), next_, late]) == 1


def test_a_plan_too_small_for_an_agent_is_not_preferred_for_its_reset() -> None:
    """A Pro beside a Max 20x is a twentieth of it: one agent fills its five hours, so its
    reset does not put it first. A Max 5x beside the Max 20x is a quarter of it, and does;
    two Pros are ranked by their resets between them."""
    pro = Seat(1, PRO, week_used=10.0, week_resets_at=_in(2))
    big = Seat(2, TWENTY_X, week_used=10.0, week_resets_at=_in(120))
    assert _auto([pro, big]) == 2
    five = Seat(1, FIVE_X, week_used=10.0, week_resets_at=_in(2))
    assert _auto([five, big]) == 1
    other_pro = Seat(2, PRO, week_used=10.0, week_resets_at=_in(120))
    assert _auto([other_pro, pro]) == 1


def test_a_week_with_no_reset_known_goes_after_one_with_a_reset() -> None:
    unknown = Seat(1, FIVE_X, week_used=0.0)
    known = Seat(2, FIVE_X, week_used=50.0, week_resets_at=_in(150))
    assert _rc([unknown, known]) == 1
    assert _auto([unknown, known]) == 2


def test_the_same_reset_goes_to_the_score_then_the_order() -> None:
    """Weeks that reset at the same moment: the most room for its load, then the first in the
    order."""
    roomy = Seat(2, FIVE_X, week_used=10.0, week_resets_at=_in(30))
    busy = Seat(1, FIVE_X, week_used=10.0, week_resets_at=_in(30), live={"normal": 1})
    assert _auto([busy, roomy]) == 2
    twin = Seat(3, FIVE_X, week_used=10.0, week_resets_at=_in(30))
    assert _auto([roomy, twin]) == 2
    assert _auto([twin, roomy]) == 3


def test_the_reason_says_the_week_and_what_is_left() -> None:
    """What the spawn line and a hand-over's note say after the account: the week's reset,
    what is left of it, and the fair share; a day or more away, the weekday."""
    seats = [
        Seat(1, FIVE_X, week_used=0.0, week_resets_at=_in(96)),
        Seat(2, FIVE_X, week_used=60.0, week_resets_at=_in(5)),
    ]
    placed = service.balanced_pick(seats, "normal", now=NOW, auto=True)
    assert placed.slot == 2
    assert placed.reason == "its week resets in 5h with 40% left · fair share 1/1"
    later = service.balanced_pick(
        [Seat(1, FIVE_X, week_used=45.0, week_resets_at=_in(50))], "low", now=NOW, auto=True
    )
    weekday = _in(50).astimezone().strftime("%a")
    assert later.reason == f"its week resets {weekday} with 55% left · fair share 1/1"


def test_the_reason_names_a_sooner_week_whose_five_hours_are_nearly_used() -> None:
    seats = [
        Seat(1, FIVE_X, week_used=10.0, week_resets_at=_in(5), session_used=80.0),
        Seat(2, FIVE_X, week_used=45.0, week_resets_at=_in(50)),
    ]
    placed = service.balanced_pick(
        seats, "normal", now=NOW, auto=True, names={1: "plain claude", 2: "account 2"}
    )
    assert placed.slot == 2
    assert placed.reason.startswith("plain claude's five hours are nearly used · its week ")
    unnamed = service.balanced_pick(seats, "normal", now=NOW, auto=True)
    assert unnamed.reason.startswith("account 1's five hours are nearly used · ")


def test_off_the_order_is_rcs() -> None:
    """``auto`` off, the session's reset changes nothing: the seats rc ranked rank alike."""
    seats = [
        Seat(1, FIVE_X, week_used=0.0, week_resets_at=_in(96), session_resets_at=_in(1)),
        Seat(2, FIVE_X, week_used=30.0, week_resets_at=_in(10), session_resets_at=_in(4)),
    ]
    bare = [
        Seat(1, FIVE_X, week_used=0.0, week_resets_at=_in(96)),
        Seat(2, FIVE_X, week_used=30.0, week_resets_at=_in(10)),
    ]
    tiers: tuple[Tier, ...] = ("high", "normal", "low")
    for tier in tiers:
        for soonest in (False, True):
            off = service.balanced_pick(seats, tier, now=NOW, soonest=soonest)
            rc = service.balanced_pick(bare, tier, now=NOW, soonest=soonest)
            assert (off.slot, off.reason) == (rc.slot, rc.reason)


# ------------------------------------------------------------------------- the line under the tick

ON = AccountsSettings(auto_usage=True)


def _account(slot: int) -> ClaudeAccount:
    return ClaudeAccount(
        slot=slot, config_dir=Path(f"accounts/{slot}"), managed=True, position=slot
    )


def _reading(
    week: float, hours: float | None, *, session: float = 5.0, session_hours: float = 3.0
) -> ClaudeUsage:
    return ClaudeUsage(
        available=True,
        session_percent=session,
        session_resets_at=_in(session_hours),
        week_percent=week,
        week_resets_at=_in(hours) if hours is not None else None,
    )


def _line(
    readings: dict[int, ClaudeUsage],
    settings: AccountsSettings = ON,
    labels: dict[int, str] | None = None,
) -> str:
    return service.auto_usage_line(
        [_account(slot) for slot in (2, 3, 4)],
        readings,
        settings,
        balance=service.Balance(),
        plans=dict.fromkeys((2, 3, 4), "max 5x"),
        labels=labels,
        now=NOW,
    )


@pytest.mark.parametrize(
    ("settings", "said"),
    [
        (AccountsSettings(), service.AUTO_USAGE_OFF_BY_ROOM),
        (AccountsSettings(pick="default"), service.AUTO_USAGE_OFF_BY_DEFAULT),
        (AccountsSettings(prefer="reset-soonest"), service.AUTO_USAGE_OFF_SOONEST),
    ],
)
def test_off_the_line_says_what_launches_do_instead(settings: AccountsSettings, said: str) -> None:
    assert _line({2: _reading(0.0, 96)}, settings) == said


def test_on_the_line_names_the_account_its_week_and_what_is_left() -> None:
    readings = {2: _reading(0.0, 96), 3: _reading(2.0, 48), 4: _reading(4.0, 10)}
    assert _line(readings) == "Using account 4 first: its week resets in 10h with 96% left."
    weekday = _in(30).astimezone().strftime("%a")
    assert _line({2: _reading(45.0, 30)}) == (
        f"Using account 2 first: its week resets {weekday} with 55% left."
    )


def test_the_line_says_whose_five_hours_send_the_launch_elsewhere_and_until_when() -> None:
    readings = {
        2: _reading(10.0, 30),
        3: _reading(10.0, 5, session=70.0, session_hours=1.5),
    }
    until = _in(1.5).astimezone().strftime("%H:%M")
    assert _line(readings) == (
        f"Account 3's week resets first, but its five hours are nearly used until {until}: "
        "using account 2 meanwhile."
    )
    named = _line(readings, labels={2: "dev", 3: "the man"})
    assert named.startswith("the man's week resets first, ") and named.endswith(
        ": using dev meanwhile."
    )


@pytest.mark.parametrize("jitter", [-0.4, 0.4])
def test_the_words_do_not_change_with_the_jitter_of_a_reset(jitter: float) -> None:
    """Two weeks that reset in the same minute, one whose five hours are nearly used: neither
    is the sooner, whichever the endpoint's sub-second jitter puts ahead at this read, so the
    line and the launch's reason keep their words. Nor does it choose which of two is named."""
    apart = jitter / 3600
    readings = {
        2: _reading(40.0, 10),
        3: _reading(10.0, 10 + apart, session=80.0),
        4: _reading(10.0, 48),
    }
    assert _line(readings) == "Using account 2 first: its week resets in 10h with 60% left."
    seats = [
        Seat(2, FIVE_X, week_used=40.0, week_resets_at=_in(10)),
        Seat(3, FIVE_X, week_used=10.0, week_resets_at=_in(10 + apart), session_used=80.0),
    ]
    placed = service.balanced_pick(seats, "normal", now=NOW, auto=True)
    assert placed.slot == 2
    assert placed.reason.startswith("its week resets in 10h with 60% left"), placed.reason

    both = {
        2: _reading(10.0, 5 + apart, session=80.0),
        3: _reading(10.0, 5, session=80.0),
        4: _reading(10.0, 48),
    }
    assert _line(both).startswith("Account 2's week resets first, but "), _line(both)


def test_the_line_when_nothing_can_be_read_or_everything_is_full() -> None:
    assert _line({}) == service.AUTO_USAGE_UNREAD
    unread = ClaudeUsage(available=False, reason="scripted")
    assert _line({2: unread, 3: unread}) == service.AUTO_USAGE_UNREAD
    assert _line({2: _reading(90.0, 10), 3: _reading(99.0, 40)}) == service.AUTO_USAGE_FULL


def test_the_line_when_every_week_resets_together_or_none_says_when() -> None:
    assert _line({2: _reading(10.0, 30), 3: _reading(40.0, 30)}) == service.AUTO_USAGE_SAME_RESET
    unknown = {2: _reading(50.0, None), 3: _reading(10.0, None)}
    assert _line(unknown) == "Using account 3 first: it has the most room for another agent."


def test_the_line_when_every_account_with_room_is_stalling() -> None:
    readings = {
        2: _reading(10.0, 30, session=75.0),
        3: _reading(10.0, 5, session=80.0),
    }
    assert _line(readings) == "Using account 3 first, though its five hours are nearly used."
