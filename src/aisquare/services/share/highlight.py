"""The highlight's figures: one week, or one month, of your agents' work.

Measured by ``services.outcomes`` from the turns, tasks and transcripts this machine recorded, the
same rows and rules ``outcomes`` reports, so the two never disagree. Beside its figures, three it
does not have, from the same turns:

- **the hours** (:attr:`Highlight.hours`): 7 days by 24 hours, how much of each hour an agent was
  at work in, and whether you typed in it: the lights on the card's water;
- **the night**: agent time between :data:`NIGHT_FROM` and :data:`NIGHT_TO`, local;
- **hands off**: the longest stretch agents kept at it (no gap over :data:`GAP`) between two
  prompts of yours. An approval is not recorded as a prompt, so it is "without a prompt from you".

Times are local. A month is a calendar month; its 7 days are its weekdays, each hour averaged over
the weeks it had. Read off the UI thread: it reads transcripts and git.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Literal

from aisquare.core import prompt_origin
from aisquare.core.store import ContextStore, store_session
from aisquare.services import outcomes, usage_stats

Period = Literal["week", "month"]
PERIODS: tuple[Period, ...] = ("week", "month")

NIGHT_FROM, NIGHT_TO = 22, 7
"""The night's local hours: from 22:00 until 07:00."""

GAP = timedelta(minutes=15)
"""The longest pause between two turns that is still one stretch of work."""

MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August", "September",
    "October", "November", "December",
)  # fmt: skip


@dataclass(frozen=True)
class Hour:
    """One hour of the week on the card."""

    work: float = 0.0
    """How much of it an agent was at work in, 0 to 1."""
    typed: bool = False
    """You prompted an agent in it."""


Hours = tuple[tuple[Hour, ...], ...]
NO_HOURS: Hours = tuple(tuple(Hour() for _ in range(24)) for _ in range(7))


@dataclass(frozen=True)
class Highlight:
    """A week's or a month's figures. ``None`` is not measured, never 0."""

    period: Period
    since: datetime
    until: datetime
    in_progress: bool = False
    agent_hours: float = 0.0
    prompts: int = 0
    """The turns you started."""
    minutes_per_prompt: float | None = None
    tasks_done: int = 0
    prs_merged: int | None = None
    sessions: int = 0
    side_by_side: int = 0
    """The most agents at work at one moment."""
    night_hours: float = 0.0
    hands_off: timedelta = timedelta(0)
    hours: Hours = NO_HOURS
    projects: tuple[str, ...] = ()
    """The repositories' names, busiest first: on the card only when you turn them on."""

    @property
    def label(self) -> str:
        """``week 50``, or ``December``."""
        if self.period == "month":
            return MONTHS[self.since.month - 1]
        return f"week {self.since.date().isocalendar()[1]}"

    @property
    def this(self) -> str:
        """``this week`` while it runs, ``last week`` once over; a month by its name."""
        if self.period == "month":
            return "this month" if self.in_progress else f"in {self.label}"
        return "this week" if self.in_progress else "last week"

    @property
    def key(self) -> str:
        """What names the period in ``share.json``: ``2026-W50``, ``2026-12``."""
        if self.period == "month":
            return f"{self.since.year}-{self.since.month:02d}"
        year, week, _ = self.since.date().isocalendar()
        return f"{year}-W{week:02d}"

    @property
    def night_share(self) -> float:
        return self.night_hours / self.agent_hours if self.agent_hours else 0.0

    @property
    def empty(self) -> bool:
        """Nothing to show: no agent worked in it."""
        return self.agent_hours < 0.05 and not self.tasks_done


@dataclass(frozen=True)
class Worked:
    """One timed turn, local: who started it and how long it ran."""

    session: str
    start: datetime
    seconds: float
    yours: bool

    @property
    def worked_until(self) -> datetime:
        return self.start + timedelta(seconds=self.seconds)


def _month_window(day: date, tz: tzinfo | None) -> tuple[datetime, datetime]:
    first = day.replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    return usage_stats._day_start(first, tz), usage_stats._day_start(following, tz)


def window(
    period: Period, *, now: datetime, tz: tzinfo | None = None, back: int = 0
) -> tuple[datetime, datetime]:
    """The local start and end of the ``period`` ``back`` before the current one (0: this one)."""
    today = usage_stats._local(now, tz).date()
    if period == "week":
        week = outcomes.week_of(today - timedelta(days=7 * back), tz)
        return week.start, week.end
    for _ in range(back):
        today = today.replace(day=1) - timedelta(days=1)
    return _month_window(today, tz)


def measure(
    period: Period = "week",
    *,
    back: int = 0,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    use_gh: bool = False,
    store: ContextStore | None = None,
) -> Highlight:
    """The ``period`` measured, the one ``back`` before this one. ``use_gh``: the pull requests of
    yours that merged are counted too, which asks GitHub through ``gh``."""
    when = now or datetime.now(UTC)
    if store is not None:
        return _measure_in(store, period, back, when, tz, use_gh)
    with store_session() as owned:
        return _measure_in(owned, period, back, when, tz, use_gh)


def _measure_in(
    store: ContextStore, period: Period, back: int, now: datetime, tz: tzinfo | None, use_gh: bool
) -> Highlight:
    since, end = window(period, now=now, tz=tz, back=back)
    before, _ = window(period, now=now, tz=tz, back=back + 1)
    this = outcomes.Window(since, min(end, now))
    read = outcomes._read_week(store, this, outcomes.Window(before, since), now, use_gh)
    totals, effort, direction = outcomes._measure_window(read, this, "this")
    turns = [
        Worked(
            turn.session_id or "",
            usage_stats._local(turn.started, tz),
            turn.seconds or 0.0,
            turn.origin.startswith(f"{prompt_origin.HUMAN}:"),
        )
        for turn in outcomes._window_turns(read, this)
    ]
    weeks = max(1.0, (this.until - this.since) / timedelta(days=7)) if period == "month" else 1.0
    return Highlight(
        period,
        usage_stats._local(since, tz),
        usage_stats._local(this.until, tz),
        in_progress=now < end,
        agent_hours=effort.agent_hours,
        prompts=direction.human_turns,
        minutes_per_prompt=direction.agent_minutes_per_human_prompt,
        tasks_done=totals.tasks_done,
        prs_merged=totals.prs_merged,
        sessions=effort.sessions,
        side_by_side=side_by_side(turns),
        night_hours=night_hours(turns),
        hands_off=hands_off(turns),
        hours=hours_of(turns, weeks),
        projects=tuple(repo.name for repo in totals.repos),
    )


# --- from the turns ------------------------------------------------------------------------


def _pieces(turn: Worked) -> list[tuple[datetime, float]]:
    """``turn`` cut at each local hour: (the moment a piece starts, its seconds)."""
    out: list[tuple[datetime, float]] = []
    at, left = turn.start, turn.seconds
    while left > 0:
        into = at.minute * 60 + at.second + at.microsecond / 1e6
        piece = min(left, 3600 - into)
        out.append((at, piece))
        at, left = at + timedelta(seconds=piece), left - piece
        if piece <= 0:
            break
    return out


def hours_of(turns: Sequence[Worked], weeks: float = 1.0) -> Hours:
    """Each weekday's hours: the share of it an agent worked in (two side by side count once
    between them up to the whole hour), and whether you typed. Over a month, the mean week, and
    an hour you typed in on half its weeks or more."""
    worked = [[0.0] * 24 for _ in range(7)]
    typed = [[0] * 24 for _ in range(7)]
    for turn in turns:
        if turn.yours:
            typed[turn.start.weekday()][turn.start.hour] += 1
        for at, seconds in _pieces(turn):
            worked[at.weekday()][at.hour] += seconds
    need = max(1.0, weeks / 2)
    return tuple(
        tuple(
            Hour(min(1.0, worked[day][hour] / (3600 * weeks)), typed[day][hour] >= need)
            for hour in range(24)
        )
        for day in range(7)
    )


def night_hours(turns: Sequence[Worked]) -> float:
    """Agent time in the night's hours, in hours."""
    seconds = sum(
        piece
        for turn in turns
        for at, piece in _pieces(turn)
        if at.hour >= NIGHT_FROM or at.hour < NIGHT_TO
    )
    return round(seconds / 3600, 2)


def side_by_side(turns: Sequence[Worked]) -> int:
    """The most sessions at work at one moment."""
    edges = sorted(
        (moment, step)
        for turn in turns
        if turn.seconds > 0
        for moment, step in ((turn.start, 1), (turn.worked_until, -1))
    )
    now = most = 0
    for _, step in edges:
        now += step
        most = max(most, now)
    return most


def hands_off(turns: Sequence[Worked]) -> timedelta:
    """The longest stretch agents kept at it, no pause over :data:`GAP`, with no prompt of yours
    in it."""
    best = timedelta(0)
    start: datetime | None = None
    end = datetime.min.replace(tzinfo=UTC)
    for turn in sorted(turns, key=lambda turn: turn.start):
        if start is None:
            start, end = turn.start, turn.worked_until
        elif turn.yours or turn.start - end > GAP:
            best = max(best, min(end, turn.start) - start)
            # yours beside others still at work: their stretch starts over from your prompt
            end = max(end, turn.worked_until) if end > turn.start else turn.worked_until
            start = turn.start
        else:
            end = max(end, turn.worked_until)
    return best if start is None else max(best, end - start)
