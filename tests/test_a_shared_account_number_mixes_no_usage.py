"""A Claude Code account and a Codex account in one number never mix their usage (#106).

One ladder numbers every agent's accounts, so two agents' accounts share a number only after
a rollback to 0.9.2 (``tests/test_two_agents_accounts_in_one_number.py``). Where they do, rlx
read one account's usage for the other in its picks, holds and moves (tester-fb2's #6755,
reviewer-fb2's trace #6762). 0.10.2 carried STOP-GAPS on the paths that decide (#739); 0.10.3
keys every reading, pick, hold, fair-share count, signed-in answer and limit mark by the
account's agent and number (``claude_accounts.AccountKey``), and the stop-gaps are gone (AC1).

Part one is the hub's condition 1, a DIFFERENTIAL test: with Claude Code's accounts alone (the
owner's own setup: four of them, no Codex account, Codex installed), every answer those paths
give is the one rc 7e33172d gave, and rc/0.10.3's base (ab6178bb, #739 in it) gave the same:
the spawn's agent and account, each hand-over's pick and whether there is one, the
before-limit reading, the fair share and the signed-in answer, over usage levels, plans,
signed-out slots, live agents and the pick modes. The same scenarios ran on rc's code (its
``line_reading`` called as its hooks called it, naming no agent), and its answers are
``fixtures/slot_key/claude_code_only_rc_7e33172d.json``. Usage is read through the real cache
from a scripted endpoint (one token a slot), so each answer's request count is compared too.
What 0.10.3 keys by agent and number is read back by number for that comparison: on a machine
of Claude Code's accounts alone, every key is Claude Code's.

Part two mixes the agents on SHARED numbers: for each path #6762 names, a test that fails on
rc/0.10.3's base, where #739's stop-gap (or the number alone) decided, and the #739 tests that
pin what its stop-gaps already got right. Codex's usage is scripted per account there
(``cached_usage``, as ``tests/test_one_priority_order_across_agents.py`` scripts it), one
reading per NUMBER for a read, as the real one answers: so a read that held both accounts of a
number would hand one of them the other's figure, and each test also proves no read does.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aisquare.core import claude_accounts as core
from aisquare.core.config import AccountsSettings, AppConfig, load_config, save_config
from aisquare.core.orchestrator import team_project
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, ClaudeUsage, FleetAgent, ProjectInfo, UsageWindow
from aisquare.services import claude_accounts as service
from aisquare.services import handoff
from aisquare.services import team as team_service
from tests.test_a_removed_slots_place_goes_with_it import ticking  # noqa: F401 - fixture
from tests.test_before_limit import (  # noqa: F401 - fixtures, by name
    _agent,
    _stop,
    _work,
    _worker,
    settled,
    started,
    switched,
)
from tests.test_claude_accounts import NOW
from tests.test_claude_accounts import _sign_in as _claude_sign_in
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_codex_accounts import _sign_in as _codex_sign_in
from tests.test_codex_before_limit import STOPPED, _at_its_prompt, _codex_slot, _Row
from tests.test_codex_before_limit import _worker as _codex_worker
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    clock,
    project,
    repo,
    tmux,
)
from tests.test_two_agents_accounts_in_one_number import _add_on_092, _drop_the_reserve
from tests.test_ui_shell import PRIVATE_SOCKET
from tests.test_usage_aware_accounts import _Usage

CLAUDE = core.AGENT
CODEX = "codex"
SWITCH_AT = 90
RC_ANSWERS = Path(__file__).parent / "fixtures" / "slot_key" / "claude_code_only_rc_7e33172d.json"


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectInfo:
    root = tmp_path / "repo"
    root.mkdir()
    monkeypatch.chdir(root)
    made = team_project(root)
    with store_session() as store:
        store.onboard_project(made)
    return made


@pytest.fixture
def installed(claude_on_path: Path, codex_on_path: Path) -> None:  # noqa: F811
    """Both agents' binaries on ``PATH`` (stand-ins), as the cross-agent rungs look for them."""


@pytest.fixture
def machine(fake_home: Path, installed: None) -> Path:
    """A store in place before any account is added, so the order is ranked as it is added."""
    with store_session():
        pass
    return fake_home


def _settings(**overrides: Any) -> None:
    config: AppConfig = load_config()
    config.accounts = AccountsSettings(**overrides)
    save_config(config)


# --------------------------------------------------------------------------- part one: the table

#: Each usage level: the five-hour window's percent and when it resets (hours from now, ``None``
#: for a limit that names no reset), and the week's percent. ``unread`` answers 401.
LEVELS: dict[str, tuple[float, float | None, float]] = {
    "low": (8.0, 3.0, 15.0),
    "~70%": (70.0, 2.0, 45.0),
    "~95%": (95.0, 1.0, 70.0),
    "limited, resets": (100.0, 2.0, 100.0),
    "limited, no reset": (100.0, None, 40.0),
}

#: A plan's sign-in: ``rateLimitTier`` and ``subscriptionType`` as Claude Code writes them.
PLANS = {
    "max 20x": ("default_claude_max_20x", "max"),
    "max 5x": ("default_claude_max_5x", "max"),
    "pro": ("default_claude_ai", "pro"),
}


@dataclass(frozen=True)
class Slot:
    """One Claude Code account: its usage level, plan, sign-in and live agents (their roles)."""

    level: str = "low"
    plan: str = "max 20x"
    signed: str = "in"
    """``in``; ``out``, never signed in; ``no token``, its identity kept and no credentials."""
    live: tuple[str, ...] = ()
    disabled: bool = False


@dataclass(frozen=True)
class Scenario:
    """Four accounts (slot 1 the plain ``~/.claude``, then 2-4) and the pick's settings."""

    slots: tuple[Slot, Slot, Slot, Slot]
    pick: str = "headroom"
    prefer: str = "priority"


def _all(slot: Slot) -> tuple[Slot, Slot, Slot, Slot]:
    return (slot, slot, slot, slot)


SCENARIOS: dict[str, Scenario] = {
    "all low, max 20x": Scenario(_all(Slot())),
    "all low, pick default": Scenario(_all(Slot()), pick="default"),
    "first ~70%, plans mixed": Scenario(
        (Slot("~70%"), Slot("low", "max 5x"), Slot("low", "pro"), Slot("~70%", "max 5x"))
    ),
    "first ~95%, over the line": Scenario(
        (Slot("~95%"), Slot("low", "max 5x"), Slot("~70%"), Slot("low", "pro"))
    ),
    "first limited with a reset": Scenario(
        (Slot("limited, resets"), Slot("~70%"), Slot("low", "pro"), Slot("~95%"))
    ),
    "first limited with no reset": Scenario(
        (Slot("limited, no reset"), Slot("~95%", "max 5x"), Slot("~70%", "pro"), Slot("low"))
    ),
    "every account over the line": Scenario(
        (
            Slot("~95%"),
            Slot("limited, resets", "max 5x"),
            Slot("limited, no reset", "pro"),
            Slot("~95%", "max 5x"),
        )
    ),
    "every account over the line, pick default": Scenario(
        (Slot("~95%"), Slot("limited, resets"), Slot("~95%"), Slot("limited, no reset")),
        pick="default",
    ),
    "signed-out slots": Scenario(
        (Slot("~95%"), Slot("low", signed="out"), Slot("low", signed="no token"), Slot("~70%"))
    ),
    "only one signed in": Scenario(
        (Slot("low", signed="out"), Slot("~70%"), Slot(signed="no token"), Slot(signed="out"))
    ),
    "an unreadable first account": Scenario(
        (Slot("unread"), Slot("~70%", "max 5x"), Slot("low", "pro"), Slot("low"))
    ),
    "a disabled account": Scenario(
        (Slot("~95%"), Slot("low", disabled=True), Slot("~70%", "pro"), Slot("low", "max 5x"))
    ),
    "live agents on every slot": Scenario(
        (
            Slot("low", live=("manager", "coder")),
            Slot("low", "max 5x", live=("coder", "coder", "tester")),
            Slot("~70%", "pro", live=("reviewer",)),
            Slot("low", live=()),
        )
    ),
    "live agents, first over the line": Scenario(
        (
            Slot("~95%", live=("manager", "coder", "coder")),
            Slot("low", live=("coder",)),
            Slot("~70%", "max 5x", live=("tester", "tester")),
            Slot("low", "pro", live=("coder",)),
        )
    ),
    "live agents, prefer reset-soonest": Scenario(
        (
            Slot("low", live=("coder",)),
            Slot("~70%", "max 5x", live=("coder", "reviewer")),
            Slot("low", "pro"),
            Slot("low", live=("manager",)),
        ),
        prefer="reset-soonest",
    ),
    "live agents, pick default": Scenario(
        (
            Slot("~95%", live=("coder", "coder")),
            Slot("low", "max 5x", live=("tester",)),
            Slot("low", "pro"),
            Slot("~70%", live=("manager",)),
        ),
        pick="default",
    ),
}


def _payload(level: str, slot: int, *, now: datetime = NOW) -> dict[str, Any] | int:
    """The endpoint's answer for ``level`` (401 for ``unread``) at ``now`` (the frozen clock's,
    unless a harness runs on the real one); each slot's week resets on a day of its own, so
    ``prefer = "reset-soonest"`` has an order to go by."""
    if level == "unread":
        return 401
    session, hours, week = LEVELS[level]
    resets = None if hours is None else (now + timedelta(hours=hours)).isoformat()
    week_resets = (now + timedelta(days=7 - slot, hours=slot)).isoformat()
    return {
        "five_hour": {"utilization": session, "resets_at": resets},
        "seven_day": {"utilization": week, "resets_at": week_resets},
        "seven_day_opus": None,
        "limits": [{"kind": "session", "percent": session, "severity": "normal"}],
    }


def _account_in(account: ClaudeAccount, slot: Slot, token: str) -> None:
    """Sign ``account`` in as ``slot`` says, its credentials carrying ``token``."""
    if slot.signed == "out":
        return
    tier, subscription = PLANS[slot.plan]
    _claude_sign_in(account, f"slot{account.slot}@example.com", tier=tier)
    path = core.credentials_path(account)
    if slot.signed == "no token":
        path.unlink()
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    data["claudeAiOauth"].update(accessToken=token, subscriptionType=subscription)
    path.write_text(json.dumps(data), encoding="utf-8")


def _machine(scenario: Scenario, of: ProjectInfo, monkeypatch: pytest.MonkeyPatch) -> _Usage:
    """The scenario's four Claude Code accounts, live agents and settings; the endpoint."""
    accounts = [core.default_account()] + [core.create_account() for _ in range(3)]
    answers: dict[str, dict[str, Any] | int] = {}
    agents = 0
    for account, slot in zip(accounts, scenario.slots, strict=True):
        token = f"tok-{account.slot}"
        _account_in(account, slot, token)
        answers[token] = _payload(slot.level, account.slot)
        if slot.disabled:
            service.set_disabled(str(account.slot), True)
        with store_session() as store:
            for role in slot.live:
                agents += 1
                store.upsert_fleet_agent(
                    FleetAgent(
                        id=f"agt_{agents}",
                        project_id=of.id,
                        label=f"{role}-{agents}",
                        role=role,
                        pane_id=f"%{agents}",
                        cwd=of.root,
                        account_slot=account.slot,
                        # A row from before adapters names no agent: Claude Code's, as every other.
                        agent=None if agents % 2 else CLAUDE,
                        created_at=datetime.now(tz=UTC),
                        # A project page opens its manager's pane, and asks this server for it.
                        tmux_socket=PRIVATE_SOCKET,
                    )
                )
    _settings(pick=scenario.pick, prefer=scenario.prefer, switch_at=SWITCH_AT)
    endpoint = _Usage(answers)
    monkeypatch.setattr(service, "http_get", endpoint)
    return endpoint


_CLOCK = re.compile(
    r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|\b\d{1,2}:\d{2}(?:\s?[ap]m)?\b", re.IGNORECASE
)


def _words(notes: Iterable[str]) -> list[str]:
    """Notes with each local clock reading masked: they are drawn in this machine's zone, and
    the fixture was recorded in another. Relative ages and every figure stay."""
    return [_CLOCK.sub("<clock>", note) for note in notes]


def _slot_of(account: ClaudeAccount | None) -> list[Any] | None:
    return None if account is None else [account.agent, account.slot]


def _numbers(keyed: Mapping[service.AccountKey, Any]) -> dict[int, Any]:
    """``keyed`` (by agent and number) by number, as rc recorded it: on a machine of Claude Code's
    accounts alone, every key is Claude Code's."""
    assert all(agent == CLAUDE for agent, _slot in keyed), sorted(keyed)
    return {slot: value for (_agent, slot), value in keyed.items()}


def _percents(readings: Mapping[service.AccountKey, ClaudeUsage]) -> dict[str, float | None]:
    return {
        str(slot): service.headroom_percent(r) for slot, r in sorted(_numbers(readings).items())
    }


def _answers(of: ProjectInfo, endpoint: _Usage) -> dict[str, Any]:
    """Every answer the paths #6762 names give on this machine, and the requests each cost."""
    out: dict[str, Any] = {}

    def asked(key: str, answer: Any) -> None:
        out[key] = {"answer": answer, "requests": len(endpoint.calls)}
        endpoint.calls.clear()

    def choice(made: service.AccountChoice) -> dict[str, Any]:
        return {
            "account": _slot_of(made.account),
            "source": made.source,
            "why": _words([made.why]),
            "notes": _words(made.notes),
        }

    def agent_pick(pick: service.AgentPick) -> dict[str, Any]:
        return {
            "agent": pick.agent,
            "account": _slot_of(pick.account),
            "notes": _words(pick.notes),
            "readings": _percents(pick.readings),
        }

    accounts = service.list_accounts()
    claude = [account for account in accounts if account.agent == CLAUDE]
    asked("signed in", sorted(service.signed_in_slots(accounts)))
    asked("usable", [_slot_of(account) for account in service.usable_accounts(accounts)])
    for role in ("coder", "manager", "tester"):
        # A launch nothing pins: the agent rung, then the account rung with its pick
        # (services.agent_launch.resolve, then services.fleet's choose(pick=…)).
        pick = service.agent_pick()
        made = service.choose(None, role=role, agent=pick.agent or CLAUDE, pick=pick)
        asked(f"launch {role}", {"pick": agent_pick(pick), "choice": choice(made)})
    asked("any agent", agent_pick(service.choose_any()))
    asked("any agent, live", agent_pick(service.choose_any(live=True, least_bad=False)))
    for leaving in (None, *(account.slot for account in claude)):
        asked(f"somewhere from {leaving}", service.somewhere_to_hand_over(leaving, agent=CLAUDE))
        asked(f"somewhere from {leaving}, any agent", service.somewhere_to_hand_over(leaving))
        asked(f"across from {leaving}", agent_pick(handoff.pick_across(CLAUDE, leaving)))
        asked(f"somewhere across from {leaving}", handoff.somewhere_across(leaving, CLAUDE))
        asked(f"own full from {leaving}", handoff.own_accounts_full(CLAUDE, leaving))
        if leaving is None:
            continue
        asked(
            f"room on record from {leaving}",
            service.room_on_record(leaving, switch_at=SWITCH_AT, agent=CLAUDE),
        )
        for automatic in (True, False):
            made = service.choose_for_handover(
                role="coder", project=of, exclude=(leaving,), automatic=automatic
            )
            asked(f"hand-over from {leaving}, automatic {automatic}", choice(made))
        for on_record in (True, False):
            # As services.hooks asks it: for the agent on the account, Claude Code's here.
            line = service.line_reading(
                leaving, switch_at=SWITCH_AT, on_record=on_record, agent=CLAUDE
            )
            asked(
                f"before limit on {leaving}, on record {on_record}",
                None
                if line is None
                else {
                    "account": _slot_of(line.account),
                    "used": line.used,
                    "over": line.over,
                    "lifts at": None if line.lifts_at is None else line.lifts_at.isoformat(),
                },
            )
    for role in ("coder", "manager", "tester"):
        balance = service.balance_for(role, accounts=claude)
        live = {
            str(slot): dict(sorted(tiers.items())) for slot, tiers in _numbers(balance.live).items()
        }
        asked(
            f"fair share {role}",
            {"tier": balance.tier, "live": dict(sorted(live.items())), "human": balance.human},
        )
    shares = _numbers(service.usage_shares(claude, service.usage_by_account(claude)))
    asked("shares", {str(slot): list(share) for slot, share in sorted(shares.items())})
    with store_session() as store:
        rows = store.live_fleet_agents()
    homes = {str(account.config_dir): account.slot for account in accounts}
    asked(
        "sessions' accounts",
        [homes.get(team_service.session_account(None, row.agent, row) or "") for row in rows],
    )
    return out


def _recorded() -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(RC_ANSWERS.read_text(encoding="utf-8"))
    return recorded


def _figures(value: Any) -> Any:
    """``value`` with every float to 9 significant digits, and nothing else changed: a fair
    share is a float sum whose LAST digit is the Python version's (3.12's ``sum`` compensates,
    3.11's does not: #739's CI on 3.11), not rlx's. Every other part is compared exactly."""
    if isinstance(value, float):
        return float(f"{value:.9g}")
    if isinstance(value, dict):
        return {key: _figures(each) for key, each in value.items()}
    if isinstance(value, list | tuple):
        return [_figures(each) for each in value]
    return value


def test_a_float_is_compared_to_nine_figures_and_nothing_else_is_rounded() -> None:
    """The figures 3.11 and 3.13 gave #739's CI agree; a share a digit apart does not, and
    neither does any word or count."""
    assert _figures({"s": [1.5799468287124951, 2.066084314470186]}) == _figures(
        {"s": (1.5799468287124954, 2.0660843144701864)}
    )
    assert _figures(1.57994683) != _figures(1.57994684)
    assert _figures({"n": 3, "note": "fair share 1/3", "over": True}) == {
        "n": 3,
        "note": "fair share 1/3",
        "over": True,
    }


def test_the_table_is_rcs_table() -> None:
    """Every scenario here has rc's answers recorded, and nothing recorded is left untested."""
    assert sorted(_recorded()) == sorted(SCENARIOS)


@pytest.mark.parametrize("name", sorted(SCENARIOS))
def test_with_claude_code_accounts_alone_every_answer_is_rcs(
    name: str, machine: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE DIFFERENTIAL TEST (the hub's condition 1): rc 7e33172d's answers, every one."""
    endpoint = _machine(SCENARIOS[name], work, monkeypatch)

    answers = _answers(work, endpoint)

    recorded = _recorded()[name]
    assert sorted(answers) == sorted(recorded)
    for key, answer in answers.items():
        assert _figures(answer) == _figures(recorded[key]), key


# ------------------------------------------------------------------- part two: shared numbers


def _scripted(
    monkeypatch: pytest.MonkeyPatch, used: Mapping[tuple[str, int], float]
) -> list[list[tuple[str, int]]]:
    """Each account's reading by (agent, number); a read answers one reading per NUMBER, the
    last account's in it, as ``cached_usage`` and ``read_usage`` do. The accounts of each read."""
    reads: list[list[tuple[str, int]]] = []

    def read(accounts: Iterable[ClaudeAccount], **_: Any) -> dict[int, ClaudeUsage]:
        listed = list(accounts)
        reads.append([(a.agent, a.slot) for a in listed])
        return {
            a.slot: ClaudeUsage(
                available=True,
                windows=(
                    UsageWindow(name="session", minutes=300, used_percent=used[(a.agent, a.slot)]),
                ),
            )
            for a in listed
        }

    monkeypatch.setattr(service, "cached_usage", read)
    monkeypatch.setattr(service, "read_usage", read)
    return reads


def _no_read_mixes_a_number(reads: Iterable[list[tuple[str, int]]]) -> bool:
    """Whether every read held each of its numbers once: one answer per number, so no account
    in it was given another agent's figure."""
    return all(len({slot for _agent, slot in read}) == len(read) for read in reads)


def _codex(*, signed_in: bool = True) -> ClaudeAccount:
    account = core.create_account(CODEX)
    if signed_in:
        _codex_sign_in(account.config_dir, f"codex{account.slot}@example.com")
    return account


def _claude(token: str | None = None) -> ClaudeAccount:
    account = core.create_account()
    _account_in(account, Slot(), token or f"tok-{account.slot}")
    return account


def _shared_with(codex: ClaudeAccount, token: str | None = None) -> ClaudeAccount:
    """A Claude Code account 0.9.2 adds after a rollback in ``codex``'s number (#100's repro):
    read unranked, last in the order."""
    _drop_the_reserve(codex)  # as a build before the reserve left it
    claude = _add_on_092()
    assert claude.slot == codex.slot, "0.9.2 took the Codex account's number"
    _account_in(claude, Slot(), token or f"tok-{claude.slot}")
    return claude


def _valid_now(account: ClaudeAccount) -> None:
    """``account``'s token good for seven hours from the real clock, not the frozen one."""
    path = core.credentials_path(account)
    data = json.loads(path.read_text(encoding="utf-8"))
    expires = datetime.now(tz=UTC) + timedelta(hours=7)
    data["claudeAiOauth"]["expiresAt"] = int(expires.timestamp() * 1000)
    path.write_text(json.dumps(data), encoding="utf-8")


def _order() -> list[tuple[str, int]]:
    return [(a.agent, a.slot) for a in service.list_accounts() if core.signed_in(a)]


def _later() -> datetime:
    """A reset two days on, by the real clock and the frozen one alike."""
    return max(datetime.now(tz=UTC), service._now()) + timedelta(days=2)


def _marked() -> dict[str, str]:
    """Every limit mark row in the store, key → value."""
    with store_session() as store:
        return store.list_meta("account_limit:")


# (1) the spawn's agent rung: each account in a shared number by its own reading.


@pytest.mark.usefixtures("ticking")
def test_a_spawn_measures_a_full_codex_account_in_a_shared_number_and_passes_it_over(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(1) Codex 2 is first in the order and full; Claude Code's account 2 behind it has room,
    and so does Claude Code's account 3. On rc (#739's stop-gap) number 2 was not measured and
    the order decided: the spawn went to the full Codex account. Now Codex 2 is measured by its
    own reading, over the line, and the spawn goes to the first account under it."""
    codex = _codex()
    third = _claude()
    service.move(str(codex.slot), "top")
    _shared_with(codex)
    assert _order() == [(CODEX, 2), (CLAUDE, third.slot), (CLAUDE, 2)]
    reads = _scripted(
        monkeypatch, {(CODEX, 2): 100.0, (CLAUDE, third.slot): 20.0, (CLAUDE, 2): 10.0}
    )

    pick = service.agent_pick()

    assert pick.agent == CLAUDE and _slot_of(pick.account) == [CLAUDE, third.slot]
    assert {key: service.headroom_percent(r) for key, r in pick.readings.items()} == {
        (CODEX, 2): 100.0,
        (CLAUDE, third.slot): 20.0,
        (CLAUDE, 2): 10.0,
    }
    assert not any("same number" in note for note in pick.notes), pick.notes
    assert _no_read_mixes_a_number(reads), reads


@pytest.mark.usefixtures("ticking")
def test_a_spawn_takes_a_roomy_codex_account_by_its_own_reading_in_a_shared_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(1), the other way: Codex 3 has room and Claude Code's account 3 is full. On rc the order
    decided number 3 unmeasured, so the account was left to the ladder with no reading. Now
    Codex 3 is the pick by its own reading, and the account rung takes it from that reading,
    with no second read."""
    first = _claude()
    codex = _codex()
    service.move(str(first.slot), "top")
    _shared_with(codex)
    shared = codex.slot
    assert _order() == [(CLAUDE, first.slot), (CODEX, shared), (CLAUDE, shared)]
    reads = _scripted(
        monkeypatch, {(CLAUDE, first.slot): 96.0, (CODEX, shared): 10.0, (CLAUDE, shared): 100.0}
    )

    pick = service.agent_pick()
    made = service.choose(None, role="coder", agent=CODEX, pick=pick)

    assert pick.agent == CODEX and _slot_of(pick.account) == [CODEX, shared]
    assert service.headroom_percent(pick.readings[(CODEX, shared)]) == 10.0
    assert service.headroom_percent(pick.readings[(CLAUDE, shared)]) == 100.0
    assert _slot_of(made.account) == [CODEX, shared] and made.source == "headroom"
    assert len(reads) == 2 and _no_read_mixes_a_number(reads), "the agent rung's reads alone"


@pytest.mark.usefixtures("ticking")
def test_the_account_rung_weighs_the_agents_own_reading_carried_from_the_agent_rung(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(1), the readings carried on (``AgentPick.readings``): Codex 3 full, Claude Code's account
    3 with room. On rc the order handed the spawn to Codex 3, unmeasured. Now the agent rung
    picks Claude Code's account 3 by its own 5 %, and the account rung weighs that very reading,
    keyed by agent and number, never Codex 3's 100 %."""
    first = _claude()
    codex = _codex()
    service.move(str(first.slot), "top")
    _shared_with(codex)
    shared = codex.slot
    reads = _scripted(
        monkeypatch, {(CLAUDE, first.slot): 96.0, (CODEX, shared): 100.0, (CLAUDE, shared): 5.0}
    )

    pick = service.agent_pick()
    made = service.choose(None, role="coder", agent=CLAUDE, pick=pick)

    assert pick.agent == CLAUDE and _slot_of(pick.account) == [CLAUDE, shared]
    assert _slot_of(made.account) == [CLAUDE, shared] and made.source == "headroom"
    assert len(reads) == 2 and _no_read_mixes_a_number(reads), reads


# (2) holds and moves: the agent's own account in its number.


@pytest.mark.usefixtures("ticking")
def test_the_before_limit_move_reads_the_agents_own_account_in_a_shared_number(
    fake_home: Path,
    work: ProjectInfo,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    started: list[list[str]],  # noqa: F811 - pytest resolves fixtures by NAME
    switched: list[dict[str, Any]],  # noqa: F811
) -> None:
    """(2) A Claude Code agent on its account 2, over the line, with a Codex account 2 ahead of
    it in the order. Before #739 ``line_reading`` took the first account in number 2, the Codex
    one, which reads nothing here: the worker found no live reading and left the agent on a
    full account. It reads the agent's own account and moves it to account 3 (#739's pin)."""
    codex = _codex()
    service.move(str(codex.slot), "top")
    _shared_with(codex, token="tok-work")
    home = _claude(token="tok-home")
    assert codex.slot == 2 and home.slot == 3
    order = _order()
    assert order.index((CODEX, 2)) < order.index((CLAUDE, 2)), "Codex 2 first in its number"
    endpoint = _Usage({"tok-work": _payload("~95%", 2), "tok-home": _payload("low", 3)})
    monkeypatch.setattr(service, "http_get", endpoint)
    _settings(before_limit="switch", switch_at=SWITCH_AT)
    _agent(work)  # Claude Code's, on account 2

    _stop(runner, work)
    _work(runner)

    assert started == [_worker()]
    assert len(switched) == 1, "moved before its limit"


@pytest.mark.usefixtures("ticking")
def test_the_before_limit_hook_decides_a_codex_agent_by_its_own_reading_in_a_shared_number(
    tmux: FakeTmux,  # noqa: F811 - pytest resolves fixtures by NAME
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    started: list[list[str]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(2), the hook's own read (``on_record``): a Codex agent at its turn end on Codex 2, over
    the line, with Claude Code's account 2 FIRST in the order and under the line on record.
    Before #739 the hook read that Claude Code figure, said "back under the line" and started
    no worker, every turn end. It reads Codex 2, which the cache never holds, so it starts the
    worker, which reads Codex 2 over the line and moves the agent to Codex 3 (#739's pin)."""
    _settings(before_limit="switch", switch_at=SWITCH_AT)
    full = _codex_slot("full@example.com", 92)
    # 0.9.2 took number 2 before anything here listed, and so ranked, Codex 2: unranked, the
    # two are listed as found, Claude Code's first, and the first listing ranks them so (#100
    # puts the newer one last only behind a rank the older one already has).
    claude = _shared_with(full, token="tok-claude")
    _valid_now(claude)  # this harness runs on the real clock, as Codex's rollouts are dated
    order = [(a.agent, a.slot) for a in service.list_accounts()]
    assert order.index((CLAUDE, 2)) < order.index((CODEX, 2)), "Claude Code's 2 listed first"
    row = _Row(project, full)  # spawned while Codex 2 is its agent's one account
    _at_its_prompt(tmux, row.pane, monkeypatch)
    roomy = _codex_slot("roomy@example.com", 15)
    payload = _payload("low", 2, now=datetime.now(tz=UTC))
    monkeypatch.setattr(service, "http_get", _Usage({"tok-claude": payload}))
    on_record = service.cached_usage([claude])[claude.slot]  # on record, under the line
    assert on_record.available and (service.headroom_percent(on_record) or 100) < SWITCH_AT
    first = service.line_reading(claude.slot, switch_at=SWITCH_AT, on_record=True)
    assert first is not None and first.account.agent == CLAUDE and not first.over, (
        "Claude Code's account 2 reads under the line on record"
    )
    row.write(STOPPED)
    runner = CliRunner()

    row.stop(runner)
    assert started == [_codex_worker(row)], "the hook looked at Codex 2, not Claude Code's 2"
    row.work(runner)

    moved = row.live()
    assert moved.id != row.id and moved.agent == CODEX and moved.account_slot == roomy.slot


def test_an_agent_with_no_account_in_its_number_has_no_reading_there(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(2), NIT-1 of #6910: a row of an agent with no account in its number (its account gone,
    another agent's added in the number) reads nothing, where the first account in the number
    gave it another agent's figure. Without an agent named, Claude Code's, as a row that names
    none is."""
    claude = _claude(token="tok-2")
    monkeypatch.setattr(service, "http_get", _Usage({"tok-2": _payload("~95%", claude.slot)}))

    assert service.line_reading(claude.slot, switch_at=SWITCH_AT, agent=CODEX) is None
    line = service.line_reading(claude.slot, switch_at=SWITCH_AT, agent=CLAUDE)
    assert line is not None and line.account.agent == CLAUDE and line.over
    unnamed = service.line_reading(claude.slot, switch_at=SWITCH_AT)
    assert unnamed is not None and unnamed.account.agent == CLAUDE


@pytest.mark.usefixtures("ticking")
def test_a_reading_that_names_no_agent_is_claude_codes_even_behind_a_codex_account(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(2) Codex 2 first in the order, Claude Code's account 2 behind it. On rc a read naming no
    agent took the FIRST account in the number, Codex 2's, and held or moved a row that names
    no agent (Claude Code's) by a Codex figure: here none, so no hold or move at all. Now it is
    Claude Code's account, over the line."""
    codex = _codex()
    service.move(str(codex.slot), "top")
    claude = _shared_with(codex, token="tok-2")
    assert _order()[0] == (CODEX, 2)
    monkeypatch.setattr(service, "http_get", _Usage({"tok-2": _payload("~95%", claude.slot)}))

    line = service.line_reading(2, switch_at=SWITCH_AT)

    assert line is not None and _slot_of(line.account) == [CLAUDE, 2] and line.over


@pytest.mark.usefixtures("ticking")
def test_a_limit_claude_codes_account_hit_holds_no_codex_agent_in_its_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(2) with (3): a Codex agent over the line on Codex 3; Codex 2 has room to go to; Claude
    Code's account 2 refused with a limit. On rc the mark was the NUMBER's: Codex 2 read as
    marked, so the hook's hold said no account had room (no worker, every turn end) and the
    hand-over counted Codex's own accounts full and crossed. Now the mark is Claude Code's
    account's alone."""
    codex = _codex()
    claude = _shared_with(codex)
    leaving = _codex()
    assert (codex.slot, claude.slot, leaving.slot) == (2, 2, 3)
    service.remember_limit(claude.slot, "session", _later())  # the hook's: Claude Code's

    assert service.room_on_record(leaving.slot, switch_at=SWITCH_AT, agent=CODEX)
    assert not handoff.own_accounts_full(CODEX, leaving.slot)
    assert not service.room_on_record(99, switch_at=SWITCH_AT, agent=CLAUDE), (
        "Claude Code's account 2 is still held to its own mark"
    )


# (3) limit marks: each account's own, by agent and number.


@pytest.mark.usefixtures("ticking")
def test_a_mark_from_before_0103_is_claude_codes_and_shuts_no_codex_account(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(3) A mark 0.10.2 left, ``account_limit:2:session``, names no agent: it is read as Claude
    Code's. On rc it shut every account numbered 2, so Codex 2 was skipped too and nothing was
    left to pick. Nothing rewrites the store."""
    codex = _codex()
    _shared_with(codex)
    _scripted(monkeypatch, {(CODEX, 2): 10.0, (CLAUDE, 2): 10.0})
    seeded = json.dumps({"until": _later().isoformat(), "at": NOW.isoformat(), "how": "refused"})
    with store_session() as store:
        store.set_meta("account_limit:2:session", seeded)

    pick = service.choose_any()

    assert _slot_of(pick.account) == [CODEX, 2], pick.notes
    assert any("skipped" in note and "session limit until" in note for note in pick.notes)
    assert list(service.limit_marks()) == [(CLAUDE, 2)]
    assert _marked() == {"account_limit:2:session": seeded}, "read as it is, not rewritten"


def test_a_new_mark_carries_its_agent_and_takes_the_place_of_claude_codes_old_one(
    machine: Path,
) -> None:
    """(3) ``account_limit:<agent>:<slot>:<window>``: Claude Code's next mark in a window takes
    the place of its mark from before 0.10.3 there, as one key replaced the last; a Codex mark
    in the same number is a row of its own."""
    until = _later()
    with store_session() as store:
        store.set_meta("account_limit:2:weekly", json.dumps({"until": "x", "at": "y"}))

    service.remember_limit(2, "Weekly", until)
    service.remember_limit(2, "weekly", until, agent=CODEX)

    assert sorted(_marked()) == [
        "account_limit:claude-code:2:weekly",
        "account_limit:codex:2:weekly",
    ]
    marks = service.limit_marks()
    assert sorted(marks) == [(CLAUDE, 2), (CODEX, 2)]
    assert [(m.agent, m.slot, m.window) for m in marks[(CODEX, 2)]] == [(CODEX, 2, "weekly")]


@pytest.mark.usefixtures("ticking")
def test_the_limit_hook_marks_the_codex_account_and_not_the_claude_code_one_in_its_number(
    machine: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(3) through the hook: a Codex agent on Codex 2 hits its weekly limit. Its mark is Codex
    2's; Claude Code's account 2 is still the pick of a Claude Code launch. On rc the mark was
    number 2's, and shut Claude Code's account 2 too."""
    from aisquare.models import TeamSession
    from aisquare.services import hooks

    codex = _codex()
    claude = _shared_with(codex)
    _scripted(monkeypatch, {(CODEX, 2): 10.0, (CLAUDE, 2): 10.0})
    now = datetime.now(tz=UTC)
    session = TeamSession(
        id="codex-limited",
        project_id=work.id,
        role="coder",
        started_at=now,
        last_seen_at=now,
        agent=CODEX,
        account=str(codex.config_dir),
    )
    with store_session() as store:
        store.upsert_session(session)
        store.upsert_fleet_agent(
            FleetAgent(
                id="agt_codex",
                project_id=work.id,
                label="coder-1",
                role="coder",
                agent=CODEX,
                binary="codex",
                pane_id="%9",
                session_id=session.id,
                cwd=work.root,
                account_slot=codex.slot,
                created_at=now - timedelta(hours=1),
            )
        )
    notice = core.LimitNotice(window="weekly", resets_at=_later())

    hooks._plan_hand_over(session.id, error="rate_limit", message=None, notice=notice)

    assert list(_marked()) == [f"account_limit:codex:{codex.slot}:weekly"]
    pick = service.choose_any(agents=[CLAUDE])
    assert _slot_of(pick.account) == [CLAUDE, claude.slot], pick.notes


# (4) the hand-over across agents: the leaving account by its agent and number.


@pytest.mark.usefixtures("ticking")
def test_a_hand_over_across_agents_keeps_the_other_agents_account_in_the_leaving_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(4) A Claude Code agent leaves its account 2 for another agent's. Before #739 the pick
    across excluded NUMBER 2, and with it Codex 2, the only Codex account: nothing to cross to.
    Now it leaves out Claude Code's account 2 alone (#739's pin)."""
    codex = _codex()
    claude = _shared_with(codex)
    _scripted(monkeypatch, {(CODEX, codex.slot): 10.0, (CLAUDE, claude.slot): 100.0})

    pick = handoff.pick_across(CLAUDE, claude.slot)

    assert _slot_of(pick.account) == [CODEX, codex.slot]


@pytest.mark.usefixtures("ticking")
def test_the_limit_the_leaving_account_hit_keeps_no_hand_over_off_the_codex_one_in_its_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(4) with (3), the case a limit really makes: Claude Code's account 2 refused, and its
    hook marked it. On rc the mark was number 2's, so the pick across skipped Codex 2 as
    "at a limit" and the agent had nowhere to cross to. Now Codex 2 is the pick."""
    codex = _codex()
    claude = _shared_with(codex)
    reads = _scripted(monkeypatch, {(CODEX, codex.slot): 10.0, (CLAUDE, claude.slot): 100.0})
    service.remember_limit(claude.slot, "session", _later())  # the hook's: Claude Code's
    _settings(cross_agent_handover=True)

    pick = handoff.pick_across(CLAUDE, claude.slot)

    assert _slot_of(pick.account) == [CODEX, codex.slot], pick.notes
    assert handoff.somewhere_across(claude.slot, CLAUDE) is True
    assert reads == [[(CODEX, codex.slot)]]


@pytest.mark.usefixtures("ticking")
def test_a_limit_with_no_reset_may_cross_to_the_other_agents_account_in_the_leaving_number(
    machine: Path,
) -> None:
    """(4)'s gate, tester-handover's MINOR-1 (#6920): a Claude Code agent limited on its account
    2, the only Claude Code account signed in, with Codex 2 signed in. Before #739 the hook's
    and the phone's gate (``somewhere_across``) asked Codex's accounts by NUMBER 2, dropped
    Codex 2, and said no: no worker started, though the pick across would have taken Codex 2
    (#739's pin)."""
    codex = _codex()
    claude = _shared_with(codex)
    _settings(cross_agent_handover=True)

    assert not service.somewhere_to_hand_over(claude.slot, agent=CLAUDE), "no own account left"
    assert handoff.somewhere_across(claude.slot, CLAUDE) is True
    assert handoff.somewhere_across(None, CLAUDE) is False, "not knowing the slot: two, as on rc"


# (5) signed in: each account by its own login.


@pytest.mark.usefixtures("ticking")
def test_a_signed_out_codex_account_is_no_hand_over_because_claude_code_is_signed_in_its_number(
    machine: Path,
) -> None:
    """(5) A Codex agent at a limit on Codex 3; Codex 2 is signed out, Claude Code's account 2
    signed in. Before #739 the signed-in NUMBERS of every agent said 2 was signed in, so the
    hook and the phone said there was somewhere to go, and started a worker that could only
    refuse (#739's pin)."""
    signed_out = _codex(signed_in=False)
    _shared_with(signed_out)
    leaving = _codex()
    assert (signed_out.slot, leaving.slot) == (2, 3)

    assert service.somewhere_to_hand_over(leaving.slot, agent=CODEX) is False
    assert service.somewhere_to_hand_over(None, agent=CODEX) is False


@pytest.mark.usefixtures("ticking")
def test_a_signed_out_codex_account_reads_signed_out_beside_a_signed_in_claude_code_one(
    machine: Path,
) -> None:
    """(5) Codex 2 signed out, Claude Code's account 2 signed in. On rc the signed-in answer was
    a set of numbers: the Accounts list said Codex 2 was signed in, and the machine default
    (rank 1, Codex 2 here) was the signed-out account. Now each account answers by its own
    login."""
    codex = _codex(signed_in=False)
    service.move(str(codex.slot), "top")
    claude = _shared_with(codex)
    shared = [a for a in service.list_accounts() if a.slot == 2]
    assert [a.agent for a in shared] == [CODEX, CLAUDE]

    statuses = service.describe_all(shared)

    assert [(s.account.agent, s.signed_in) for s in statuses] == [(CODEX, False), (CLAUDE, True)]
    assert service.signed_in_keys(shared) == {(CLAUDE, claude.slot)}
    assert _slot_of(service.preferred_account(shared)) == [CLAUDE, 2]
    assert _slot_of(service.machine_default()) == [CLAUDE, 2]


@pytest.mark.usefixtures("ticking")
def test_a_claude_code_agent_leaving_its_account_may_go_to_the_codex_one_in_its_number(
    machine: Path,
) -> None:
    """(5) asked of every agent's accounts (no agent named, as the phone's scan asks for a row
    that names none): a Claude Code agent leaving its account 2, and Codex 2 signed in. On rc
    the number 2 was left out whatever its agent, so there was nowhere to go. Now only Claude
    Code's account 2 is the one being left."""
    codex = _codex()
    claude = _shared_with(codex)

    assert service.somewhere_to_hand_over(claude.slot) is True
    assert service.somewhere_to_hand_over(claude.slot, agent=CLAUDE) is False
    assert service.somewhere_to_hand_over(codex.slot, agent=CODEX, leaving_agent=CLAUDE)


# (6) the fair share: each agent is load on its own account.


@pytest.mark.usefixtures("ticking")
def test_the_fair_share_counts_each_agent_on_its_own_account_in_a_shared_number(
    machine: Path, work: ProjectInfo
) -> None:
    """(6) Three Codex agents run on Codex 2, one Claude Code agent on Claude Code's account 2.
    On rc rows were counted by number, so a balance over both agents' accounts read FOUR on
    each account 2 (and one over Claude Code's alone only skipped the Codex rows by the
    stop-gap). Now each is counted on its own agent's account."""
    codex = _codex()
    claude = _shared_with(codex)
    other = _claude()
    with store_session() as store:
        for n, (agent, slot) in enumerate(
            ((CODEX, codex.slot), (CODEX, codex.slot), (CODEX, codex.slot), (CLAUDE, claude.slot))
        ):
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_{n}",
                    project_id=work.id,
                    label=f"coder-{n}",
                    role="coder",
                    pane_id=f"%{n}",
                    cwd=work.root,
                    account_slot=slot,
                    agent=agent,
                    created_at=datetime.now(tz=UTC),
                )
            )
    everything = service.list_accounts()
    reading = ClaudeUsage(
        available=True,
        windows=(UsageWindow(name="session", minutes=300, used_percent=10.0),),
    )

    balance = service.balance_for("coder", accounts=everything)

    seats = {
        (a.agent, a.slot): service.seat_of(a, reading, balance=balance).agents
        for a in everything
        if a.slot in (2, other.slot)
    }
    assert seats == {(CODEX, 2): 3, (CLAUDE, 2): 1, (CLAUDE, other.slot): 0}
    claudes = [a for a in everything if a.agent == CLAUDE]
    own = service.balance_for("coder", accounts=claudes)
    assert service.seat_of(claude, reading, balance=own).agents == 1


# The aside: a session's account is its own agent's.


@pytest.mark.usefixtures("ticking")
def test_a_sessions_account_is_its_own_agents_in_a_shared_number(
    machine: Path, work: ProjectInfo
) -> None:
    """The aside: a session's account read off its fleet row's number. Before #739 the first
    account in the number, Claude Code's, answered for a Codex agent's session too (#739's
    pin)."""
    codex = _codex()
    claude = _shared_with(codex)
    rows = [
        FleetAgent(
            id=f"agt_{agent}",
            project_id=work.id,
            label=f"coder-{n}",
            role="coder",
            pane_id=f"%{n}",
            cwd=work.root,
            account_slot=codex.slot,
            agent=agent,
            created_at=datetime.now(tz=UTC),
        )
        for n, agent in enumerate((CODEX, CLAUDE, None))
    ]

    homes = [team_service.session_account(None, row.agent, row) for row in rows]

    assert homes == [str(codex.config_dir), str(claude.config_dir), str(claude.config_dir)]


@pytest.mark.usefixtures("ticking")
def test_a_codex_session_on_a_number_only_claude_code_holds_is_never_its_account(
    machine: Path, work: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The aside: a Codex agent's row names number 2, where only Claude Code's account is (the
    Codex one removed). On rc the stop-gap fell back to the account in the number, Claude
    Code's, and the session was recorded under that home. Now no account of its agent is
    there, so it is read as a session nothing launched is (its home variable, then nothing)."""
    monkeypatch.delenv("CODEX_HOME", raising=False)
    claude = _claude()
    assert claude.slot == 2
    row = FleetAgent(
        id="agt_codex",
        project_id=work.id,
        label="coder-1",
        role="coder",
        pane_id="%1",
        cwd=work.root,
        account_slot=claude.slot,
        agent=CODEX,
        created_at=datetime.now(tz=UTC),
    )

    assert team_service.session_account(None, CODEX, row) is None
