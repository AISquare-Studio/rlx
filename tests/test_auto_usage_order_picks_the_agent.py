"""With automatic usage management on, the person's order picks the agent, and the tick picks
the account within it (owner decision, 2026-12-24).

A launch that names no agent runs the agent of the first account in the order with room, as it
does with the tick off; what resets soonest, and the five-hour check, the fair share and the
reserve, choose among that agent's accounts alone. A hand-over is as it was: the agent's own
accounts first, then across agents by the soonest reset. The Accounts page's line names the
account such a launch takes (its note over the table: tests/test_ui_auto_usage.py).

Launches are resolved as a spawn resolves them (``agent_launch.resolve``, then ``choose`` with
its pick) on scripted readings: no Keychain, no network, no real account.
"""

from __future__ import annotations

import functools
import shutil
from collections.abc import Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.store import store_session
from aisquare.models import (
    MONTH_WINDOW,
    SESSION_MINUTES,
    SESSION_WINDOW,
    ClaudeAccount,
    ClaudeUsage,
    ProjectInfo,
    UsageWindow,
)
from aisquare.services import agent_launch, handoff
from aisquare.services import claude_accounts as service
from aisquare.services import settings as settings_service
from aisquare.services.claude_accounts import AccountKey, account_key
from tests.test_auto_usage_paths import _accounts
from tests.test_claude_accounts import NOW
from tests.test_kimi_cli_accounts import _enable
from tests.test_kimi_cli_accounts import _slot as _kimi_slot
from tests.test_one_priority_order_across_agents import _codex, _installed
from tests.test_smart_account_picker import work  # noqa: F401 - the fixture, by name

CLAUDE, CODEX = "claude-code", "codex"
A, B, BIG = 2, 3, 4
"""The worked examples' Claude Code accounts, by slot: two Max 5x and a Max 20x."""
CLAUDE_CODE = {
    A: ("max 5x", 0.0, 30.0, 90.0),
    B: ("max 5x", 0.0, 20.0, 130.0),
    BIG: ("max 20x", 0.0, 40.0, 110.0),
}
"""Slot: plan, five-hour % used, week % used, hours until the week resets."""


def _week(used: float, hours: float, *, session: float = 0.0) -> ClaudeUsage:
    return ClaudeUsage(
        available=True,
        session_percent=session,
        session_resets_at=NOW + timedelta(hours=3),
        week_percent=used,
        week_resets_at=NOW + timedelta(hours=hours),
        fetched_at=NOW,
    )


def _month(used: float, hours: float) -> ClaudeUsage:
    """A Kimi Code plan's reading: five hours and a month, no week."""
    windows = (
        UsageWindow(
            name=SESSION_WINDOW,
            minutes=SESSION_MINUTES,
            used_percent=0.0,
            resets_at=NOW + timedelta(hours=3),
        ),
        UsageWindow(
            name=MONTH_WINDOW,
            minutes=30 * 24 * 60,
            used_percent=used,
            resets_at=NOW + timedelta(hours=hours),
        ),
    )
    return ClaudeUsage(available=True, windows=windows, fetched_at=NOW)


UNREAD = ClaudeUsage(available=False, reason="scripted")


class _Machine:
    """The accounts of a test, the reading each gives, and the launches made on them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.readings: dict[AccountKey, ClaudeUsage] = {}
        self.live: dict[AccountKey, dict[service.Tier, int]] = {}

    def claude(self, slots: Mapping[int, tuple[str, float, float, float]]) -> None:
        _accounts(self.monkeypatch, dict(slots))
        for slot, (_plan, session, week, hours) in slots.items():
            self.readings[(CLAUDE, slot)] = _week(week, hours, session=session)
        self._script()

    def add(self, account: ClaudeAccount, reading: ClaudeUsage) -> ClaudeAccount:
        self.readings[account_key(account)] = reading
        self._script()
        return account

    def _script(self) -> None:
        def read(asked: Iterable[ClaudeAccount], **_: Any) -> dict[int, ClaudeUsage]:
            return {a.slot: self.readings.get(account_key(a), UNREAD) for a in asked}

        def balance(role: str | None, *_: Any, **__: Any) -> service.Balance:
            return service.Balance(
                tier=service.agent_tier(role), live={k: dict(v) for k, v in self.live.items()}
            )

        self.monkeypatch.setattr(service, "cached_usage", read)
        self.monkeypatch.setattr(service, "read_usage", read)
        self.monkeypatch.setattr(service, "balance_for", balance)

    def launch(self, project: ProjectInfo) -> AccountKey:
        """The account a launch that names no agent runs on, as a spawn resolves it."""
        chosen = agent_launch.resolve("coder")
        made = service.choose(
            None, role="coder", project=project, agent=chosen.adapter.id, pick=chosen.pick
        )
        assert made.account is not None, made.notes
        return account_key(made.account)

    def launches(self, project: ProjectInfo, count: int) -> list[AccountKey]:
        """``count`` launches one after another, each agent staying on, usage held still."""
        self.live = {}
        taken: list[AccountKey] = []
        for _ in range(count):
            key = self.launch(project)
            tiers = self.live.setdefault(key, {})
            tiers["normal"] = tiers.get("normal", 0) + 1
            taken.append(key)
        self.live = {}
        return taken

    def page(self) -> service.AutoUsage:
        statuses = [s for s in service.describe_all(service.list_accounts()) if s.signed_in]
        return service.read_auto_usage(statuses, self.readings, now=NOW)

    def page_names(self, key: AccountKey) -> bool:
        """Whether the page's line says a launch goes to ``key``'s account."""
        statuses = [s for s in service.describe_all(service.list_accounts()) if s.signed_in]
        named = service.display_labels_by_account(statuses)[key]
        return self.page().line.startswith(f"Using {named} first")


@pytest.fixture
def machine(fake_home: Path, monkeypatch: pytest.MonkeyPatch) -> _Machine:
    """Every agent installed, a store in place, the person on an account no test signs in."""
    _installed(monkeypatch, claude="/bin/claude", codex="/bin/codex", kimi="/bin/kimi")
    # Bound to the real ``shutil.which`` at import: asked here with the scripted one.
    others = functools.partial(handoff.other_agents, which=shutil.which)
    monkeypatch.setattr(handoff, "other_agents", others)
    monkeypatch.setattr(service, "_now", lambda: NOW)
    with store_session():
        pass
    return _Machine(monkeypatch)


def _kimi(machine: _Machine, reading: ClaudeUsage) -> ClaudeAccount:
    account = _kimi_slot("one", expires_at=NOW + timedelta(days=30))
    _enable(account)
    return machine.add(account, reading)


# --------------------------------------------------------------------------- the worked examples


@pytest.mark.parametrize("other", ["kimi", "codex-five-hours-80", "codex-idle"])
def test_the_order_picks_the_agent_and_the_tick_its_account(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
    other: str,
) -> None:
    """Three Claude Code accounts ahead of one of another agent that resets sooner: a Kimi Code
    account 30% used that resets in 40 hours; a Codex one that resets in 40 with 80% of its five
    hours used; an idle Codex one that resets in 10. Eight launches run Claude Code, spread as
    the tick spreads them with no other agent there, and the page names the first one's."""
    machine.claude(CLAUDE_CODE)
    settings_service.set_auto_usage(True)
    alone = machine.launches(work, 8)
    if other == "kimi":
        _kimi(machine, _month(30.0, 40))
    elif other == "codex-five-hours-80":
        machine.add(_codex("x@example.com"), _week(20.0, 40, session=80.0))
    else:
        machine.add(_codex("x@example.com"), _week(20.0, 10))

    taken = machine.launches(work, 8)
    assert taken == alone, "the other agent's account changes no pick"
    counts = {slot: taken.count((CLAUDE, slot)) for slot in (A, B, BIG)}
    assert counts == {A: 2, B: 1, BIG: 5}
    assert taken[0] == (CLAUDE, A), "the week that resets soonest of Claude Code's goes first"
    assert machine.page_names(taken[0]), machine.page().line


def test_the_other_agent_first_in_the_order_takes_the_launches(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
) -> None:
    """The order is the person's: Codex moved to the top runs, though every Claude Code week
    resets before its own, until it is past the line; at a limit too, it is passed over."""
    machine.claude(CLAUDE_CODE)
    codex = machine.add(_codex("x@example.com"), _week(20.0, 160))
    settings_service.set_auto_usage(True)
    assert machine.launch(work) == (CLAUDE, A)
    service.move(str(codex.slot), "top")
    assert machine.launch(work) == account_key(codex)
    assert machine.page_names(account_key(codex)), machine.page().line

    machine.readings[account_key(codex)] = _week(85.0, 160)
    assert machine.launch(work) == (CLAUDE, A)
    assert machine.page_names((CLAUDE, A)), machine.page().line

    machine.readings[account_key(codex)] = _week(20.0, 160)
    service.remember_limit(codex.slot, "week", NOW + timedelta(hours=9), agent=CODEX)
    assert machine.launch(work) == (CLAUDE, A)
    assert machine.page_names((CLAUDE, A)), machine.page().line


def test_the_account_the_order_finds_first_is_not_the_one_the_launch_takes(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
) -> None:
    """Claude Code's first account in the order gives the agent, and is weighed with the rest:
    its five hours nearly used, or its fair share of agents on it, the launch takes another of
    Claude Code's, never the one the order found."""
    machine.claude({A: ("max 5x", 70.0, 30.0, 20.0), B: ("max 5x", 0.0, 20.0, 130.0)})
    machine.add(_codex("x@example.com"), _week(20.0, 10))
    settings_service.set_auto_usage(True)
    first = service.agent_pick()
    assert first.account is not None and account_key(first.account) == (CLAUDE, A), first.notes
    assert machine.launch(work) == (CLAUDE, B)
    assert machine.page().line.endswith("meanwhile."), machine.page().line

    machine.readings[(CLAUDE, A)] = _week(30.0, 20)
    assert machine.launch(work) == (CLAUDE, A)
    machine.live = {(CLAUDE, A): {"normal": 4}}
    assert machine.launch(work) == (CLAUDE, B)


def test_an_account_that_cannot_be_read_keeps_its_agents_place(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
) -> None:
    """Unread is not full, as with the tick off: Claude Code's first account unread, its other
    one takes the launch, not Codex's that resets sooner."""
    machine.claude({A: ("max 5x", 0.0, 30.0, 90.0), B: ("max 5x", 0.0, 20.0, 130.0)})
    machine.add(_codex("x@example.com"), _week(20.0, 10))
    machine.readings[(CLAUDE, A)] = UNREAD
    settings_service.set_auto_usage(True)
    assert machine.launch(work) == (CLAUDE, B)
    assert machine.page_names((CLAUDE, B)), machine.page().line


def test_with_every_account_past_the_line_the_one_with_the_most_left_goes_first(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
) -> None:
    """Every account of every agent past the line, launches fill them one by one towards 100%,
    the one with the most left first, whichever agent's it is."""
    machine.claude({A: ("max 5x", 0.0, 90.0, 20.0), B: ("max 5x", 0.0, 94.0, 130.0)})
    codex = account_key(machine.add(_codex("x@example.com"), _week(88.0, 160)))
    settings_service.set_auto_usage(True)
    used = {(CLAUDE, A): 90.0, (CLAUDE, B): 94.0, codex: 88.0}
    taken: list[AccountKey] = []
    while min(used.values()) < 100.0 and len(taken) < 20:
        for key, percent in used.items():
            machine.readings[key] = _week(percent, 48)
        key = machine.launch(work)
        taken.append(key)
        used[key] = min(100.0, used[key] + 4.0)
    assert taken[:5] == [codex, (CLAUDE, A), codex, (CLAUDE, A), (CLAUDE, B)], taken
    assert set(used.values()) == {100.0}, used


# --------------------------------------------------------------------------- what stays as it was


@pytest.mark.parametrize(
    ("tick", "slots"),
    [(False, [BIG, BIG, B, BIG, A, BIG, BIG, B]), (True, [A, BIG, BIG, BIG, BIG, A, BIG, B])],
    ids=["off", "on"],
)
def test_one_agents_accounts_are_picked_as_before(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
    tick: bool,
    slots: list[int],
) -> None:
    """With accounts of Claude Code alone, eight launches go where they went before the order
    picked the agent, the tick on or off; off, a Codex account after them changes none."""
    machine.claude(CLAUDE_CODE)
    settings_service.set_auto_usage(tick)
    taken = machine.launches(work, 8)
    assert {agent for agent, _ in taken} == {CLAUDE}
    assert [slot for _, slot in taken] == slots
    if not tick:
        machine.add(_codex("x@example.com"), _week(20.0, 10))
        assert machine.launches(work, 8) == taken


@pytest.mark.parametrize("prefer", ["priority", "reset-soonest"])
def test_off_prefer_says_across_agents_as_before(
    machine: _Machine,
    work: ProjectInfo,  # noqa: F811
    prefer: str,
) -> None:
    """Off, ``prefer`` still decides across agents: the order by default, the week that resets
    first with ``reset-soonest``. On, the order does, whichever ``prefer`` the file keeps."""
    machine.claude(CLAUDE_CODE)
    codex = account_key(machine.add(_codex("x@example.com"), _week(20.0, 10)))
    settings_service.set_value("accounts.prefer", prefer)
    assert (machine.launch(work) == codex) is (prefer == "reset-soonest")
    settings_service.set_auto_usage(True)
    assert machine.launch(work) == (CLAUDE, A)
    settings_service.set_auto_usage(False)
    assert (machine.launch(work) == codex) is (prefer == "reset-soonest")


@pytest.mark.parametrize("room", [True, False], ids=["codex-under", "codex-past-the-line"])
def test_a_hand_over_still_crosses_agents_once_its_own_are_full(
    machine: _Machine, room: bool
) -> None:
    """Every Claude Code account past the line and Codex's under it: the hand-over's own-agent
    target is none, and the pick across agents is Codex's, by the soonest reset. Codex's past
    the line too, there is none to cross to."""
    machine.claude({A: ("max 5x", 0.0, 95.0, 20.0), B: ("max 5x", 0.0, 90.0, 130.0)})
    late = machine.add(_codex("late@example.com"), _week(20.0 if room else 90.0, 100))
    soon = machine.add(_codex("soon@example.com"), _week(30.0 if room else 90.0, 10))
    settings_service.set_auto_usage(True)
    own = service.choose_for_handover(role="coder", project=None, exclude=[A], automatic=True)
    assert own.account is None, own.notes
    assert handoff.own_accounts_full(CLAUDE, A)
    across = handoff.pick_across(CLAUDE, A)
    if room:
        assert across.account is not None and across.account.slot == soon.slot, across.notes
        assert across.account.slot != late.slot and across.agent == CODEX
    else:
        assert across.account is None, across.notes


def test_a_hand_over_stays_on_its_agent_while_one_of_its_accounts_has_room(
    machine: _Machine,
) -> None:
    """A Codex account that resets sooner is no reason to cross."""
    machine.claude({A: ("max 5x", 0.0, 95.0, 20.0), B: ("max 5x", 0.0, 20.0, 130.0)})
    machine.add(_codex("x@example.com"), _week(5.0, 10))
    settings_service.set_auto_usage(True)
    own = service.choose_for_handover(role="coder", project=None, exclude=[A], automatic=True)
    assert own.account is not None and own.account.slot == B, own.notes
