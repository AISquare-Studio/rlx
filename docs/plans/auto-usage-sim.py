"""OA10: weeks of a fleet on several Claude Code accounts, simulated in process.

The design note's evidence (docs/plans/auto-usage.md). No network, no store, no home:
rc's own pure pick (``balanced_pick``, ``seats_units``, ``fair_shares``) places each launch
and each hand-over for ``priority`` and ``reset-soonest``; the new rule is prototyped here
(:func:`auto_policy`), and the accounts' windows are figures this file keeps. Plans, resets
and demand come from the SHAPES fixture below, never from a real home.

Run from a fresh scratch dir, with a scratch home this file asserts before aisquare is
imported (about two minutes for the main table at 24 seeds)::

    RUN=$(mktemp -d /private/tmp/oa10.XXXXXX); mkdir -p "$RUN/home/.aisquare" "$RUN/home/.rlx"
    HOME="$RUN/home" AISQUARE_HOME="$RUN/home/.aisquare" RLX_HOME="$RUN/home/.rlx" \
      OA10_SEEDS=24 .venv/bin/python docs/plans/auto-usage-sim.py main

``OA10_DROP=1`` runs the lost-work model (a stall of over an hour loses that agent's work);
``appendix`` runs every variant the note's appendix names on its five shapes (slow).
"""

from __future__ import annotations

import math
import os
import pwd
import random
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

# --- SCRATCH-HOME ASSERT: before anything of aisquare is imported --------------------------
_REAL = pwd.getpwuid(os.getuid()).pw_dir
for _name in ("HOME", "AISQUARE_HOME", "RLX_HOME"):
    _value = os.environ.get(_name, "")
    assert _value.startswith("/private/tmp/oa10."), f"{_name}={_value!r}: not a scratch home"
    assert not _value.startswith(_REAL), f"{_name} is under the real home"

from aisquare.services.claude_accounts import (  # noqa: E402
    SESSION_EASE_FROM,
    Seat,
    balanced_pick,
    fair_shares,
    seats_units,
)

T0 = datetime(2026, 11, 30, tzinfo=UTC)  # a Monday, 00:00
DT = 1 / 6  # ten minutes, in hours
WEEK = 168.0
DAYS = int(os.environ.get("OA10_DAYS", "91"))  # 12 weeks measured after the first
MEASURE_FROM = 7 * 24.0  # the first week warms up
LINE = 85.0  # switch_at
WAIT_IF_WITHIN = 0.25  # wait_if_reset_within_minutes = 15
DROP = os.environ.get("OA10_DROP") == "1"  # a stall of over an hour loses the work
MAX_LIVE = 12  # the fleet's live agents at most; a launch past it waits its turn
PLAN_UNITS = {"max 20x": 4.0, "max 5x": 1.0, "pro": 0.2}


# --- the fixture: shapes of accounts and demand ---------------------------------------------
@dataclass(frozen=True)
class Plan:
    slot: int
    plan: str
    resets: float  # hours after Monday 00:00 the week resets, each week
    human: bool = False


@dataclass(frozen=True)
class Shape:
    name: str
    plans: tuple[Plan, ...]
    demand: float  # the week's work as a share of the accounts' weekly allowance
    session_share: float = 0.10  # one five-hour window's allowance, as a share of the week
    note: str = ""


OWNER = (
    Plan(1, "max 5x", 24 * 0 + 10, human=True),  # Mon 10:00, the person's own, rank 1
    Plan(2, "max 5x", 24 * 2 + 18),  # Wed 18:00
    Plan(3, "max 5x", 24 * 4 + 2),  # Fri 02:00
    Plan(4, "max 20x", 24 * 5 + 14),  # Sat 14:00
)
SHAPES = (
    Shape("owner-70", OWNER, 0.70, note="1x Max 20x + 3x Max 5x, staggered, 70% of allowance"),
    Shape("owner-95", OWNER, 0.95, note="the same, 95%"),
    Shape("owner-120", OWNER, 1.20, note="the same, 120%: more work than allowance"),
    Shape(
        "owner-95-s15",
        OWNER,
        0.95,
        session_share=0.15,
        note="owner-95 with a five-hour window of 15% of a week",
    ),
    Shape(
        "owner-95-s07",
        OWNER,
        0.95,
        session_share=0.07,
        note="owner-95 with a five-hour window of 7% of a week",
    ),
    Shape(
        "pair-95",
        (Plan(1, "max 5x", 10, human=True), Plan(2, "max 5x", 10 + 84)),
        0.95,
        note="2x Max 5x, resets 3.5 days apart",
    ),
    Shape(
        "same-day-95",
        (
            Plan(1, "max 20x", 24 * 3 + 9, human=True),
            Plan(2, "max 5x", 24 * 3 + 9),
            Plan(3, "max 5x", 24 * 3 + 9),
        ),
        0.95,
        note="20x + 2x 5x, every week resets at the same hour",
    ),
    Shape(
        "big-pro-80",
        (Plan(1, "max 20x", 24 * 1 + 8, human=True), Plan(2, "pro", 24 * 4 + 20)),
        0.80,
        note="Max 20x + Pro, staggered",
    ),
)


# --- the fleet's work --------------------------------------------------------------------------
@dataclass
class Job:
    start: float
    role: str  # manager | coder | low
    hours: float  # how long it runs at its own pace
    pace: float  # relative burn while it runs


def jobs_for(seed: int) -> list[Job]:
    """A month of launches: a manager each day 09:00-01:00, coders and checkers through the
    day (fewer at night, half at the weekend)."""
    rng = random.Random(seed)
    jobs: list[Job] = []
    for day in range(DAYS):
        jobs.append(Job(day * 24 + 9, "manager", 16.0, 0.6))
    steps = int(DAYS * 24 / DT)
    for step in range(steps):
        t = step * DT
        hod, dow = t % 24, int(t // 24) % 7
        lam = 2.2 * (1.0 if 9 <= hod < 23 else 0.15) * (0.5 if dow >= 5 else 1.0)
        for _ in range(_poisson(rng, lam * DT)):
            pace = math.exp(rng.gauss(0, 0.4))
            if rng.random() < 0.55:
                jobs.append(Job(t + rng.random() * DT, "coder", rng.uniform(1, 4), pace))
            else:
                jobs.append(Job(t + rng.random() * DT, "low", rng.uniform(0.25, 1.25), 0.7 * pace))
    jobs.sort(key=lambda job: job.start)
    return jobs


def _poisson(rng: random.Random, lam: float) -> int:
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


TIER = {"manager": "high", "coder": "normal", "low": "low"}


# --- the accounts and agents -------------------------------------------------------------------
@dataclass
class Account:
    slot: int
    units: float
    session_cap: float
    week_reset: float
    human: bool
    week_used: float = 0.0  # in units
    session_used: float = 0.0
    session_ends: float | None = None  # the open five-hour window's reset; None: none open

    def week_pct(self) -> float:
        return 100.0 * self.week_used / self.units

    def session_pct(self) -> float:
        return 100.0 * self.session_used / self.session_cap if self.session_ends else 0.0

    def headroom(self) -> float:
        return max(self.week_pct(), self.session_pct())


@dataclass
class Agent:
    tier: str
    rate: float  # units per hour while it runs
    work: float  # units it has left to spend
    slot: int
    parked_until: float | None = None
    moved_in_window: float = -1e9  # (c): when it was last moved


@dataclass
class Tally:
    week_lapsed: float = 0.0
    session_lapsed: float = 0.0
    session_hits: int = 0
    week_hits: int = 0
    handovers: int = 0
    moves: int = 0
    parked_hours: float = 0.0
    served: float = 0.0
    demand: float = 0.0
    human_blocked: float = 0.0
    queued_hours: float = 0.0
    agent_hours: dict[int, float] = field(default_factory=lambda: defaultdict(float))
    agent_max: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    agent_counts: dict[int, list[int]] = field(default_factory=lambda: defaultdict(list))
    low_room: dict[int, float] = field(default_factory=dict)  # week index -> lowest room
    picks: dict[str, int] = field(default_factory=lambda: defaultdict(int))


# --- the policies ------------------------------------------------------------------------------
def _at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def seats_for(
    accounts: list[Account], agents: list[Agent], now: float, exclude: int | None
) -> tuple[list[Seat], dict[int, float | None]]:
    live: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for agent in agents:
        live[agent.slot][agent.tier] += 1
    seats, session_resets = [], {}
    for account in accounts:
        if account.slot == exclude or account.headroom() >= LINE:
            continue
        seats.append(
            Seat(
                slot=account.slot,
                plan_units=account.units,
                week_used=account.week_pct(),
                week_resets_at=_at(account.week_reset),
                session_used=account.session_pct(),
                live=dict(live[account.slot]),  # type: ignore[arg-type]
                human=account.human,
                session_resets_at=(
                    _at(account.session_ends) if account.session_ends is not None else None
                ),
            )
        )
        session_resets[account.slot] = account.session_ends
    return seats, session_resets


def rc_policy(soonest: bool, *, auto: bool = False):
    def pick(seats, session_resets, tier, now):
        return balanced_pick(seats, tier, now=_at(now), soonest=soonest, auto=auto).slot

    return pick


def auto_policy(
    horizon: float = 48.0,
    *,
    sessions: bool = True,
    high: str = "auto",
    earliest: bool = False,
    stall_from: float = SESSION_EASE_FROM,
    boost: float = 0.0,
    pace: bool = False,
    pace_min: float = 5.0,
    session_pace: bool = False,
    seat_room: float | None = None,
    plan_from: float | None = None,
):
    """The prototype of the new rule (variants for the design note's appendix)."""

    def pick(seats, session_resets, tier, now):
        if tier == "high" and high == "runway":
            return balanced_pick(seats, tier, now=_at(now)).slot
        units = seats_units(seats)
        weights = dict(units)
        if boost:
            # a lapsing week's share grows by up to ``boost`` times (pile-up still bounded)
            for seat in seats:
                hours = (seat.week_resets_at - _at(now)).total_seconds() / 3600
                if hours <= horizon and units[seat.slot] > 0:
                    weights[seat.slot] = units[seat.slot] * (1 + boost * (1 - hours / horizon))
        shares = fair_shares(weights, sum(seat.agents for seat in seats) + 1)
        roomy = [seat for seat in seats if units[seat.slot] > 0] or list(seats)
        within = [seat for seat in roomy if seat.agents <= shares[seat.slot] + 1e-9] or roomy
        order = {seat.slot: index for index, seat in enumerate(seats)}

        def key(seat: Seat):
            stall = (seat.session_used or 0.0) >= stall_from
            ends_at = session_resets.get(seat.slot)
            if session_pace and ends_at is not None and not stall:
                # filling faster than it resets: at its pace so far it is full before then
                gone = 5.0 - (ends_at - now)
                stall = gone >= 0.5 and (seat.session_used or 0.0) > 100.0 * gone / 5.0
            week_in = (seat.week_resets_at - _at(now)).total_seconds() / 3600
            lapsing = week_in <= horizon and units[seat.slot] > 0
            if seat_room is not None:
                # soonest-first only where this agent fits its share: a seat too small for
                # one more (a Pro beside a Max 20x) is weighed by its score alone
                lapsing = lapsing and seat.agents + 1 <= shares[seat.slot] + seat_room + 1e-9
            if plan_from is not None:
                # soonest-first only for a plan big enough to take an agent: at least
                # ``plan_from`` of the biggest candidate's (a Pro beside a Max is not)
                biggest = max(other.plan_units for other in seats)
                lapsing = lapsing and seat.plan_units >= plan_from * biggest - 1e-9
            if pace:
                # under its own pace: at the rate its week has been spent so far, some of it
                # is left at the reset (a week begun under 6 h ago is not judged yet)
                gone = WEEK - week_in
                projected = 100.0 - seat.week_used * WEEK / gone if gone >= 6.0 else 0.0
                lapsing = lapsing and projected >= pace_min
            ends = session_resets.get(seat.slot)
            open_room = sessions and ends is not None and not stall
            session_in = (ends - now) if open_room else math.inf
            score = round(units[seat.slot] / (seat.load + 1), 9)
            if earliest:
                nxt = min(week_in if lapsing else math.inf, session_in)
                return (stall, nxt, -score, order[seat.slot])
            return (
                stall,
                not lapsing,
                week_in if lapsing else 0.0,
                session_in,
                -score,
                order[seat.slot],
            )

        return min(within, key=key).slot

    return pick


POLICIES = {
    "priority (rc)": rc_policy(False),
    "reset-soonest (rc)": rc_policy(True),
    # The rule the note proposes, as rlx ships it (``balanced_pick(..., auto=True)``): soonest
    # week first for every tier, among plans at least a quarter of the biggest candidate's; a
    # five-hour window past 60% used, or filling faster than it resets, last; then today's
    # score; then the order. ``C6`` below is the prototype it was measured as.
    "auto": rc_policy(False, auto=True),
}
VARIANTS = {
    "A1 the contract's start: 48 h horizon, then the open 5h window": auto_policy(48.0),
    "A2 24 h horizon": auto_policy(24.0),
    "A3 72 h horizon": auto_policy(72.0),
    "A4 A1 without the 5h-window rung": auto_policy(48.0, sessions=False),
    "A5 A1, session or week, whichever resets first": auto_policy(48.0, earliest=True),
    "A6 A1, the manager by runway (rc's high tier)": auto_policy(48.0, high="runway"),
    "A7 A1, a 5h window stalls from 40%": auto_policy(48.0, stall_from=40.0),
    "A8 A1, a lapsing week's fair share up to x2": auto_policy(48.0, boost=1.0),
    "B1 soonest week, no horizon, then the open 5h window": auto_policy(10_000.0),
    "B2 B1, lapsing only under its own pace": auto_policy(10_000.0, pace=True),
    "B3 B2 with a 72 h horizon": auto_policy(72.0, pace=True),
    "B4 B2, session or week, whichever resets first": auto_policy(
        10_000.0, pace=True, earliest=True
    ),
    "C1 B1, a 5h window filling faster than it resets stalls": auto_policy(
        10_000.0, session_pace=True
    ),
    "C2 C1 without the 5h-window rung": auto_policy(10_000.0, session_pace=True, sessions=False),
    "C3 C2, soonest only where the agent fits its share": auto_policy(
        10_000.0, session_pace=True, sessions=False, seat_room=0.0
    ),
    "C4 C3 with half an agent of slack": auto_policy(
        10_000.0, session_pace=True, sessions=False, seat_room=0.5
    ),
    "C5 C3 with three quarters of an agent of slack": auto_policy(
        10_000.0, session_pace=True, sessions=False, seat_room=0.75
    ),
    "C6 C2, soonest only for a plan at least a quarter of the biggest (auto's prototype)": (
        auto_policy(10_000.0, session_pace=True, sessions=False, plan_from=0.25)
    ),
}


# --- one run ---------------------------------------------------------------------------------
def run(shape: Shape, jobs: list[Job], policy, *, move: bool = False, seed: int = 0) -> Tally:
    accounts = [
        Account(
            slot=plan.slot,
            units=PLAN_UNITS[plan.plan],
            session_cap=PLAN_UNITS[plan.plan] * shape.session_share,
            week_reset=plan.resets,
            human=plan.human,
        )
        for plan in shape.plans
    ]
    by_slot = {account.slot: account for account in accounts}
    capacity = sum(account.units for account in accounts)
    # Each job's pace scaled so the month's work is ``demand`` of the allowance.
    work_hours = sum(job.hours * job.pace for job in jobs)
    human_hours = 5 * 9 * (DAYS / 7) * 0.8
    per_hour = shape.demand * capacity * DAYS / 7 / (work_hours + human_hours)
    tally = Tally()
    agents: list[Agent] = []
    pending = list(jobs)
    pending.reverse()
    queue: list[Job] = []
    turn = random.Random(seed * 7 + 1)
    steps = int(DAYS * 24 / DT)
    for step in range(steps):
        now = step * DT
        measured = now >= MEASURE_FROM
        # 1. resets
        for account in accounts:
            if account.session_ends is not None and account.session_ends <= now:
                if measured:
                    tally.session_lapsed += max(
                        0.0,
                        min(
                            account.session_cap - account.session_used,
                            account.units - account.week_used,
                        ),
                    )
                account.session_used, account.session_ends = 0.0, None
            if account.week_reset <= now:
                if measured:
                    tally.week_lapsed += account.units - account.week_used
                account.week_used = 0.0
                account.week_reset += WEEK
        for agent in agents:
            if agent.parked_until is not None and agent.parked_until <= now:
                agent.parked_until = None

        # 2. launches
        while pending and pending[-1].start <= now:
            queue.append(pending.pop())
        while queue and len(agents) < MAX_LIVE:
            job = queue.pop(0)
            tier = TIER[job.role]
            seats, session_resets = seats_for(accounts, agents, now, None)
            if seats:
                slot = policy(seats, session_resets, tier, now)
            else:  # every account over the line: a launch takes the least bad
                slot = min(accounts, key=lambda a: (a.headroom(), a.slot)).slot
            rate = job.pace * per_hour
            agents.append(Agent(tier, rate, rate * job.hours, slot))
            if measured:
                tally.demand += rate * job.hours
                tally.picks[tier] += 1

        # 3. (c) moving a running agent at a turn end, when asked to
        if move:
            for agent in agents:
                if agent.parked_until is not None or turn.random() > 0.5:
                    continue  # no turn end in this step
                if now - agent.moved_in_window < 5.0:
                    continue  # at most one move per agent per five hours
                here = by_slot[agent.slot]
                others = [a for a in agents if a is not agent]
                seats, session_resets = seats_for(accounts, others, now, None)
                if not seats:
                    continue
                target = policy(seats, session_resets, agent.tier, now)
                there = by_slot[target]
                # hysteresis: only toward a week that lapses at least a day sooner, with room
                gain = (here.week_reset - there.week_reset) >= 24 and (there.week_reset - now) <= 48
                if target != agent.slot and gain:
                    agent.slot = target
                    agent.moved_in_window = now
                    agent.work += agent.rate * 0.1  # the cold start: its context read afresh
                    if measured:
                        tally.moves += 1

        # 4. burn
        hod, dow = now % 24, int(now // 24) % 7
        human_on = 10 <= hod < 19 and dow < 5
        for account in accounts:
            want: list[tuple[Agent | None, float]] = []
            if account.human and human_on:
                want.append((None, 0.8 * per_hour * DT))
            for agent in agents:
                if agent.slot == account.slot and agent.parked_until is None:
                    want.append((agent, min(agent.work, agent.rate * DT)))
            total = sum(amount for _, amount in want)
            if total <= 0:
                continue
            if account.session_ends is None:
                account.session_ends = now + 5.0
            room = min(
                account.session_cap - account.session_used, account.units - account.week_used
            )
            share = 1.0 if total <= room else max(0.0, room) / total
            spent = total * share
            account.session_used += spent
            account.week_used += spent
            for agent, amount in want:
                if agent is not None:
                    agent.work -= amount * share
                    if measured:
                        tally.served += amount * share
                elif share < 1 and measured:
                    tally.human_blocked += DT * (1 - share)
            if share < 1:  # the account hit a limit: each agent on it, at its turn end
                session = (account.session_cap - account.session_used) <= (
                    account.units - account.week_used
                ) + 1e-12
                resets = account.session_ends if session else account.week_reset
                for agent, _ in want:
                    if agent is None:
                        continue
                    if measured:
                        if session:
                            tally.session_hits += 1
                        else:
                            tally.week_hits += 1
                    assert resets is not None
                    if resets - now <= WAIT_IF_WITHIN:
                        agent.parked_until = resets
                        continue
                    others = [a for a in agents if a is not agent]
                    seats, session_resets = seats_for(accounts, others, now, account.slot)
                    target = policy(seats, session_resets, agent.tier, now) if seats else None
                    if target is None:
                        agent.parked_until = resets
                        if DROP and resets - now > 1.0:
                            agent.work = 0.0  # given up: the work is not done this week
                    else:
                        agent.slot = target
                        agent.work += agent.rate * 0.1
                        if measured:
                            tally.handovers += 1

        # 5. the tally and the agents that finished
        if measured:
            tally.queued_hours += len(queue) * DT
            counts: dict[int, int] = defaultdict(int)
            for agent in agents:
                counts[agent.slot] += 1
                if agent.parked_until is not None:
                    tally.parked_hours += DT
            for slot in by_slot:
                tally.agent_hours[slot] += counts[slot] * DT
                tally.agent_max[slot] = max(tally.agent_max[slot], counts[slot])
                tally.agent_counts[slot].append(counts[slot])
            # the room a launch could still take: each account under the line, what its week
            # has left (the person's 20% kept), as a share of every account's allowance
            room = sum(
                max(0.0, a.units - a.week_used - (0.2 * a.units if a.human else 0.0))
                for a in accounts
                if a.headroom() < LINE
            )
            week_index = int((now - MEASURE_FROM) // WEEK)
            tally.low_room[week_index] = min(tally.low_room.get(week_index, math.inf), room)
        agents = [agent for agent in agents if agent.work > 1e-9]
    return tally


def _p95(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[int(0.95 * (len(ordered) - 1))] if ordered else 0


# --- the report ------------------------------------------------------------------------------
def report(shapes, policies, seeds, *, move_rows: bool = False) -> None:
    for shape in shapes:
        capacity = sum(PLAN_UNITS[p.plan] for p in shape.plans)
        weeks = (DAYS * 24 - MEASURE_FROM) / WEEK
        print(f"\n### {shape.name}: {shape.note}\n")
        print(
            "| rule | week lapsed (% of allowance) | 5h lapsed (units/wk) | 5h limit hits/wk "
            "| week limit hits/wk | hand-overs/wk | moves/wk | parked agent-h/wk "
            "| queued launch-h/wk "
            "| used (% of allowance) | room at the week's low (% of allowance) "
            "| person blocked h/wk "
            "| agents per account, mean (p95) |"
        )
        print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
        jobs = {seed: jobs_for(seed) for seed in seeds}
        base: dict[int, Tally] = {}
        rows = list(policies.items())
        if move_rows:
            rows.append(("auto + (c) moves", ("move", policies["auto"])))
        for name, policy in rows:
            tallies = []
            for seed in seeds:
                if isinstance(policy, tuple):
                    tallies.append(run(shape, jobs[seed], policy[1], move=True, seed=seed))
                else:
                    tallies.append(run(shape, jobs[seed], policy, seed=seed))
            if name == "priority (rc)":
                base = dict(zip(seeds, tallies, strict=True))
            n = len(tallies)

            def mean(get, tallies=tallies, n=n):
                return sum(get(t) for t in tallies) / n

            lapsed = mean(lambda t: t.week_lapsed) / (capacity * weeks) * 100
            hours = DAYS * 24 - MEASURE_FROM
            per = ", ".join(
                f"{p.slot}: {mean(lambda t, s=p.slot: t.agent_hours[s]) / hours:.1f} "
                f"({_p95([c for t in tallies for c in t.agent_counts[p.slot]])})"
                for p in shape.plans
            )
            used = mean(lambda t: t.served) / (capacity * weeks) * 100
            low = mean(lambda t: sum(t.low_room.values()) / len(t.low_room)) / capacity * 100
            better = ""
            if base and name != "priority (rc)":
                less = sum(
                    1
                    for seed, t in zip(seeds, tallies, strict=True)
                    if t.week_lapsed < base[seed].week_lapsed - 1e-9
                )
                more = sum(
                    1
                    for seed, t in zip(seeds, tallies, strict=True)
                    if t.week_lapsed > base[seed].week_lapsed + 1e-9
                )
                better = f" ({less}↓ {more}↑)"
            print(
                f"| {name} | {lapsed:.1f}{better} | {mean(lambda t: t.session_lapsed) / weeks:.2f} "
                f"| {mean(lambda t: t.session_hits) / weeks:.1f} "
                f"| {mean(lambda t: t.week_hits) / weeks:.1f} "
                f"| {mean(lambda t: t.handovers) / weeks:.1f} "
                f"| {mean(lambda t: t.moves) / weeks:.1f} "
                f"| {mean(lambda t: t.parked_hours) / weeks:.1f} "
                f"| {mean(lambda t: t.queued_hours) / weeks:.1f} | {used:.1f} | {low:.1f} "
                f"| {mean(lambda t: t.human_blocked) / weeks:.2f} "
                f"| {per} |"
            )
        sys.stdout.flush()


if __name__ == "__main__":
    which = sys.argv[1] if len(sys.argv) > 1 else "main"
    seeds = list(range(int(os.environ.get("OA10_SEEDS", "24"))))
    if which == "main":
        report(SHAPES, POLICIES, seeds, move_rows=True)
    elif which == "appendix":
        names = ("owner-70", "owner-95", "pair-95", "same-day-95", "big-pro-80")
        report([s for s in SHAPES if s.name in names], {**POLICIES, **VARIANTS}, seeds)
    else:
        raise SystemExit(f"unknown table {which!r}: main or appendix")
