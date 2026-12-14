"""What a week, or a month, of your agents' work came to: the figures behind *Your week*.

Measured by ``services.outcomes`` from the turns, tasks and transcripts this machine recorded, the
same rows and rules ``outcomes`` reports, so the two never disagree: what merged, what got done,
the hours it took, each against the period before to the same point. Beside those, from the same
turns:

- **the hours** (:attr:`Highlight.hours`): 7 days by 24 hours, how many agents were at work in
  each, and whether you typed in it: the lights on the card's water;
- **while you typed nothing** (:attr:`Highlight.unattended_hours`): the agent time in the clock
  hours you sent no prompt in;
- **the night**: agent time between :data:`NIGHT_FROM` and :data:`NIGHT_TO`, local;
- **hands off**: the longest stretch agents kept at it (no gap over :data:`GAP`) between two
  prompts of yours. An approval is not recorded as a prompt, so it is "without a prompt from you";
- **records and firsts** (:attr:`Highlight.notes`): said only when they are so.

What got done is listed by project with its tasks' titles (:attr:`Highlight.done`): for the
person's own screen, and for nothing that leaves it but a copy they ask for. The card and the post
take none of it.

Times are local. A month is a calendar month; its 7 days are its weekdays, each hour averaged over
the weeks it had. Read off the UI thread: it reads transcripts and git.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Literal

from aisquare.core import paths, prompt_origin
from aisquare.core.store import MAX_OPEN_TURN, ContextStore, store_session
from aisquare.models import OutcomeRepo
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

    agents: float = 0.0
    """How many agents were at work in it, on average: 2 for the whole hour, or 4 for half."""
    typed: bool = False
    """You prompted an agent in it."""


Hours = tuple[tuple[Hour, ...], ...]
NO_HOURS: Hours = tuple(tuple(Hour() for _ in range(24)) for _ in range(7))


@dataclass(frozen=True)
class Before:
    """The period before, to the same point when this one is in progress."""

    agent_hours: float = 0.0
    tasks_done: int = 0
    prs_merged: int | None = None


@dataclass(frozen=True)
class Done:
    """What got done in one project: for the person's own screen alone."""

    name: str
    tasks: tuple[str, ...] = ()
    """Its finished tasks' titles, the newest first."""
    prs_merged: int | None = None


WEEKS_READ = 26
"""How many weeks back a record is looked for."""
WEEKS_FOR_RECORD = 3
"""How many weeks with work in them a record needs before it."""
RECORD_HOURS = 10.0
"""The least agent-hours a week's record is worth saying."""
ROUND_HOURS = (100, 250, 500, 1000, 2500, 5000, 10000)
"""The round numbers of agent-hours in all that are worth saying, each once."""

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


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
    unattended_hours: float = 0.0
    """Agent time in the clock hours you sent no prompt in."""
    busiest_day: tuple[str, float] | None = None
    """The day with the most agent time and its hours, when there were two days or more."""
    before: Before | None = None
    """``None`` when nothing was recorded then."""
    notes: tuple[str, ...] = ()
    """The records and firsts of the period, each a sentence."""
    done: tuple[Done, ...] = ()
    roles: tuple[tuple[str, int], ...] = ()
    """The agents started in it, by rlx's own role names, the most first; a role you made up
    is counted as ``other``."""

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
    earlier, _ = window(period, now=now, tz=tz, back=back + 1)
    this = outcomes.Window(since, min(end, now))
    last = outcomes.Window(
        earlier, min(since, earlier + (this.until - since)) if now < end else since
    )
    read = outcomes._read_week(store, this, last, now, use_gh)
    totals, effort, direction = outcomes._measure_window(read, this, "this")
    then, then_effort, _ = outcomes._measure_window(read, last, "last")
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
    own = str(paths.your_week_dir())
    repos = [repo for repo in totals.repos if repo.key != own]
    anything_before = then_effort.agent_hours >= 0.05 or then.tasks_done or then.prs_merged
    stretch = hands_off(turns)
    days = days_worked(turns)
    best = max(days, key=lambda day: days[day], default=None)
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
        hands_off=stretch,
        hours=hours_of(turns, weeks),
        projects=tuple(repo.name for repo in repos),
        unattended_hours=unattended_hours(turns),
        busiest_day=(DAYS[best.weekday()], days[best])
        if best is not None and len(days) > 1
        else None,
        before=Before(then_effort.agent_hours, then.tasks_done, then.prs_merged)
        if anything_before
        else None,
        notes=notes_of(store, period, this, effort.agent_hours, stretch, now, tz),
        done=_done_by_project(store, read, this, repos),
        roles=_roles(store, this),
    )


def _done_by_project(
    store: ContextStore, read: outcomes._Read, this: outcomes.Window, repos: Sequence[OutcomeRepo]
) -> tuple[Done, ...]:
    """What got done, project by project, each task once, by its title."""
    titles: dict[str, list[str]] = {}
    seen: set[str] = set()
    for event in sorted(read.tasks, key=lambda event: event.created_at, reverse=True):
        if event.kind != "task_done" or event.task_id is None or not this.holds(event.created_at):
            continue
        if event.task_id in seen:
            continue
        seen.add(event.task_id)
        task = store.get_task(event.task_id)
        if task is not None:
            key = read.identify(event.project_id).removeprefix("remote:")
            titles.setdefault(key, []).append(" ".join(task.title.split()))
    return tuple(
        Done(repo.name, tuple(titles.get(repo.key, ())), repo.prs_merged)
        for repo in repos
        if titles.get(repo.key) or repo.prs_merged
    )


def _roles(store: ContextStore, this: outcomes.Window) -> tuple[tuple[str, int], ...]:
    """The agents started in the period, by role."""
    counted: Counter[str] = Counter()
    for project in store.list_projects(all=True):
        if project.root == paths.your_week_dir():
            continue
        for row in store.fleet_agents(project.id):
            if this.holds(row.created_at):
                known = row.role in usage_stats.FLEET_ROLES
                counted[row.role if known else "other"] += 1
    return tuple(counted.most_common())


# --- records and firsts --------------------------------------------------------------------


def turns_on_record(store: ContextStore, until: datetime) -> list[Worked]:
    """Every closed turn before ``until``, oldest first, in UTC: the rows alone, no transcript."""
    first = store.first_event_at()
    since = until - timedelta(days=7 * WEEKS_READ)
    if first is not None:
        since = min(since, first if first.tzinfo else first.replace(tzinfo=UTC))
    human = f"{prompt_origin.HUMAN}:"
    return [
        Worked(
            row.session_id or "",
            row.started_at,
            min(row.ended_at - row.started_at, MAX_OPEN_TURN).total_seconds(),
            (row.origin or "").startswith(human),
        )
        for row in store.outcome_turns(since, until)
        if row.ended_at is not None and row.ended_at > row.started_at
    ]


def hours_between(turns: Sequence[Worked], since: datetime, until: datetime) -> float:
    return sum(turn.seconds for turn in turns if since <= turn.start < until) / 3600


def notes_of(
    store: ContextStore,
    period: Period,
    this: outcomes.Window,
    hours: float,
    stretch: timedelta,
    now: datetime,
    tz: tzinfo | None,
) -> tuple[str, ...]:
    """The period's records and firsts, each true of everything on record before it."""
    turns = turns_on_record(store, this.until)
    said: list[str] = []
    before = hours_between(turns, datetime.min.replace(tzinfo=UTC), this.since)
    total = before + hours_between(turns, this.since, this.until)
    passed = [number for number in ROUND_HOURS if before < number <= total]
    if passed:
        said.append(f"Your agents passed {passed[-1]:,} hours of work in all.")
    if period == "week":
        said += _week_notes(turns, this, hours, stretch, now, tz)
    return tuple(said)


def _week_notes(
    turns: Sequence[Worked],
    this: outcomes.Window,
    hours: float,
    stretch: timedelta,
    now: datetime,
    tz: tzinfo | None,
) -> list[str]:
    weeks = [window("week", now=now, tz=tz, back=back) for back in range(WEEKS_READ)]
    earlier = [
        [turn for turn in turns if since <= turn.start < until]
        for since, until in weeks
        if until <= this.since
    ]
    worked = [week for week in earlier if week]
    if not worked and hours >= RECORD_HOURS:
        return ["Your agents' first full week on record."]
    if len(worked) < WEEKS_FOR_RECORD:
        return []
    said = []
    if hours >= RECORD_HOURS and hours > max(
        sum(turn.seconds for turn in week) / 3600 for week in worked
    ):
        said.append("Your agents' biggest week on record.")
    if stretch >= timedelta(hours=2) and stretch > max(hands_off(week) for week in worked):
        said.append("Their longest stretch on record with no prompt from you.")
    return said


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
    """Each weekday's hours: how many agents were at work in it on average, and whether you typed.
    Over a month, the mean week, and an hour you typed in on half its weeks or more. Over a week
    they add up to its agent-hours."""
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
            Hour(worked[day][hour] / (3600 * weeks), typed[day][hour] >= need) for hour in range(24)
        )
        for day in range(7)
    )


def days_worked(turns: Sequence[Worked]) -> dict[date, float]:
    """Agent hours by local day."""
    days: dict[date, float] = {}
    for turn in turns:
        for at, seconds in _pieces(turn):
            days[at.date()] = days.get(at.date(), 0.0) + seconds / 3600
    return days


def unattended_hours(turns: Sequence[Worked]) -> float:
    """Agent time in the clock hours you sent no prompt in."""
    typed = {(turn.start.date(), turn.start.hour) for turn in turns if turn.yours}
    seconds = sum(
        piece for turn in turns for at, piece in _pieces(turn) if (at.date(), at.hour) not in typed
    )
    return round(seconds / 3600, 2)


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
