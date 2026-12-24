"""OA10 — automatic usage management through the real paths: the setting, a launch, a hand-over.

The order itself is tests/test_auto_usage_order.py's (pure figures). Here the tick is saved
as the Accounts page saves it (``settings.set_auto_usage``), and the resolver a launch runs
(``choose``), the target a hand-over takes (``choose_for_handover``) and its pick across
agents (``choose_any``) read scripted usage from signed-in fixture accounts: files for the
credentials, a scripted usage endpoint, never a Keychain, a real account or the network.
Each test pins what rc does beside what the tick does, so it says what the tick changes.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts as core
from aisquare.core import paths
from aisquare.core import program as prog
from aisquare.core.config import AccountsSettings, load_config
from aisquare.models import ClaudeAccount, ClaudeUsage, ProjectInfo
from aisquare.services import agent_launch
from aisquare.services import claude_accounts as service
from aisquare.services import settings as settings_service
from aisquare.services.claude_accounts import account_key
from tests.test_claude_accounts import NOW, _sign_in
from tests.test_kimi_accounts_usage import _usages
from tests.test_kimi_cli_accounts import _enable, _Kimi
from tests.test_kimi_cli_accounts import _slot as _kimi_slot
from tests.test_one_priority_order_across_agents import _claude, _codex, _installed
from tests.test_smart_account_picker import (  # noqa: F401 - the fixture, by name
    _live,
    _person_on_the_plain_claude,
    _slot,
    work,
)
from tests.test_usage_aware_accounts import _Usage

TIERS = {"max 5x": "default_claude_max_5x", "max 20x": "default_claude_max_20x"}


def _accounts(
    monkeypatch: pytest.MonkeyPatch, slots: dict[int, tuple[str, float, float, float]]
) -> None:
    """Managed slots 2, 3, … signed in, with a scripted usage endpoint: ``slot: (plan,
    five-hour % used, week % used, hours until its week resets)``. Every five-hour window is
    two hours in (it resets in three), so one under 40% fills no faster than it resets."""
    answers: dict[str, dict[str, Any] | int] = {}
    for slot in sorted(slots):
        plan, session, week, hours = slots[slot]
        account = core.create_account()
        assert account.slot == slot
        _sign_in(account, f"slot{slot}@example.com", tier=TIERS[plan])
        creds = core.credentials_path(account)
        data = json.loads(creds.read_text())
        data["claudeAiOauth"]["accessToken"] = f"tok-{slot}"
        data["claudeAiOauth"]["expiresAt"] = int((NOW + timedelta(days=3650)).timestamp() * 1000)
        creds.write_text(json.dumps(data))
        answers[f"tok-{slot}"] = {
            "five_hour": {
                "utilization": session,
                "resets_at": (NOW + timedelta(hours=3)).isoformat(),
            },
            "seven_day": {
                "utilization": week,
                "resets_at": (NOW + timedelta(hours=hours)).isoformat(),
            },
            "limits": [{"kind": "session", "percent": session, "severity": "normal"}],
        }
    monkeypatch.setattr(service, "http_get", _Usage(answers))


def _owners_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's measured shape (#35, 2026-11-25): three Max 5x at 0-4% of the week,
    resetting in 4 days, 2 days and 10 hours, and a Max 20x at 45%, resetting in 6 days."""
    _accounts(
        monkeypatch,
        {
            2: ("max 5x", 0.0, 0.0, 96),
            3: ("max 5x", 0.0, 2.0, 48),
            4: ("max 5x", 0.0, 4.0, 10),
            5: ("max 20x", 0.0, 45.0, 144),
        },
    )
    _person_on_the_plain_claude()


def _launch(project: ProjectInfo) -> tuple[str | None, int | None, list[str]]:
    choice = service.choose(None, role="coder", project=project)
    return choice.source, _slot(choice), list(choice.notes)


# --------------------------------------------------------------------------- the setting


def test_the_tick_is_off_by_default_and_a_file_without_it_leaves_it_off(fake_home: Path) -> None:
    """A config file 0.10.2 saved has no ``auto_usage``: off, and ``pick`` and ``prefer`` as
    stored decide everything, as on rc."""
    assert AccountsSettings().auto_usage is False
    written = paths.config_path()
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text(  # as 0.10.2 writes it: its version (3, as now) and the user's choices
        'config_version = 3\n\n[accounts]\npick = "default"\nprefer = "reset-soonest"\n',
        encoding="utf-8",
    )
    accounts = load_config().accounts
    assert (accounts.auto_usage, accounts.order, accounts.by_room) == (
        False,
        "reset-soonest",
        False,
    )


def test_the_tick_takes_prefers_place_and_off_gives_it_back(fake_home: Path) -> None:
    """On, the order is the tick's and a launch picks by room; neither ``pick`` nor ``prefer``
    is rewritten, so off, both apply again as they were."""
    settings_service.set_value("accounts.pick", "default")
    settings_service.set_value("accounts.prefer", "reset-soonest")
    on = settings_service.set_auto_usage(True)
    assert (on.auto_usage, on.order, on.by_room) == (True, "auto", True)
    assert (on.pick, on.prefer) == ("default", "reset-soonest")
    stored = load_config().accounts
    assert (stored.auto_usage, stored.pick, stored.prefer) == (True, "default", "reset-soonest")
    off = settings_service.set_auto_usage(False)
    assert (off.order, off.by_room, off.pick, off.prefer) == (
        "reset-soonest",
        False,
        "default",
        "reset-soonest",
    )


# --------------------------------------------------------------------------- a launch


def test_a_launch_with_the_tick_on_goes_to_the_week_that_resets_soonest(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's shape: rc sends a coder to the Max 20x for its room; the tick, to the Max
    5x whose week resets in 10 hours, and the spawn line says why."""
    _owners_shape(monkeypatch)
    source, slot, _ = _launch(work)
    assert (source, slot) == ("headroom", 5)
    settings_service.set_auto_usage(True)
    source, slot, notes = _launch(work)
    assert (source, slot) == ("headroom", 4), notes
    assert any(
        note.endswith(" — account 4 (its week resets in 10h with 96% left · fair share 1/1)")
        for note in notes
    ), notes


def test_with_the_tick_on_a_launch_picks_by_room_whatever_pick_holds(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``pick = "default"`` launches on the default account, which spends nothing by its
    reset: the tick picks by room while on, and off, the default account's launch is back,
    the same answer and the same notes."""
    _owners_shape(monkeypatch)
    settings_service.set_value("accounts.pick", "default")
    before = _launch(work)
    assert before[0] != "headroom", before
    settings_service.set_auto_usage(True)
    assert _launch(work)[:2] == ("headroom", 4)
    settings_service.set_auto_usage(False)
    assert _launch(work) == before


@pytest.mark.parametrize(("tick", "picks"), [(False, [2, 3, 2, 3]), (True, [3, 3, 2, 3])])
def test_consecutive_launches_fill_the_soonest_week_to_its_share_then_the_next(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tick: bool,
    picks: list[int],
) -> None:
    """Two equal accounts: rc takes turns; the tick gives the week that resets in 10 hours
    agents up to one over its fair share, then one to the other, and so on."""
    _accounts(monkeypatch, {2: ("max 5x", 0.0, 0.0, 96), 3: ("max 5x", 0.0, 0.0, 10)})
    _person_on_the_plain_claude()
    settings_service.set_auto_usage(tick)
    taken = []
    for number in range(4):
        source, slot, notes = _launch(work)
        assert source == "headroom" and slot is not None, notes
        taken.append(slot)
        _live(work, f"coder-{number}", "coder", slot)
    assert taken == picks


def test_the_accounts_fill_to_the_line_in_the_order_then_one_by_one_towards_full(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owner's rule (2026-12-23), as launches one after another, each using 10% of its
    account's week: the week that resets soonest fills to the 85% line, then the next, and once
    every account is past it, each launch goes to the one with the most left, up to 100%."""
    weeks = {2: 40.0, 3: 60.0, 4: 72.0}
    hours = {2: 96, 3: 10, 4: 48}
    _accounts(monkeypatch, {slot: ("max 5x", 0.0, weeks[slot], hours[slot]) for slot in weeks})
    _person_on_the_plain_claude()
    settings_service.set_auto_usage(True)
    usage = service.http_get
    assert isinstance(usage, _Usage)
    taken: list[int] = []
    left: list[dict[int, float]] = []
    while min(weeks.values()) < 98 and len(taken) < 20:  # 13 do it: a broken rule fails below
        monkeypatch.setattr(service, "_now", lambda: NOW + timedelta(minutes=2 * len(taken)))
        for slot, week in weeks.items():
            answer = usage.by_token[f"tok-{slot}"]
            assert isinstance(answer, dict)
            answer["seven_day"]["utilization"] = week
        source, slot, notes = _launch(work)
        assert source == "headroom" and slot is not None, notes
        left.append(dict(weeks))
        taken.append(slot)
        weeks[slot] = min(100.0, weeks[slot] + 10.0)
    # To the line in the order: 3 (resets in 10 h) at 60, 70, 80; 4 (48 h) at 72, 82; then 2.
    assert taken[:10] == [3, 3, 3, 4, 4, 2, 2, 2, 2, 2]
    assert left[10] == {2: 90.0, 3: 90.0, 4: 92.0}, "every one is past the line, none is spent"
    # Then the most left each time, a tie by the order, until all are at 100%.
    assert taken[10:] == [2, 3, 4]
    assert weeks == {2: 100.0, 3: 100.0, 4: 100.0}


def test_a_launch_passes_over_a_week_whose_five_hours_are_nearly_used(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The week resetting in 5 hours has its five hours 70% used: an agent there would stall
    within the hour, so the launch takes the next week, and says why."""
    _accounts(monkeypatch, {2: ("max 5x", 5.0, 10.0, 30), 3: ("max 5x", 70.0, 10.0, 5)})
    _person_on_the_plain_claude()
    settings_service.set_value("accounts.prefer", "reset-soonest")
    assert _launch(work)[:2] == ("headroom", 3)  # rc's reset-soonest takes it all the same
    settings_service.set_auto_usage(True)
    source, slot, notes = _launch(work)
    assert (source, slot) == ("headroom", 2), notes
    assert any(
        "(account 3's five hours are nearly used · its week resets " in note for note in notes
    ), notes


# --------------------------------------------------------------------------- a hand-over


def test_a_hand_over_with_the_tick_on_goes_to_the_soonest_week_of_the_rest(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The agent leaves a full account 2 (the hook's automatic hand-over): rc sends it to the
    account with the most room, the tick to the week that resets in 20 hours."""
    _accounts(
        monkeypatch,
        {
            2: ("max 5x", 95.0, 50.0, 96),
            3: ("max 5x", 0.0, 0.0, 120),
            4: ("max 5x", 0.0, 40.0, 20),
        },
    )
    _person_on_the_plain_claude()

    def target() -> service.AccountChoice:
        return service.choose_for_handover(role="coder", project=work, exclude=[2], automatic=True)

    assert _slot(target()) == 3
    settings_service.set_auto_usage(True)
    moved = target()
    assert _slot(moved) == 4, moved.notes
    assert any("(its week resets in 20h with 60% left · fair share 1/1)" in n for n in moved.notes)


# --------------------------------------------------------------------------- across agents


@pytest.mark.parametrize("in_app", [False, True])
def test_the_pick_across_agents_takes_the_soonest_week_and_names_the_tick(
    fake_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    in_app: bool,
) -> None:
    """With no balance to weigh (the cross-agent hand-off), the tick orders as reset-soonest
    does, and the note names the tick: in words in the app (R13)."""
    _accounts(monkeypatch, {2: ("max 5x", 0.0, 0.0, 96), 3: ("max 5x", 0.0, 30.0, 10)})
    if in_app:
        prog.enter_app()
        request.addfinalizer(prog.leave_app)

    def pick() -> service.AgentPick:
        return service.choose_any(live=True, which=lambda binary: f"/opt/bin/{binary}")

    def slot(picked: service.AgentPick) -> int | None:
        return picked.account.slot if picked.account is not None else None

    assert slot(pick()) == 2
    settings_service.set_auto_usage(True)
    picked = pick()
    assert slot(picked) == 3, picked.notes
    said = " (automatic usage management)" if in_app else " (auto_usage = true)"
    assert picked.notes[-1].endswith(
        f"account 3's week resets first of those under the 85%-used line{said}"
    ), picked.notes


def test_a_hand_over_across_agents_weighs_a_kimi_plans_month_and_a_launch_the_order(
    fake_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Claude Code account whose week resets in 5 days, and a Kimi Code account with no week
    whose month resets in 2: with the tick on, a hand-over across agents goes to Kimi Code,
    while a launch that names no agent runs the first in the order. The page numbers each first
    of its agent's, and the line names the account the launch takes; Kimi Code's first in the
    order, that is its own. Off, or with ``prefer = "reset-soonest"``, a plan with no week has
    no reset to compare, as before."""
    _accounts(monkeypatch, {2: ("max 5x", 0.0, 10.0, 120)})
    claude = service.http_get
    kimi = _kimi_slot("one", expires_at=NOW + timedelta(days=30))
    _enable(kimi)
    usages = _usages(0.05, month=0.2, now=NOW)
    usages["usages"]["limit_month_total"]["reset_time"] = (NOW + timedelta(days=2)).isoformat()
    api = _Kimi({"kimi-test-access-one": usages})

    def fetch(url: str, headers: Mapping[str, str], timeout: float) -> Any:
        return (api if ".kimi." in url else claude)(url, headers, timeout)

    monkeypatch.setattr(service, "http_get", fetch)

    def which(binary: str) -> str:
        return f"/opt/bin/{binary}"

    def rungs() -> list[tuple[str | None, int | None]]:
        picks = [
            service.agent_pick(which=which),
            service.choose_any(live=True, which=which),
        ]
        return [(p.agent, p.account.slot if p.account is not None else None) for p in picks]

    assert rungs() == [("claude-code", 2)] * 2
    settings_service.set_value("accounts.prefer", "reset-soonest")
    assert rungs() == [("claude-code", 2)] * 2
    settings_service.set_auto_usage(True)
    assert rungs() == [("claude-code", 2), ("kimi", kimi.slot)]
    across = service.choose_any(live=True, which=which)
    assert "'s month window resets first of those under" in across.notes[-1]

    def read_page() -> service.AutoUsage:
        accounts = service.list_accounts()
        read = service.cached_usage_with_trends(accounts, now=NOW)
        figures = {key: got[0] for key, got in read.items()}
        return service.read_auto_usage(
            service.describe_all(accounts), figures, now=NOW, which=which
        )

    page = read_page()
    assert page.places[("claude-code", 2)].place == page.places[("kimi", kimi.slot)].place == 1
    assert page.line.startswith("Using slot2@example.com first: its week resets "), page.line
    service.move(service.ref_for(kimi), "top")
    assert rungs() == [("kimi", kimi.slot)] * 2
    page = read_page()
    accounts = service.list_accounts()
    named = service.display_labels(
        [s for s in service.describe_all(accounts) if s.account.agent == "kimi"]
    ).get(kimi.slot) or core.default_label(kimi.slot)
    assert page.line.startswith(f"Using {named} first: its month window resets "), page.line


# --------------------------------------------------------------------------- the page's line


@pytest.mark.parametrize("five_hours", [5.0, 70.0], ids=["roomy", "five-hours-70"])
@pytest.mark.parametrize("soonest", ["claude-code", "codex"])
@pytest.mark.parametrize("ranked", ["claude-code", "codex"])
def test_the_pages_line_names_the_account_a_launch_that_names_no_agent_takes(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    ranked: str,
    soonest: str,
    five_hours: float,
) -> None:
    """A Claude Code account and a Codex one, either first in the order, one week resetting in
    10 hours and the other in 50, the sooner one's five hours nearly used or not: such a launch,
    resolved as a spawn resolves it, runs the first in the order, whatever resets soonest. The
    line names the account it takes, and each account is first of its own agent's."""
    _installed(monkeypatch, claude="/bin/claude", codex="/bin/codex")
    accounts = {"claude-code": _claude("c@example.com"), "codex": _codex("x@example.com")}
    service.move(str(accounts[ranked].slot), "top")
    assert service.list_accounts()[0].agent == ranked
    keyed = {
        account_key(account): ClaudeUsage(
            available=True,
            session_percent=five_hours if agent == soonest else 5.0,
            session_resets_at=NOW + timedelta(hours=3),
            week_percent=20.0,
            week_resets_at=NOW + timedelta(hours=10 if agent == soonest else 50),
            fetched_at=NOW,
        )
        for agent, account in accounts.items()
    }

    def read(asked: Iterable[ClaudeAccount], **_: Any) -> dict[int, ClaudeUsage]:
        return {account.slot: keyed[account_key(account)] for account in asked}

    monkeypatch.setattr(service, "cached_usage", read)
    monkeypatch.setattr(service, "read_usage", read)
    settings_service.set_auto_usage(True)

    chosen = agent_launch.resolve("coder")
    made = service.choose(
        None, role="coder", project=work, agent=chosen.adapter.id, pick=chosen.pick
    )
    assert made.account is not None and made.account.agent == ranked

    statuses = [s for s in service.describe_all(service.list_accounts()) if s.signed_in]
    page = service.read_auto_usage(statuses, keyed, now=NOW)
    named = service.display_labels_by_account(statuses)[account_key(made.account)]
    assert page.line.startswith(f"Using {named} first"), page.line
    nearly = five_hours == 70.0 and soonest == ranked
    assert ("nearly used" in page.line) is nearly, page.line
    assert {page.places[account_key(account)].place for account in accounts.values()} == {1}


def test_the_pages_line_names_the_account_a_launch_takes_and_passes_over_a_held_one(
    fake_home: Path,
    work: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Accounts page's line (``read_auto_usage``, on the page's readings by account, #106)
    names the account a launch takes. A slot no automatic pick may take (a Kimi-backed one not
    opted in: ``core.auto_selectable``) is left out of both, so the line never names an account
    the launch would not run on."""
    _owners_shape(monkeypatch)
    settings_service.set_auto_usage(True)
    accounts = service.list_accounts()
    statuses = service.describe_all(accounts)

    def line() -> str:
        read = service.cached_usage_with_trends(accounts, now=NOW)
        return service.read_auto_usage(statuses, {key: got[0] for key, got in read.items()})[1]

    assert _launch(work)[:2] == ("headroom", 4)
    assert line().startswith("Using slot4@example.com first: its week resets in 10h"), line()
    monkeypatch.setattr(core, "auto_selectable", lambda account: account.slot != 4)
    assert _launch(work)[:2] == ("headroom", 3)
    assert line().startswith("Using slot3@example.com first: its week resets "), line()
