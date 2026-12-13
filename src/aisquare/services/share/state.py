"""When rlx may offer the share card, and what an answer does to the next offer.

**A milestone, never a weekday** (:func:`milestone`). Only a moment with something true to say:

- a **record**: the most agent-hours of any week on record, with :data:`WEEKS_FOR_RECORD` before
  it to beat and :data:`RECORD_HOURS` at least;
- a **round number** of agent-hours in all (:data:`ROUND_HOURS`), once each;
- the **first full week**: the week just over, with :data:`RECORD_HOURS` of agent work and at
  most the part of one before it, once ever;
- a **month** just over, in its successor's first :data:`MONTH_DAYS` days, with
  :data:`MONTH_HOURS` of agent work in it.

The week's highlight itself is always a click away in the app; it is only never announced.

**Rarely** (:func:`why_not`): at most once in :data:`REST`, never within :data:`STAR_GAP` of the
star's ask, nor in the same run. *Not now* rests it :data:`REST`, twice in a row
:data:`LONG_REST`, and after the third rlx does not offer it again; no answer rests it once, and
counts for nothing. *Don't ask again* is the
setting itself, off (``[ui] ask_to_share``, App settings). A share, once made, starts the count
afresh.

Never a need (RELAX): no bell, no needs-you mark, no phone push. Not while something needs the
person, a dialog is open, silence mode or power saver is on, nor in the first minutes of a run. What
is kept is ``share.json`` in the share folder, on this machine alone: whether you shared is
nobody's business, and nothing is told of it.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any, Literal

from aisquare.core import atomic, paths
from aisquare.core.store import MAX_OPEN_TURN, ContextStore, store_session
from aisquare.services import star
from aisquare.services.share.highlight import MONTHS, Period, window

STATE_NAME = "share.json"

REST = timedelta(days=30)
"""The least between two offers, and what one *Not now* rests it."""

LONG_REST = timedelta(days=180)
"""What a second *Not now* in a row rests it."""

NOT_NOWS = 3
"""*Not now* this many times in a row: rlx does not offer it again."""

STAR_GAP = timedelta(days=7)
"""The least between the star's ask and this one."""

START_WAIT = timedelta(minutes=2)
"""How long after the app opens it may be offered."""

FIRST_ASK_AFTER = timedelta(days=7)
"""How long after rlx first saw this home it may be offered at all."""

LOOK_EVERY = timedelta(hours=6)
"""How often a good moment looks for a milestone, at most: the look reads every turn's times."""

WEEKS_FOR_RECORD = 3
RECORD_HOURS = 10.0
MONTH_HOURS = 20.0
MONTH_DAYS = 5
ROUND_HOURS = (100, 250, 500, 1000, 2500, 5000, 10000)
WEEKS_READ = 26
"""How many weeks back a record is looked for."""

ASK_SECONDS = 45.0
"""How long the offer stays, its time stopped while the pointer is over it."""

Kind = Literal["record", "round", "month", "first"]


@dataclass(frozen=True)
class Milestone:
    """Something true worth a card."""

    kind: Kind
    key: str
    """What names it in ``share.json``, so it is offered once: ``record:2026-W50``."""
    headline: str
    period: Period = "week"
    back: int = 0
    """Which period its card shows: the one this many before the current."""


@dataclass
class ShareState:
    """What ``share.json`` keeps. Times are aware and in UTC."""

    asked: list[str] = field(default_factory=list)
    """The milestones offered already (:attr:`Milestone.key`)."""
    last_ask_at: datetime | None = None
    not_nows: int = 0
    """*Not now*, in a row."""
    rest_until: datetime | None = None
    looked_at: datetime | None = None
    last_shared_at: datetime | None = None
    answer: str = ""
    """Your last line, offered again."""


_TIMES = ("last_ask_at", "rest_until", "looked_at", "last_shared_at")
_KEPT = 60
"""How many milestones' keys are kept."""

_LOCK = threading.RLock()


def _share_now() -> datetime:
    return datetime.now(UTC)


_now: Callable[[], datetime] = _share_now
"""The clock, aware and in UTC. Tests replace it."""


def state_path() -> Path:
    return paths.share_dir() / STATE_NAME


def _state_from(data: Mapping[str, Any]) -> ShareState:
    """``data`` as a state, each field on its own: one of the wrong shape is the default."""
    state = ShareState()
    for name in _TIMES:
        setattr(state, name, star._moment_of(data.get(name)))
    asked = data.get("asked")
    if isinstance(asked, list):
        state.asked = [key for key in asked if isinstance(key, str)][-_KEPT:]
    not_nows = data.get("not_nows")
    if isinstance(not_nows, int) and not isinstance(not_nows, bool) and not_nows >= 0:
        state.not_nows = not_nows
    answer = data.get("answer")
    if isinstance(answer, str):
        state.answer = answer
    return state


def load_state(path: Path | None = None) -> ShareState:
    """What ``share.json`` holds; a fresh state when it is missing or cannot be read."""
    target = state_path() if path is None else path
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ShareState()
    return _state_from(data) if isinstance(data, dict) else ShareState()


def save_state(state: ShareState, path: Path | None = None) -> bool:
    """Write ``state`` whole; ``False`` when it could not be, which fails nothing else."""
    out = {
        item.name: value.isoformat() if isinstance(value := getattr(state, item.name), datetime)
        else value
        for item in fields(state)
    }  # fmt: skip
    try:
        target = state_path() if path is None else path
        paths.ensure_home()
        target.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(out, indent=2, sort_keys=True) + "\n"
        atomic.write_replacing(target, body, durable=False)
    except Exception:  # a home that cannot be written: the next offer reads what is there
        return False
    return True


# --- the milestones -------------------------------------------------------------------------


def _hours_between(
    turns: Sequence[tuple[datetime, float]], since: datetime, until: datetime
) -> float:
    return sum(hours for at, hours in turns if since <= at < until)


def _turn_hours(store: ContextStore, now: datetime) -> list[tuple[datetime, float]]:
    """Every closed turn's start and length, in hours: the rows alone, no transcript read."""
    first = store.first_event_at()
    since = now - timedelta(days=7 * WEEKS_READ) if first is None else first
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    since = min(since, now - timedelta(days=7 * WEEKS_READ))
    return [
        (row.started_at, min(row.ended_at - row.started_at, MAX_OPEN_TURN).total_seconds() / 3600)
        for row in store.outcome_turns(since, now)
        if row.ended_at is not None and row.ended_at > row.started_at
    ]


def milestone(
    *,
    now: datetime | None = None,
    tz: tzinfo | None = None,
    store: ContextStore | None = None,
    asked: Sequence[str] = (),
) -> Milestone | None:
    """The milestone of now not offered yet (``asked``), the month's first; ``None`` when there
    is none. Reads the store alone, off the UI thread."""
    when = now or _now()
    if store is not None:
        turns = _turn_hours(store, when)
    else:
        with store_session() as owned:
            turns = _turn_hours(owned, when)
    looks = (
        _month_over(turns, when, tz),
        _round(turns, asked),
        _record(turns, when, tz),
        _first_week(turns, when, tz),
    )
    for found in looks:
        if found is not None and found.key not in asked:
            return found
    return None


def _month_over(
    turns: Sequence[tuple[datetime, float]], now: datetime, tz: tzinfo | None
) -> Milestone | None:
    start, _ = window("month", now=now, tz=tz)
    if now - start >= timedelta(days=MONTH_DAYS):
        return None
    since, until = window("month", now=now, tz=tz, back=1)
    hours = _hours_between(turns, since, until)
    if hours < MONTH_HOURS:
        return None
    name = MONTHS[since.month - 1]
    return Milestone(
        "month", f"month:{since.year}-{since.month:02d}",
        f"{name} is over: your agents worked {int(hours):,} hours.", "month", 1,
    )  # fmt: skip


def _round(turns: Sequence[tuple[datetime, float]], asked: Sequence[str]) -> Milestone | None:
    """The highest round number passed, unless it or a higher one was offered."""
    total = sum(hours for _, hours in turns)
    passed = [number for number in ROUND_HOURS if total >= number]
    offered = [int(key.partition(":")[2]) for key in asked if key.startswith("round:")]
    if not passed or (offered and max(offered) >= passed[-1]):
        return None
    return Milestone(
        "round", f"round:{passed[-1]}", f"Your agents have worked {passed[-1]:,} hours for you."
    )


def _first_week(
    turns: Sequence[tuple[datetime, float]], now: datetime, tz: tzinfo | None
) -> Milestone | None:
    since, until = window("week", now=now, tz=tz, back=1)
    hours = _hours_between(turns, since, until)
    earlier = {window("week", now=at, tz=tz)[0] for at, _ in turns if at < since}
    before = _hours_between(turns, datetime.min.replace(tzinfo=UTC), since)
    if hours < RECORD_HOURS or len(earlier) > 1 or before >= RECORD_HOURS:
        return None
    return Milestone(
        "first", "first", f"Your first full week: your agents worked {int(hours):,} hours.", back=1
    )


def _record(
    turns: Sequence[tuple[datetime, float]], now: datetime, tz: tzinfo | None
) -> Milestone | None:
    """This week's hours, or in the week's first days last week's, above every week before."""
    weeks = [window("week", now=now, tz=tz, back=back) for back in range(WEEKS_READ)]
    hours = [_hours_between(turns, since, until) for since, until in weeks]
    for back in (0, 1):
        before = [value for value in hours[back + 1 :] if value > 0]
        if back == 1 and now - weeks[0][0] >= timedelta(days=3):
            break
        if (
            len(before) >= WEEKS_FOR_RECORD
            and hours[back] >= RECORD_HOURS
            and hours[back] > max(before)
        ):
            year, number, _ = weeks[back][0].isocalendar()
            return Milestone(
                "record", f"record:{year}-W{number:02d}",
                f"Your agents' biggest week yet: {int(hours[back]):,} hours.", "week", back,
            )  # fmt: skip
    return None


# --- when it may be offered ------------------------------------------------------------------


@dataclass(frozen=True)
class AppMoment:
    """What the app knows at a good moment that ``share.json`` does not."""

    asked_this_run: bool = False
    needs_you: bool = False
    dialog_open: bool = False
    power_saver: bool = False
    since_start: timedelta = timedelta(0)


def why_not(
    state: ShareState,
    starred: star.StarState,
    *,
    setting_on: bool,
    silenced: bool,
    moment: AppMoment,
    terminal: str | None = None,
) -> list[str]:
    """Why rlx may not offer the card now, as a person reads it; empty when it may."""
    now = _now()
    said: list[str] = []
    if not setting_on:
        said.append("turned off in App settings")
    if terminal is not None:
        said.append(terminal)
    if state.not_nows >= NOT_NOWS:
        said.append(f"answered Not now {NOT_NOWS} times in a row: rlx does not offer it again")
    if state.rest_until is not None and now < state.rest_until:
        said.append(f"resting until {state.rest_until.astimezone():%Y-%m-%d}")
    if starred.first_seen is None or now < starred.first_seen + FIRST_ASK_AFTER:
        said.append("rlx was first used here less than a week ago")
    if starred.last_ask_at is not None and now < starred.last_ask_at + STAR_GAP:
        said.append("rlx asked for a star less than a week ago")
    if silenced:
        said.append("silence mode is on")
    if moment.power_saver:
        said.append("power saver is on")
    if moment.asked_this_run:
        said.append("already asked since rlx opened")
    if moment.needs_you:
        said.append("something needs you")
    if moment.dialog_open:
        said.append("a dialog is open")
    if moment.since_start < START_WAIT:
        said.append("rlx opened less than 2 minutes ago")
    return said


def look_due(state: ShareState) -> bool:
    """Whether a good moment may look for a milestone again (:data:`LOOK_EVERY`)."""
    return state.looked_at is None or _now() - state.looked_at >= LOOK_EVERY


def look(tz: tzinfo | None = None) -> Milestone | None:
    """Look for a milestone, at most once each :data:`LOOK_EVERY`, off the UI thread. Never
    raises."""
    try:
        with _LOCK:
            state = load_state()
            if not look_due(state):
                return None
            state.looked_at = _now()
            save_state(state)
        return milestone(tz=tz, asked=state.asked)
    except Exception:
        return None


# --- the answers ------------------------------------------------------------------------------


def _change(change: Callable[[ShareState], None]) -> None:
    with contextlib.suppress(Exception), _LOCK:
        state = load_state()
        change(state)
        save_state(state)


def record_ask(found: Milestone) -> None:
    """An offer showed: its milestone is spent, and the rest starts, whatever the answer."""

    def change(state: ShareState) -> None:
        state.asked = [*[key for key in state.asked if key != found.key], found.key][-_KEPT:]
        state.last_ask_at = _now()
        state.rest_until = _now() + REST

    _change(change)


def not_now() -> None:
    """*Not now*: the next rest is longer, and the third the last. An offer no one answered is
    none of these: :func:`record_ask` has rested it already, and nobody may have been there."""

    def change(state: ShareState) -> None:
        state.not_nows += 1
        state.rest_until = _now() + (REST if state.not_nows == 1 else LONG_REST)

    _change(change)


def opened() -> None:
    """The card was opened from the offer: *Not now* starts over."""
    _change(lambda state: setattr(state, "not_nows", 0))


def shared(answer: str = "") -> None:
    """A composer was opened, or the words or the picture taken. Kept here and nowhere else."""

    def change(state: ShareState) -> None:
        state.not_nows = 0
        state.last_shared_at = _now()
        state.answer = answer.strip() or state.answer

    _change(change)
