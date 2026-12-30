"""One model for every agent (UM1): what an agent runs is read off its own record of its replies,
and nothing else judges its account (``AgentModelList.wrote``).

Found by Kimi Code's native test in CI: its ``SessionStart`` names the home's *default* model, and
rlx took that for what the session ran. The agent, on the chosen model, was put back, and the page
said that its account could not run it. Here with the stand-ins of ``tests.one_model_turns``."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from aisquare.core.agent_adapters import get_adapter
from aisquare.core.agent_adapters.types import AgentModelList
from aisquare.core.store import store_session
from aisquare.models import ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import Fleet, fleet_of
from tests.one_model_turns import Turns
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import FakeTmux
from tests.test_kimi_agent_defaults import K28, K31, _account
from tests.test_kimi_cli_accounts import kimi_on_path  # noqa: F401 - fixture, by name
from tests.test_one_model_other_agents import _codex, _state, _to_the_agent

ASTRA, SOL = "gpt-6.3-astra", "gpt-6.2-sol"
NOW = datetime(2026, 12, 30, 12, tzinfo=UTC)

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture
def fleet(
    tmux: FakeTmux,
    claude_on_path: Path,
    codex_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    project: ProjectInfo,
    monkeypatch: pytest.MonkeyPatch,
) -> Fleet:
    """Its panes draw Claude Code's box: what another agent's shows is not looked at here."""
    monkeypatch.setattr(fleet_service, "quiet_prompt_refusal", lambda *args, **kwargs: None)
    monkeypatch.setattr(fleet_service, "loses_its_mode", lambda *args, **kwargs: None)
    return fleet_of(tmux, project, monkeypatch)


HOMES: dict[str, tuple[str, str, Callable[[], Any], str]] = {
    # the agent's model, the choice, its account, and what its home starts on by itself
    "codex": (SOL, ASTRA, lambda: _codex(ASTRA, SOL), ASTRA),
    "kimi": (K31, K28, lambda: _account(K31, K28), K31),
    "kimi, a default of its own": (K31, K28, lambda: _account(K31, K28), "native-fixture"),
    "kimi, whose default is the choice": (K31, K28, lambda: _account(K31, K28), "kimi-for-coding"),
}


class Due:
    """An agent of one of :data:`HOMES`, due for the choice, and another beside it."""

    def __init__(self, fleet: Fleet, home: str) -> None:
        self.fleet = fleet
        self.had, self.choice, account, default = HOMES[home]
        self.account = account()
        self.turns = Turns(fleet, self.account, default=default)
        self.agent = self.account.agent
        self.label, self.second = self.spawn(), self.spawn()
        effort = "high" if self.agent == "codex" else None
        fleet.tick(self.choice, effort, agent=self.agent)
        self.line()
        fleet.later()

    def spawn(self) -> str:
        label = self.turns.spawn(account=str(self.account.slot), model=self.had)
        self.turns.turn(label, self.had)
        return label

    def line(self) -> str:
        rows = one_model.read_rows([self.agent])
        return next(row.line for row in rows if row.agent == self.agent)

    def on(self) -> str:
        """The model its window was last started on."""
        given = _to_the_agent(self.fleet)
        return next(model for model in (self.had, self.choice) if model in given)

    def rests(self) -> None:
        """Hours of turns and looks: nothing is restarted."""
        for _ in range(5):
            before = self.fleet.row(self.label).id
            assert self.fleet.work() == 0
            assert self.fleet.row(self.label).id == before
            self.turns.turn(self.label, self.on())
            self.fleet.later(3600)


@pytest.mark.parametrize("home", HOMES)
def test_an_agent_is_switched_once_and_its_own_record_says_so(fleet: Fleet, home: str) -> None:
    due = Due(fleet, home)
    assert fleet.work() == 1 and due.on() == due.choice
    assert _state(due.label) == "started", "it has not said a word"
    due.turns.turn(due.label, due.choice)
    assert _state(due.label) == "on"
    assert fleet.work() == 1, "its account runs it: the next one follows"
    assert fleet.row(due.second).spawned_by == one_model.SPAWNER
    due.turns.turn(due.second, due.choice)
    due.rests()
    assert due.line().startswith("2 agents run "), due.line()


@pytest.mark.parametrize("home", HOMES)
def test_an_account_that_runs_another_sends_it_back_once(fleet: Fleet, home: str) -> None:
    """Whatever its start said: one whose home starts on the choice too."""
    due = Due(fleet, home)
    assert fleet.work() == 1
    due.turns.turn(due.label, due.had)
    assert _state(due.label) == "back"
    assert fleet.work() == 1 and due.on() == due.had
    due.turns.turn(due.label, due.had)
    assert _state(due.label) == "cannot"
    assert _state(due.second) == "cannot", "and no other is tried there"
    due.rests()
    assert "cannot use" in due.line()


@pytest.mark.parametrize("home", HOMES)
def test_unticked_before_its_first_reply_it_still_goes_back_once(fleet: Fleet, home: str) -> None:
    """The move was rlx's: no agent stays on a model that nobody chose for it."""
    due = Due(fleet, home)
    assert fleet.work() == 1
    fleet.untick(due.agent)
    due.turns.turn(due.label, due.had)
    assert fleet.work() == 1 and due.on() == due.had
    due.turns.turn(due.label, due.had)
    due.rests()


@pytest.mark.parametrize("home", HOMES)
def test_unticked_one_that_runs_the_choice_stays_on_it(fleet: Fleet, home: str) -> None:
    due = Due(fleet, home)
    assert fleet.work() == 1
    fleet.untick(due.agent)
    due.turns.turn(due.label, due.choice)
    due.rests()


@pytest.mark.parametrize("home", HOMES)
def test_a_record_that_says_nothing_judges_nothing(
    fleet: Fleet, home: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The journal could not be read, or the agent's next version writes it in another way."""
    due = Due(fleet, home)
    assert fleet.work() == 1
    kind = get_adapter(due.agent)
    assert kind.model_list is not None
    monkeypatch.setattr(type(kind.model_list), "wrote", lambda *args: None)
    due.turns.turn(due.label, due.choice)
    assert _state(due.label) == "started"
    with store_session() as store:
        account = one_model._account(store, kind, due.account.slot)
    assert account is not None and account.can is None, "it can neither be said to nor not to"
    due.rests()


def test_what_a_home_starts_on_by_itself_is_no_word_of_an_agent(fleet: Fleet) -> None:
    """Nobody named a model for it, so rlx started it on K3.1 Pro, while its ``SessionStart``
    names the home's default: ticked in that moment, that model was taken for one it ran, and its
    first reply for the account's answer to it."""
    account = _account(K31, K28)
    turns = Turns(fleet, account, default="kimi-for-coding")
    label = turns.spawn(account=str(account.slot))
    turns.starts(label)
    fleet.tick(K28, None, agent="kimi")
    line = next(row for row in one_model.read_rows(["kimi"]) if row.agent == "kimi").line
    assert line == "1 agent switches when its turn ends."
    fleet.later()
    assert fleet.work() == 0
    with store_session() as store:
        assert one_model._agent(store, fleet.row(label)).moves == ()
    turns.turn(label, K31)
    line = next(row for row in one_model.read_rows(["kimi"]) if row.agent == "kimi").line
    assert line == "1 agent switches when its turn ends."
    assert fleet.work() == 1 and K28 in _to_the_agent(fleet)


@pytest.mark.parametrize("home", ["codex", "kimi"])
def test_a_restart_by_hand_where_the_list_lacks_the_choice_keeps_its_model(
    fleet: Fleet, home: str
) -> None:
    due = Due(fleet, home)
    fleet.untick(due.agent)
    fleet.later()
    fleet.tick("not-in-its-list", None, agent=due.agent)
    fleet.later()
    fleet_service.restart(fleet.project, due.label)
    assert due.had in _to_the_agent(fleet)


def test_a_codex_agent_whose_record_cannot_be_read_stays_where_it_is(fleet: Fleet) -> None:
    """Its rollout is gone, or another user's: nothing of what it runs is known, and its hooks'
    word is not taken for it. Neither it nor the other is stopped again."""
    due = Due(fleet, "codex")
    assert fleet.work() == 1

    def unreadable(file: Path, *records: dict[str, Any]) -> None:
        if file.is_file():
            file.unlink()
        file.mkdir(exist_ok=True)

    fleet.monkeypatch.setattr(due.turns, "_write", unreadable)
    for hour in range(6):
        due.turns.turn(due.label, [due.had, due.choice][hour % 2])
        assert fleet.session(due.label).state == "waiting"
        assert _state(due.label) == "started"
        assert fleet.work() == 0, hour
        fleet.later(3600)
    assert "cannot use" not in due.line()


def test_recommended_follows_a_newer_model_once_and_never_goes_back(fleet: Fleet) -> None:
    """The first of Codex's own list, whichever that is: each change of it switched every agent,
    and each change back as well (review of #1068)."""
    account = _codex(SOL, ASTRA)
    turns = Turns(fleet, account, default=SOL)
    fleet.tick("recommended", "high", agent="codex")
    fleet.later()
    slot = str(account.slot)
    label = turns.spawn(account=slot)
    turns.turn(label, SOL)
    assert _state(label) == "on"
    listed = (account.config_dir / "models_cache.json").read_text(encoding="utf-8")

    def first(model: str) -> None:
        data = json.loads(listed)
        for one in data["models"]:
            one["priority"] = 0 if one["slug"] == model else 1
        (account.config_dir / "models_cache.json").write_text(json.dumps(data), encoding="utf-8")

    first(ASTRA)
    assert fleet.work() == 0, "a list is no reply"
    turns.turn(label, SOL)
    assert fleet.work() == 0 and _state(label) == "started"
    turns.turn(turns.spawn(account=slot), ASTRA)
    before = fleet.row(label).id
    assert fleet.work() == 1 and fleet.row(label).id != before
    assert ASTRA in _to_the_agent(fleet)
    turns.turn(label, ASTRA)
    for change in range(6):
        now = [SOL, ASTRA][change % 2]
        first(now)
        if change < 2:
            turns.turn(turns.spawn(account=slot), now)
        fleet.later(9 * 3600)
        assert fleet.work() == 0, change
        turns.turn(label, ASTRA)


def test_a_list_that_changes_under_its_first_agent_does_not_send_it_back(fleet: Fleet) -> None:
    """Codex refreshes its list while it runs: that agent answers by what it was given."""
    account = _codex(SOL, ASTRA)
    turns = Turns(fleet, account, default=SOL)
    label = turns.spawn(account=str(account.slot), model="gpt-6.1-sol")
    turns.turn(label, "gpt-6.1-sol")
    fleet.tick("recommended", "high", agent="codex")
    fleet.later()
    assert fleet.work() == 1 and SOL in _to_the_agent(fleet)
    cache = account.config_dir / "models_cache.json"
    data = json.loads(cache.read_text(encoding="utf-8"))
    data["models"].reverse()
    for place, one in enumerate(data["models"]):
        one["priority"] = place
    cache.write_text(json.dumps(data), encoding="utf-8")
    turns.turn(label, SOL)
    assert fleet.work() == 0 and _state(label) == "started"
    line = next(row.line for row in one_model.read_rows(["codex"]) if row.agent == "codex")
    assert "cannot use" not in line


def test_the_board_names_the_model_a_kimi_agent_answered_by(fleet: Fleet) -> None:
    """Not its home's default, which is all that its start names."""
    due = Due(fleet, "kimi, a default of its own")
    assert fleet.session(due.label).model == K31.rpartition("/")[2]
    fleet.work()
    due.turns.turn(due.label, due.choice)
    assert fleet.session(due.label).model == K28.rpartition("/")[2]


# --- each agent's record -------------------------------------------------------------------------


def _list(agent: str) -> AgentModelList:
    models = get_adapter(agent).model_list
    assert models is not None
    return models


def _file(tmp_path: Path, *records: dict[str, Any]) -> Path:
    file = tmp_path / "records.jsonl"
    file.write_text("".join(json.dumps(one) + "\n" for one in records), encoding="utf-8")
    return file


def _iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def _asked(model: str, at: datetime = NOW, **more: Any) -> dict[str, Any]:
    """One request of Kimi Code's."""
    usage = {"inputOther": 1, "output": 1, "inputCacheRead": 0, "inputCacheCreation": 0}
    time = int(at.timestamp() * 1000)
    record = {"type": "usage.record", "agentId": "main", "model": model, "usage": usage}
    return {**record, "usageScope": "turn", "time": time, **more}


def _codex_record(kind: str, at: datetime = NOW, **payload: Any) -> dict[str, Any]:
    return {"timestamp": _iso(at), "type": kind, "payload": payload}


def _reply(model: str, at: datetime = NOW, **more: Any) -> dict[str, Any]:
    message = {"role": "assistant", "model": model, "content": []}
    return {"type": "assistant", "timestamp": _iso(at), "message": message, **more}


BEFORE, AFTER = NOW - timedelta(hours=1), NOW + timedelta(minutes=1)
SAID = _codex_record("response_item", type="message", role="assistant", content=[])
TOKENS = _codex_record("token_usage_record", usage={})
RECORDS: dict[str, tuple[str, list[dict[str, Any]], str | None]] = {
    "kimi, its newest request": ("kimi", [_asked(K31), _asked(K28, AFTER)], K28),
    "kimi, a request before it was started": ("kimi", [_asked(K31, BEFORE)], None),
    "kimi, one of its subagent's": ("kimi", [_asked(K31), _asked(K28, agentId="agent-0")], K31),
    "kimi, one for no turn": ("kimi", [_asked(K31), _asked(K28, usageScope="prediction")], K31),
    "codex, a turn that was answered": (
        "codex",
        [_codex_record("turn_context", model=ASTRA), SAID],
        ASTRA,
    ),
    "codex, by its tokens alone": (
        "codex",
        [_codex_record("turn_context", model=ASTRA), TOKENS],
        ASTRA,
    ),
    "codex, a turn that has only begun": (
        "codex",
        [
            _codex_record("turn_context", model=SOL),
            SAID,
            _codex_record("turn_context", AFTER, model=ASTRA),
            _codex_record("response_item", AFTER, type="message", role="user", content=[]),
        ],
        SOL,
    ),
    "codex, a turn the service refused": (
        "codex",
        [_codex_record("turn_context", model=ASTRA), _codex_record("event_msg", type="error")],
        None,
    ),
    "codex, a tool's answer alone": (
        "codex",
        [
            _codex_record("turn_context", model=ASTRA),
            _codex_record("response_item", type="function_call_output"),
        ],
        None,
    ),
    "codex, a turn before it was started": (
        "codex",
        [
            _codex_record("turn_context", BEFORE, model=SOL),
            {**SAID, "timestamp": _iso(BEFORE)},
        ],
        None,
    ),
    "claude code, its newest reply": (
        "claude-code",
        [_reply("claude-opus-5-6"), _reply("claude-sonnet-5-6", AFTER)],
        "claude-sonnet-5-6",
    ),
    "claude code, a reply before it was started": (
        "claude-code",
        [_reply("claude-opus-5-6", BEFORE)],
        None,
    ),
    "claude code, its subagent's": (
        "claude-code",
        [_reply("claude-opus-5-6"), _reply("claude-haiku-5-5", isSidechain=True)],
        "claude-opus-5-6",
    ),
}


@pytest.mark.parametrize("case", RECORDS)
def test_what_wrote_the_newest_reply(tmp_path: Path, case: str) -> None:
    agent, records, model = RECORDS[case]
    assert _list(agent).wrote(_file(tmp_path, *records), NOW - timedelta(minutes=1)) == model


@pytest.mark.parametrize("agent", ["claude-code", "codex", "kimi"])
def test_a_record_that_cannot_be_read_says_nothing(tmp_path: Path, agent: str) -> None:
    broken = tmp_path / "broken.jsonl"
    broken.write_bytes(b'\xff\xfe{"type":\n[]\n{"type": "usage.record"}\n')
    for file in (tmp_path / "none.jsonl", tmp_path, broken):
        assert _list(agent).wrote(file, NOW) is None


@pytest.mark.parametrize(
    ("agent", "choice", "runs"),
    [
        ("kimi", "kimi-code/k3.2-flash", "k3.2-flash"),
        ("codex", ASTRA, f"{ASTRA}-2026-12-01"),
        ("codex", f"openai/{ASTRA}", ASTRA),
        ("claude-code", "opus[1m]", "claude-opus-5-6"),
        ("claude-code", "claude-opus-5-6", "claude-opus-5-6-20261101"),
        ("claude-code", "claude-opus-5-6-20261101", "claude-opus-5-6"),
    ],
)
def test_a_model_named_in_two_ways_is_one_model(agent: str, choice: str, runs: str) -> None:
    assert _list(agent).meets(choice, runs, None)
