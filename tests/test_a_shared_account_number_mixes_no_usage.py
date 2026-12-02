"""A Claude Code account and a Codex account in one number never mix their usage (#106).

One ladder numbers every agent's accounts, so two agents' accounts share a number only after
a rollback to 0.9.2 (``tests/test_two_agents_accounts_in_one_number.py``). Where they do, rlx
read one account's usage for the other in its picks, holds and moves (tester-fb2's #6755,
reviewer-fb2's trace #6762). 0.10.2 carries STOP-GAPS on the paths that decide; 0.10.3 keys
every reading by agent and number.

Part one is the hub's condition 1, a DIFFERENTIAL test: with Claude Code's accounts alone (the
owner's own setup: four of them, no Codex account, Codex installed), every answer those paths
give is the one rc 7e33172d gave: the spawn's agent and account, each hand-over's pick and
whether there is one, the before-limit reading, the fair share and the signed-in answer, over
usage levels, plans, signed-out slots, live agents and the pick modes. The same scenarios ran
on rc's code (its ``line_reading`` called as its hooks called it, naming no agent), and its
answers are ``fixtures/slot_key/claude_code_only_rc_7e33172d.json``. Usage is read through the
real cache from a scripted endpoint (one token a slot), so each answer's request count is
compared too.

Part two mixes the agents on SHARED numbers: one test per path #6762 names, each failing on
rc. Codex's usage is scripted per account there (``cached_usage``, as
``tests/test_one_priority_order_across_agents.py`` scripts it), one reading per NUMBER for a
read of both agents' accounts, as the real one answers.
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
                    )
                )
    _settings(pick=scenario.pick, prefer=scenario.prefer, switch_at=SWITCH_AT)
    endpoint = _Usage(answers)
    monkeypatch.setattr(service, "_http_get", endpoint)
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


def _percents(readings: Mapping[int, ClaudeUsage]) -> dict[str, float | None]:
    return {str(slot): service.headroom_percent(r) for slot, r in sorted(readings.items())}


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
        live = {str(slot): dict(sorted(tiers.items())) for slot, tiers in balance.live.items()}
        asked(
            f"fair share {role}",
            {"tier": balance.tier, "live": dict(sorted(live.items())), "human": balance.human},
        )
    readings = service.cached_usage(claude)
    shares = service.usage_shares(claude, readings)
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


@pytest.mark.usefixtures("ticking")
def test_a_spawn_is_not_passed_over_a_codex_account_by_the_claude_code_reading_in_its_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(1) The spawn's agent rung: Codex 2 has room and is first in the order; Claude Code's
    account 2 is full. On rc one reading answered for both, Claude Code's, so Codex 2 read full
    and the spawn went to Claude Code's account 3. Now number 2 is not measured: Codex 2 keeps
    its place, the order decides, and the note says why."""
    codex = _codex()
    third = _claude()
    service.move(str(codex.slot), "top")
    _shared_with(codex)
    assert _order() == [(CODEX, 2), (CLAUDE, third.slot), (CLAUDE, 2)]
    _scripted(monkeypatch, {(CODEX, 2): 10.0, (CLAUDE, third.slot): 20.0, (CLAUDE, 2): 100.0})

    pick = service.agent_pick()

    assert pick.agent == CODEX
    assert pick.account is None and 2 not in pick.readings
    assert any("not measured" in note and "same number" in note for note in pick.notes)


@pytest.mark.usefixtures("ticking")
def test_a_spawn_carries_no_reading_of_another_agents_account_into_its_account_pick(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(1), the other way: Codex 3 is full and Claude Code's account 3 has room. On rc Codex 3
    read that room, was the pick, and handed the account rung that reading (``pick.readings``).
    Now the accounts ahead of number 3 alone are read, and none is carried for it."""
    first = _claude()
    codex = _codex()
    service.move(str(first.slot), "top")
    _shared_with(codex)
    assert _order() == [(CLAUDE, first.slot), (CODEX, codex.slot), (CLAUDE, codex.slot)]
    shared = codex.slot
    reads = _scripted(
        monkeypatch, {(CLAUDE, first.slot): 96.0, (CODEX, shared): 100.0, (CLAUDE, shared): 5.0}
    )

    pick = service.agent_pick()

    assert reads == [[(CLAUDE, first.slot)]], "no read holds both accounts in one number"
    assert pick.agent == CODEX and pick.account is None and shared not in pick.readings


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
    it in the order. On rc ``line_reading`` took the first account in number 2, the Codex one,
    which reads nothing here: the worker found no live reading and left the agent on a full
    account. Now it reads the agent's own account and moves it to account 3."""
    codex = _codex()
    service.move(str(codex.slot), "top")
    _shared_with(codex, token="tok-work")
    home = _claude(token="tok-home")
    assert codex.slot == 2 and home.slot == 3
    order = _order()
    assert order.index((CODEX, 2)) < order.index((CLAUDE, 2)), "Codex 2 first in its number"
    endpoint = _Usage({"tok-work": _payload("~95%", 2), "tok-home": _payload("low", 3)})
    monkeypatch.setattr(service, "_http_get", endpoint)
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
    the line, with Claude Code's account 2 FIRST in the order and under the line on record. On
    rc the hook read that Claude Code figure, said "back under the line" and started no worker,
    every turn end. Now it reads Codex 2, which the cache never holds, so it starts the worker,
    which reads Codex 2 over the line and moves the agent to Codex 3."""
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
    monkeypatch.setattr(service, "_http_get", _Usage({"tok-claude": payload}))
    on_record = service.cached_usage([claude])[claude.slot]  # on record, under the line
    assert on_record.available and (service.headroom_percent(on_record) or 100) < SWITCH_AT
    first = service.line_reading(claude.slot, switch_at=SWITCH_AT, on_record=True)
    assert first is not None and first.account.agent == CLAUDE and not first.over, (
        "the first account in number 2, Claude Code's, reads under the line on record"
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
    gave it another agent's figure. Without an agent named, the first account, as before."""
    claude = _claude(token="tok-2")
    monkeypatch.setattr(service, "_http_get", _Usage({"tok-2": _payload("~95%", claude.slot)}))

    assert service.line_reading(claude.slot, switch_at=SWITCH_AT, agent=CODEX) is None
    line = service.line_reading(claude.slot, switch_at=SWITCH_AT, agent=CLAUDE)
    assert line is not None and line.account.agent == CLAUDE and line.over
    unnamed = service.line_reading(claude.slot, switch_at=SWITCH_AT)
    assert unnamed is not None and unnamed.account.agent == CLAUDE


@pytest.mark.usefixtures("ticking")
def test_a_hand_over_across_agents_keeps_the_other_agents_account_in_the_leaving_number(
    machine: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(4) A Claude Code agent leaves its account 2 for another agent's. On rc the pick across
    excluded NUMBER 2, and with it Codex 2, the only Codex account: nothing to cross to."""
    codex = _codex()
    claude = _shared_with(codex)
    _scripted(monkeypatch, {(CODEX, codex.slot): 10.0, (CLAUDE, claude.slot): 100.0})

    pick = handoff.pick_across(CLAUDE, claude.slot)

    assert _slot_of(pick.account) == [CODEX, codex.slot]


@pytest.mark.usefixtures("ticking")
def test_a_limit_with_no_reset_may_cross_to_the_other_agents_account_in_the_leaving_number(
    machine: Path,
) -> None:
    """(4)'s gate, tester-handover's MINOR-1 (#6920): a Claude Code agent limited on its account
    2, the only Claude Code account signed in, with Codex 2 signed in. On rc the hook's and the
    phone's gate (``somewhere_across``) asked Codex's accounts by NUMBER 2, dropped Codex 2,
    and said no: no worker started, though the pick across would have taken Codex 2."""
    codex = _codex()
    claude = _shared_with(codex)
    _settings(cross_agent_handover=True)

    assert not service.somewhere_to_hand_over(claude.slot, agent=CLAUDE), "no own account left"
    assert handoff.somewhere_across(claude.slot, CLAUDE) is True
    assert handoff.somewhere_across(None, CLAUDE) is False, "not knowing the slot: two, as on rc"


@pytest.mark.usefixtures("ticking")
def test_a_signed_out_codex_account_is_no_hand_over_because_claude_code_is_signed_in_its_number(
    machine: Path,
) -> None:
    """(5) A Codex agent at a limit on Codex 3; Codex 2 is signed out, Claude Code's account 2
    signed in. On rc the signed-in NUMBERS of every agent said 2 was signed in, so the hook and
    the phone said there was somewhere to go, and started a worker that could only refuse."""
    signed_out = _codex(signed_in=False)
    _shared_with(signed_out)
    leaving = _codex()
    assert (signed_out.slot, leaving.slot) == (2, 3)

    assert service.somewhere_to_hand_over(leaving.slot, agent=CODEX) is False
    assert service.somewhere_to_hand_over(None, agent=CODEX) is False


@pytest.mark.usefixtures("ticking")
def test_the_fair_share_counts_no_codex_agents_on_a_claude_code_account_in_their_number(
    machine: Path, work: ProjectInfo
) -> None:
    """(6) Three Codex agents run on Codex 2. On rc they counted as live on Claude Code's
    account 2 too (rows counted by number), skewing its fair share."""
    codex = _codex()
    claude = _shared_with(codex)
    other = _claude()
    with store_session() as store:
        for n, agent in enumerate((CODEX, CODEX, CODEX, CLAUDE)):
            store.upsert_fleet_agent(
                FleetAgent(
                    id=f"agt_{n}",
                    project_id=work.id,
                    label=f"coder-{n}",
                    role="coder",
                    pane_id=f"%{n}",
                    cwd=work.root,
                    account_slot=codex.slot if agent == CODEX else other.slot,
                    agent=agent,
                    created_at=datetime.now(tz=UTC),
                )
            )
    claudes = [a for a in service.list_accounts() if a.agent == CLAUDE]
    assert claude.slot in [a.slot for a in claudes]

    assert dict(service.balance_for("coder", accounts=claudes).live) == {other.slot: {"normal": 1}}
    codexes = [a for a in service.list_accounts() if a.agent == CODEX]
    assert dict(service.balance_for("coder", accounts=codexes).live) == {codex.slot: {"normal": 3}}


@pytest.mark.usefixtures("ticking")
def test_a_sessions_account_is_its_own_agents_in_a_shared_number(
    machine: Path, work: ProjectInfo
) -> None:
    """The aside: a session's account read off its fleet row's number. On rc the first account
    in the number, Claude Code's, answered for a Codex agent's session too."""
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
