"""OA10 — each account's place in automatic usage management's order, as the Accounts page
numbers its rows (``services.claude_accounts.auto_places``), and the owner's rule in full.

The place says what a launch does, so it is held to the pick itself: over many shapes of
accounts, number 1 is the account ``headroom_decision`` takes, and taking that one out makes
number 2 the next. The rule (the owner's, 2026-12-23): the accounts fill to the line in the
order, then, with every one past it, one by one towards 100%, the one with the most left first.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core.agent_adapters import claude_provider
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_MINUTES,
    SESSION_WINDOW,
    WEEK_MINUTES,
    WEEK_WINDOW,
    ClaudeAccount,
    ClaudeAccountStatus,
    ClaudeUsage,
    UsageCause,
    UsageSpend,
    UsageWindow,
)
from aisquare.services import claude_accounts as service
from aisquare.services import settings as settings_service
from aisquare.services.claude_accounts import AccountKey, AutoPlace, LimitMark, account_key

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
LINE = 85
KIMI = 9
"""The slot these tests hold to be provider-backed (``claude_provider.is_provided``)."""


def _in(hours: float) -> datetime:
    return NOW + timedelta(hours=hours)


def _status(
    slot: int, plan: str = "max 5x", *, disabled: bool = False, signed_in: bool = True
) -> ClaudeAccountStatus:
    account = ClaudeAccount(
        slot=slot,
        config_dir=Path(f"accounts/{slot}"),
        managed=True,
        position=slot,
        disabled=disabled,
    )
    return ClaudeAccountStatus(
        account=account, label=f"account {slot}", signed_in=signed_in, subscription=plan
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
        fetched_at=NOW,
    )


def _month(session: float, month: float, days: float) -> ClaudeUsage:
    """A Kimi Code plan's reading: five hours and a month, no week."""
    return ClaudeUsage(
        available=True,
        windows=(
            UsageWindow(
                name=SESSION_WINDOW,
                minutes=SESSION_MINUTES,
                used_percent=session,
                resets_at=_in(3),
            ),
            UsageWindow(
                name=MONTH_WINDOW,
                minutes=30 * 24 * 60,
                used_percent=month,
                resets_at=_in(24 * days),
            ),
        ),
        fetched_at=NOW,
    )


PER_TOKEN = ClaudeUsage(
    available=True, spend=UsageSpend(today_usd=1.0, month_usd=9.0, basis="list"), fetched_at=NOW
)
NO_FIGURES = ClaudeUsage(available=False, cause=UsageCause.not_reported, fetched_at=NOW)
UNREAD = ClaudeUsage(available=False, reason="scripted")


@pytest.fixture(autouse=True)
def alone(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tick on, slot :data:`KIMI` provider-backed and opted in, no login file read."""
    settings_service.set_auto_usage(True)
    monkeypatch.setattr(service, "_now", lambda: NOW)
    monkeypatch.setattr(claude_provider, "is_provided", lambda account: account.slot == KIMI)
    monkeypatch.setattr(core, "auto_selectable", lambda account: True)
    monkeypatch.setattr(service, "refused_keys", dict)
    monkeypatch.setattr(service, "limit_marks", lambda now=None: {})
    monkeypatch.setattr(
        service, "signed_in_keys", lambda accounts, now=None: {account_key(a) for a in accounts}
    )


def _places(
    statuses: Sequence[ClaudeAccountStatus], readings: dict[int, ClaudeUsage]
) -> dict[int, AutoPlace]:
    keyed = {
        account_key(s.account): readings[s.account.slot]
        for s in statuses
        if s.account.slot in readings
    }
    found = service.read_auto_usage(statuses, keyed, now=NOW)
    return {slot: place for (_agent, slot), place in found.places.items()}


def _order(places: dict[int, AutoPlace]) -> list[int]:
    numbered = [(at.place, slot) for slot, at in places.items() if at.place is not None]
    assert [number for number, _slot in sorted(numbered)] == list(range(1, len(numbered) + 1))
    return [slot for _number, slot in sorted(numbered)]


def test_the_rows_are_numbered_by_the_week_that_resets_soonest() -> None:
    """One whose five hours are nearly used after those with room, one with no reset known
    after those with one, a Pro beside a Max 20x after it: the order's own rules."""
    statuses = [_status(2, "max 20x"), _status(3), _status(4), _status(5), _status(6, "pro")]
    readings = {
        2: _reading(40.0, 100),
        3: _reading(10.0, 60),
        4: _reading(10.0, 5, session=70.0),
        5: _reading(10.0, None),
        6: _reading(0.0, 1),
    }
    assert _order(_places(statuses, readings)) == [3, 2, 5, 6, 4]


def test_an_account_not_used_now_has_no_place_and_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    mark = LimitMark(slot=6, window="weekly", until=_in(30), at=_in(-1))
    monkeypatch.setattr(service, "limit_marks", lambda now=None: {("claude-code", 6): [mark]})
    statuses = [
        _status(2),
        _status(3, disabled=True),
        _status(4, signed_in=False),
        _status(5),
        _status(6),
        _status(7),
        _status(8),
    ]
    old = _reading(20.0, 40).model_copy(
        update={"last_failed_reason": "timed out", "fetched_at": _in(-1)}
    )
    readings = {
        2: _reading(10.0, 60),
        3: _reading(0.0, 9),
        4: UNREAD,
        5: _reading(91.0, 9),
        6: _reading(0.0, 9),
        7: old,
    }
    places = _places(statuses, readings)
    assert _order(places) == [2]
    assert {slot: at.why for slot, at in places.items() if at.place is None} == {
        3: "it is disabled",
        4: "it is not signed in",
        5: "91% used: past 85%, it waits until the others are too",
        6: f"at its {mark.describe(now=NOW)}",
        7: "its usage could not be read just now",
        8: "its usage has not been read yet",
    }


def test_a_provider_backed_account_not_opted_in_has_no_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(core, "auto_selectable", lambda account: account.slot != KIMI)
    places = _places([_status(KIMI), _status(2)], {KIMI: _month(1, 1, 9), 2: _reading(9.0, 9)})
    assert places[KIMI] == AutoPlace(
        None, "it is held out of automatic picks until you press Enable"
    )
    assert places[2] == AutoPlace(1)


def test_a_kept_reading_over_the_line_still_says_the_account_is_full() -> None:
    """Usage only rises within a window (``headroom_decision``'s floor), so an old reading at
    90% counts: the account waits. With every other past the line too it takes its turn, after
    those with a live figure, as it may be fuller by now."""
    old = _reading(90.0, 40).model_copy(
        update={"last_failed_reason": "timed out", "fetched_at": _in(-1)}
    )
    statuses = [_status(2), _status(3)]
    waits = _places(statuses, {2: old, 3: _reading(10.0, 60)})
    assert waits[2] == AutoPlace(None, "90% used: past 85%, it waits until the others are too")
    assert _order(_places(statuses, {2: old, 3: _reading(95.0, 60)})) == [3, 2]


def test_an_offline_agents_old_reading_goes_after_a_new_one_as_the_launch_takes_them() -> None:
    """Codex's readings are its own files', as old as its last session, for a launch as for the
    page: past the line, 88% an hour ago is no less than 95% now."""
    codex = [
        status.model_copy(update={"account": status.account.model_copy(update={"agent": "codex"})})
        for status in (_status(2), _status(3))
    ]
    readings = {
        2: _reading(88.0, 40).model_copy(update={"fetched_at": _in(-1)}),
        3: _reading(95.0, 60),
    }
    keyed = {account_key(s.account): readings[s.account.slot] for s in codex}
    found = service.read_auto_usage(codex, keyed, now=NOW).places
    assert (found[("codex", 3)].place, found[("codex", 2)].place) == (1, 2)
    assert _takes([s.account for s in codex], readings, service.Balance()) == 3


@pytest.mark.parametrize(("percent", "full"), [(84.9, False), (85.0, True)])
def test_the_line_itself_is_full_everywhere(
    percent: float, full: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exactly 85% used is at the line, so the account takes no more while another has room:
    for the launch's pick, the page's number and its line, an old reading, and which agent a
    launch that names none runs. Just under it, it still goes first (no account the person's
    own, whose reserve would stop it at 80%)."""
    monkeypatch.setattr(service, "balance_for", lambda role, **kwargs: service.Balance())
    statuses = [_status(2), _status(3)]
    readings = {2: _reading(percent, 5), 3: _reading(10.0, 90)}
    places = _places(statuses, readings)
    first = 3 if full else 2
    assert _takes([s.account for s in statuses], readings, service.Balance()) == first
    assert _order(places) == ([3] if full else [2, 3])
    keyed = {account_key(s.account): readings[s.account.slot] for s in statuses}
    assert service.read_auto_usage(statuses, keyed, now=NOW).line.startswith(
        f"Using account {first} first: "
    )
    alone = service.read_auto_usage(statuses[:1], keyed, now=NOW).line
    assert (alone == service.AUTO_USAGE_FULL) is full, alone

    old = readings[2].model_copy(update={"last_failed_reason": "timed out", "fetched_at": _in(-1)})
    why = _places(statuses, {**readings, 2: old})[2].why
    assert why == (
        "85% used: past 85%, it waits until the others are too"
        if full
        else "its usage could not be read just now"
    )

    both = [_status(2), _kimi_code(5)]
    month: dict[AccountKey, ClaudeUsage] = {
        ("claude-code", 2): readings[2],
        ("kimi", 5): _month(5.0, 20.0, 9),
    }
    line = service.read_auto_usage(both, month, now=NOW, which=_installed("claude", "kimi")).line
    assert line.startswith(f"Using account {5 if full else 2} first: "), line
    taken = _rung([s.account for s in both], {2: readings[2], 5: month[("kimi", 5)]}).account
    assert taken is not None and taken.slot == (5 if full else 2)


def test_every_account_past_the_line_goes_by_the_most_left() -> None:
    statuses = [_status(2), _status(3), _status(4)]
    readings = {2: _reading(97.0, 1), 3: _reading(86.0, 90), 4: _reading(91.0, 2)}
    assert _order(_places(statuses, readings)) == [3, 4, 2]


def test_a_month_is_the_reset_of_a_plan_with_no_week() -> None:
    """A Kimi Code plan, 40% into its five hours and 20% into a month that resets in 20 days:
    it read as resetting in three hours, its fullest window's, and went before a week that
    resets in two days."""
    kimi, claude = _month(40.0, 20.0, 20), _reading(10.0, 48)
    assert service._week_of(kimi, None) == (40.0, _in(480))
    assert _order(_places([_status(KIMI), _status(2)], {KIMI: kimi, 2: claude})) == [2, KIMI]
    placed = service.balanced_pick(
        [service.seat_of(_status(KIMI).account, kimi, balance=service.Balance())],
        "normal",
        now=NOW,
        auto=True,
    )
    day = _in(480).astimezone()
    assert placed.reason.startswith(f"its month window resets {day.day} {day.strftime('%b')} · ")


def _windows(
    *windows: tuple[str, int, float | None, float],
    families: dict[str, tuple[float, float]] | None = None,
) -> ClaudeUsage:
    """A reading of ``windows`` (name, minutes, % used, hours until it resets), and of family
    weeks (% used, hours until it resets; 0 for a reset not said)."""
    weeks = families or {}
    return ClaudeUsage(
        available=True,
        windows=tuple(
            UsageWindow(name=name, minutes=minutes, used_percent=used, resets_at=_in(hours))
            for name, minutes, used, hours in windows
        ),
        family_week_percent={name: used for name, (used, _hours) in weeks.items()},
        family_week_resets_at={name: _in(hours) for name, (_used, hours) in weeks.items() if hours},
        fetched_at=NOW,
    )


def test_which_window_an_account_is_ordered_by() -> None:
    """The week wherever it has a figure, a fuller and longer month beside it or not; with no
    figure for the week, the longest window there is; and the agent's own family's week where
    that is the fuller, by its own reset, or the week's where it says none."""
    five = (SESSION_WINDOW, SESSION_MINUTES, 50.0, 2.0)
    month = (MONTH_WINDOW, 30 * 24 * 60, 90.0, 480.0)
    week = (WEEK_WINDOW, WEEK_MINUTES, 40.0, 72.0)
    unsaid = (WEEK_WINDOW, WEEK_MINUTES, None, 72.0)

    assert service._week_of(_windows(five, week, month), None) == (40.0, _in(72))
    assert service._week_of(_windows(five, unsaid, month), None) == (90.0, _in(480))
    assert service._week_of(_windows(five, unsaid), None) == (50.0, _in(72))

    opus = _windows(five, week, families={"opus": (70.0, 30.0), "sonnet": (10.0, 20.0)})
    assert service._week_of(opus, "opus") == (70.0, _in(30))
    assert service._week_of(opus, "sonnet") == (40.0, _in(72)), "the week is the fuller"
    assert service._week_of(opus, None) == (40.0, _in(72))
    assert service._week_of(_windows(five, week, families={"opus": (70.0, 0)}), "opus") == (
        70.0,
        _in(72),
    )


def test_a_week_is_the_reset_however_full_the_five_hours() -> None:
    assert service._week_of(_reading(10.0, 48, session=80.0), None) == (10.0, _in(48))


@pytest.mark.parametrize("jitter", [-0.4, 0.4])
def test_weeks_that_reset_together_do_not_trade_places_at_each_read(jitter: float) -> None:
    """The endpoint's reset jitters by under a second from read to read: the one with more left
    goes first either way."""
    later = _reading(10.0, 30).model_copy()
    other = _reading(40.0, 30 + jitter / 3600)
    assert _order(_places([_status(2), _status(3)], {2: other, 3: later})) == [3, 2]


def _shape(
    rng: random.Random, plans: Sequence[str]
) -> tuple[list[ClaudeAccountStatus], dict[int, ClaudeUsage]]:
    """Up to six accounts, in any order, on ``plans``, each read (or not) somehow."""
    slots = [*range(2, 2 + rng.randint(1, 5)), *([KIMI] if rng.random() < 0.4 else [])]
    rng.shuffle(slots)
    full = rng.random() < 0.3
    statuses = [_status(slot, rng.choice(plans), disabled=rng.random() < 0.1) for slot in slots]
    readings: dict[int, ClaudeUsage] = {}
    for slot in slots:
        if slot == KIMI:
            month = _month(rng.uniform(0, 99), rng.uniform(0, 99), rng.uniform(1, 30))
            readings[slot] = rng.choice([month, NO_FIGURES, PER_TOKEN])
        elif rng.random() < 0.1:
            readings[slot] = UNREAD
        else:
            readings[slot] = _reading(
                rng.uniform(85 if full else 0, 100),
                rng.choice([None, 5, 30, 30, rng.uniform(1, 168)]),
                session=rng.uniform(0, 100 if full else 90),
                session_hours=rng.uniform(0.1, 5),
            )
    return statuses, readings


def _takes(
    own: Sequence[ClaudeAccount],
    readings: dict[int, ClaudeUsage],
    balance: service.Balance,
    gone: Sequence[int] = (),
) -> int | None:
    """The account a launch's own pick takes among ``own`` with the tick on, those ``gone`` left
    out."""
    decision = service.headroom_decision(
        own,
        switch_at=LINE,
        exclude=gone,
        max_age=service.PICK_MAX_AGE_SECONDS,
        now=NOW,
        prefer="auto",
        balance=balance,
        known={account_key(account): readings[account.slot] for account in own},
    )
    return decision.account.slot if decision.account is not None else None


@pytest.mark.parametrize("plans", [("max 5x",), ("max 20x", "max 5x", "pro")])
def test_the_numbers_are_the_order_a_launch_takes_the_accounts_in(
    plans: Sequence[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over 300 shapes: number 1 is the account the launch's own pick takes with no agent
    running, the person's own account among them, and none has a number when it takes none. On
    one plan (what is left weighs alike whoever is left), number 2 is what it takes with number
    1 gone, and so on down."""
    rng = random.Random(197)
    plan_of: dict[AccountKey, str | None] = {}
    monkeypatch.setattr(service, "_plan_of", lambda account: plan_of.get(account_key(account)))
    numbered = unnumbered = 0
    for _ in range(300):
        statuses, readings = _shape(rng, plans)
        plan_of.update({account_key(s.account): s.subscription for s in statuses})
        own = service.auto_pickable([s.account for s in statuses])
        human = rng.choice([a.slot for a in own]) if own and len(plans) > 1 else None
        balance = service.Balance(human=human)
        monkeypatch.setattr(service, "balance_for", lambda role, _b=balance, **kwargs: _b)

        places = _places(statuses, readings)
        order = _order(places)
        assert (order[0] if order else None) == _takes(own, readings, balance), (
            statuses,
            readings,
        )
        if len(plans) == 1:
            down = [_takes(own, readings, balance, gone=order[:at]) for at in range(len(order))]
            assert down == order, (statuses, readings)
        numbered += len(order)
        unnumbered += len(places) - len(order)
    assert numbered > 300 and unnumbered > 100, "the shapes hold both"


def test_a_spawn_moves_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """Agents running change where the next goes (the fair share), never the numbers; the line
    says why the first is not next."""
    statuses = [_status(2), _status(3)]
    readings = {2: _reading(10.0, 90), 3: _reading(10.0, 9)}
    keyed = {account_key(s.account): readings[s.account.slot] for s in statuses}
    quiet = service.read_auto_usage(statuses, keyed, now=NOW)
    busy = service.Balance(live={("claude-code", 3): {"normal": 4}})
    monkeypatch.setattr(service, "balance_for", lambda role, **kwargs: busy)
    running = service.read_auto_usage(statuses, keyed, now=NOW)
    assert running.places == quiet.places
    assert quiet.line == "Using account 3 first: its week resets in 9h with 90% left."
    assert running.line == (
        "Account 3 is first, but has its fair share of agents: using account 2 meanwhile."
    )


def test_the_line_with_no_measured_room_names_the_one_that_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pay-per-token account takes the launches once every measured one is past the line, and
    an account at a limit is not *nearly full*."""
    statuses = [_status(2), _status(KIMI)]
    keyed = {("claude-code", 2): _reading(95.0, 9), ("claude-code", KIMI): PER_TOKEN}
    found = service.read_auto_usage(statuses, keyed, now=NOW)
    assert found.line == f"Using account {KIMI}: no account whose usage can be read has room."
    assert found.places[("claude-code", KIMI)] == AutoPlace(1)
    mark = LimitMark(slot=2, window="weekly", until=_in(30), at=NOW)
    monkeypatch.setattr(service, "limit_marks", lambda now=None: {("claude-code", 2): [mark]})
    limited = service.read_auto_usage(statuses[:1], keyed, now=NOW)
    assert limited.line == service.AUTO_USAGE_LIMITED


# ------------------------------------------------------------------ accounts of two agents


def _kimi_code(slot: int, *, disabled: bool = False) -> ClaudeAccountStatus:
    """A Kimi Code CLI account, an agent of its own beside Claude Code's."""
    account = ClaudeAccount(
        slot=slot,
        config_dir=Path(f"accounts/{slot}"),
        managed=True,
        position=slot,
        agent="kimi",
        disabled=disabled,
    )
    return ClaudeAccountStatus(account=account, label=f"account {slot}", signed_in=True)


def _installed(*binaries: str) -> Callable[[str], str | None]:
    return lambda binary: f"/opt/bin/{binary}" if binary in binaries else None


def test_each_agents_accounts_are_numbered_apart() -> None:
    """An agent runs on its own accounts alone, so each agent's start from 1. A Kimi Code
    account past the line, with another of Kimi Code's under it, waits; one of Claude Code's
    with room is no reason to."""
    statuses = [_status(2), _kimi_code(5), _status(3), _kimi_code(6), _kimi_code(7)]
    keyed: dict[AccountKey, ClaudeUsage] = {
        ("claude-code", 2): _reading(10.0, 120),
        ("claude-code", 3): _reading(20.0, 60),
        ("kimi", 5): _month(5.0, 20.0, 9),
        ("kimi", 6): _month(5.0, 20.0, 2),
        ("kimi", 7): _month(5.0, 95.0, 1),
    }
    found = service.read_auto_usage(statuses, keyed, now=NOW).places
    assert {key: at.place for key, at in found.items()} == {
        ("claude-code", 3): 1,
        ("claude-code", 2): 2,
        ("kimi", 6): 1,
        ("kimi", 5): 2,
        ("kimi", 7): None,
    }
    alone = [_status(2), _kimi_code(7)]
    found = service.read_auto_usage(alone, keyed, now=NOW).places
    assert {key: at.place for key, at in found.items()} == {("claude-code", 2): 1, ("kimi", 7): 1}


def test_the_line_is_about_the_agent_a_launch_that_names_none_runs() -> None:
    """Claude Code's week resets in 5 days and Kimi Code's month in 2: such a launch runs the
    first in the person's order, whatever resets soonest, so the line names its account. With
    that agent not installed, or its account over the line, it runs the other."""
    statuses = [_status(2), _kimi_code(5)]
    keyed: dict[AccountKey, ClaudeUsage] = {
        ("claude-code", 2): _reading(10.0, 120),
        ("kimi", 5): _month(5.0, 20.0, 2),
    }

    def line(*binaries: str) -> str:
        return service.read_auto_usage(statuses, keyed, now=NOW, which=_installed(*binaries)).line

    month, week = (_in(hours).astimezone().strftime("%a") for hours in (48, 120))
    kimi_line = f"Using account 5 first: its month window resets {month}."
    claude_line = f"Using account 2 first: its week resets {week} with 90% left."
    assert line("claude", "kimi") == claude_line
    assert line("kimi") == kimi_line
    statuses.reverse()
    assert line("claude", "kimi") == kimi_line
    assert line("claude") == claude_line
    keyed[("kimi", 5)] = _month(5.0, 95.0, 2)
    assert line("claude", "kimi") == claude_line


def _rung(
    accounts: Sequence[ClaudeAccount], readings: dict[int, ClaudeUsage], prefer: str = "priority"
) -> service.HeadroomDecision:
    """What a launch's agent rung (``agent_pick``) decides among ``accounts`` of two agents: by
    the person's order. ``prefer="auto"`` is the tick's pick across agents, a hand-over's."""
    return service.headroom_decision(
        accounts,
        switch_at=LINE,
        max_age=service.PICK_MAX_AGE_SECONDS,
        now=NOW,
        prefer=prefer,
        unread_keeps_place=True,
        known={account_key(account): readings[account.slot] for account in accounts},
    )


def test_the_lines_agent_is_the_agent_rungs_whatever_the_accounts() -> None:
    """Over 300 shapes of both agents' accounts (full, unread, disabled, with no reset): the
    agent the page's line is about is the one the launch's own rung takes."""
    rng = random.Random(1971)
    picked: set[str] = set()
    for _ in range(300):
        statuses, readings = _shape(rng, ("max 5x",))
        full = rng.random() < 0.3
        for slot in range(20, 20 + rng.randint(1, 3)):
            statuses.insert(
                rng.randint(0, len(statuses)), _kimi_code(slot, disabled=rng.random() < 0.1)
            )
            month = _month(
                rng.uniform(0, 80), rng.uniform(85 if full else 0, 100), rng.uniform(1, 9)
            )
            readings[slot] = month if rng.random() < 0.8 else UNREAD
        accounts = [s.account for s in statuses if not s.account.disabled]
        if len({account.agent for account in accounts}) < 2:
            continue
        standings = {
            account_key(s.account): service._auto_standing(
                s,
                readings[s.account.slot],
                pickable={account_key(a) for a in accounts},
                marks={},
                switch_at=LINE,
                now=NOW,
            )
            for s in statuses
        }
        agent = service._auto_agent(
            accounts, standings, switch_at=LINE, which=_installed("claude", "kimi")
        )
        taken = _rung(accounts, readings).account
        assert agent == (taken.agent if taken is not None else accounts[0].agent), (
            statuses,
            readings,
        )
        picked.add(agent or "")
    assert picked == {"claude-code", "kimi"}, "the shapes send launches to both"


@pytest.mark.parametrize("jitter", [-0.4, 0.4])
def test_two_agents_that_reset_together_stay_in_the_order_at_each_read(jitter: float) -> None:
    """The endpoint's sub-second jitter sends no hand-over to the other agent; and off,
    ``reset-soonest`` compares what it always did."""
    accounts = [_status(2).account, _kimi_code(5).account]
    readings = {2: _reading(10.0, 48), 5: _month(5.0, 20.0, 2 + jitter / 86400)}
    taken = _rung(accounts, readings, prefer="auto").account
    assert taken is not None and taken.slot == 2
    readings[5] = _month(5.0, 20.0, 1)
    soonest = _rung(accounts, readings, prefer="auto").account
    assert soonest is not None and soonest.slot == 5
    off = _rung(accounts, readings, prefer="reset-soonest").account
    assert off is not None and off.slot == 2, "off, a plan with no week has no reset there"


def test_off_there_are_no_places() -> None:
    settings_service.set_auto_usage(False)
    found = service.read_auto_usage([_status(2)], {("claude-code", 2): _reading(10.0, 60)}, now=NOW)
    assert found.places == {} and found.line == service.AUTO_USAGE_OFF_BY_ROOM
