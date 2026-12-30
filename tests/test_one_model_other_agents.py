"""One model for every agent (UM1) beyond Claude Code's own accounts: each agent's own list and
words, an account another company's models run on, and an agent rlx learns of later, which takes
part with its adapter alone."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import recorded_adapter, register, unregister
from aisquare.core.config import load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, FleetAgent, ProjectInfo
from aisquare.services import fleet as fleet_service
from aisquare.services import one_model
from tests import test_fleet_service as fleet_suite
from tests.one_model_fleet import OPUS, SONNET, Fleet, fleet_of
from tests.one_model_turns import Turns
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_codex_accounts import _sign_in as _codex_sign_in
from tests.test_ergo_provider import (  # noqa: F401 - `bridge`, a fixture, by name
    GLOBAL_ID,
    Bridge,
    _ergo_marked,
    bridge,
)
from tests.test_fleet_service import FakeTmux, _command
from tests.test_kimi_agent_defaults import K28, K31, _account, _models
from tests.test_kimi_cli_accounts import kimi_on_path  # noqa: F401 - fixture, by name
from tests.test_kimi_fleet import _kimi
from tests.test_third_agent_seams import SYNTHETIC_AGENTS

tmux = fleet_suite.tmux
clock = fleet_suite.clock
claude_on_path = fleet_suite.claude_on_path
repo = fleet_suite.repo
project = fleet_suite.project


@pytest.fixture
def fleet(
    tmux: FakeTmux, claude_on_path: Path, project: ProjectInfo, monkeypatch: pytest.MonkeyPatch
) -> Fleet:
    return fleet_of(tmux, project, monkeypatch)


def _codex(*slugs: str) -> ClaudeAccount:
    """A signed-in Codex account whose list holds ``slugs``, the first one its default."""
    account = accounts_core.create_account("codex")
    _codex_sign_in(account.config_dir, "dev@example.com")
    levels = [{"effort": level, "description": ""} for level in ("low", "medium", "high")]
    listed = [
        {
            "slug": slug,
            "display_name": slug.upper(),
            "priority": place,
            "visibility": "list",
            "supported_reasoning_levels": levels,
        }
        for place, slug in enumerate(slugs)
    ]
    if slugs:
        (account.config_dir / "models_cache.json").write_text(json.dumps({"models": listed}))
    return account


def _to_the_agent(fleet: Fleet) -> str:
    command = _command(fleet.tmux)
    return " ".join(command[command.index("--") + 1 :] if "--" in command else [])


def _state(label: str) -> one_model.State:
    with store_session() as store:
        looking = one_model._Looking(store, one_model._now())
        for row, kind in looking.rows():
            found = looking.look(row, kind)
            if row.label == label and found is not None:
                return found.state
    raise AssertionError(f"{label} is not looked at")


# --- Codex ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("on", ["account", "no list yet"])
def test_codex_starts_on_the_first_model_of_its_accounts_own_list(
    fleet: Fleet,
    codex_on_path: Path,  # noqa: F811
    on: str,
) -> None:
    account = _codex(*(("gpt-6.3-astra", "gpt-6.2-sol") if on == "account" else ()))
    fleet.tick("recommended", "medium", agent="codex")
    fleet.spawn(agent="codex", account=str(account.slot))
    given = _to_the_agent(fleet)
    assert ("gpt-6.3-astra" in given) is (on == "account"), given
    assert "medium" in given and "recommended" not in given


def test_a_codex_account_whose_list_lacks_the_model_is_said_and_not_asked(
    fleet: Fleet,
    codex_on_path: Path,  # noqa: F811
) -> None:
    account = _codex("gpt-6.2-sol")
    fleet.tick("gpt-6.3-astra", "high", agent="codex")
    receipt = fleet_service.spawn(
        fleet.project, "coder", worktree=False, agent="codex", account=str(account.slot)
    )
    assert "gpt-6.3-astra" not in _to_the_agent(fleet)
    assert any("cannot use gpt-6.3-astra" in note for note in receipt.notes), receipt.notes
    assert _state(receipt.agent.label) == "cannot"


def test_each_agent_has_its_own_tick(fleet: Fleet, codex_on_path: Path) -> None:  # noqa: F811
    """No model runs on two agents: Codex's choice is no Claude Code agent's."""
    account = _codex("gpt-6.3-astra")
    fleet.tick("gpt-6.3-astra", "high", agent="codex")
    fleet.spawn(model="sonnet", effort="low")
    assert fleet.launched() == ("sonnet", "low")
    fleet.spawn(agent="codex", account=str(account.slot))
    assert "gpt-6.3-astra" in _to_the_agent(fleet)


def _put_back(fleet: Fleet, row: FleetAgent) -> str:
    """``row``'s agent, switched and then found on an account without the model: what its
    replacement is started with."""
    kind = recorded_adapter(row.agent)
    assert kind is not None
    began = fleet_service.started_on(row, None)
    with store_session() as store:
        held = one_model.standing(store, kind, now=fleet.now())
        cannot = one_model._Account(
            held.since.isoformat(), can=False, label=row.label, row=row.id, against=""
        )
        was = one_model._Was(began.model, began.effort)
        tried = one_model._Agent(row.id, moves=(cannot.moment,), tried=cannot.moment, was=was)
        one_model._keep(store, row, lambda _: tried)
        slot = row.account_slot if row.account_slot is not None else one_model._plain(kind)
        one_model._keep_account(store, kind, slot, cannot)
    fleet_service.restart(fleet.project, row.label, fresh=True)
    return _to_the_agent(fleet)


@pytest.mark.parametrize("model", ["gpt-6.2-sol", None])
@pytest.mark.parametrize("effort", ["low", None])
def test_a_codex_agent_is_put_back_on_what_it_was_started_with_and_no_more(
    fleet: Fleet,
    codex_on_path: Path,  # noqa: F811
    model: str | None,
    effort: str | None,
) -> None:
    """One started with no effort is given none: the choice's is not left on it."""
    account = _codex("gpt-6.3-astra", "gpt-6.2-sol")
    row = fleet.spawn(agent="codex", account=str(account.slot), model=model, effort=effort)
    began = _to_the_agent(fleet)
    assert ("gpt-6.2-sol" in began, "model_reasoning_effort" in began) == (
        model is not None,
        effort is not None,
    )
    fleet.tick("gpt-6.3-astra", "high", agent="codex")
    fleet.later()
    given = _put_back(fleet, row)
    assert ("gpt-6.2-sol" in given, "model_reasoning_effort" in given) == (
        model is not None,
        effort is not None,
    ), given
    assert "gpt-6.3-astra" not in given and "high" not in given


# --- Kimi Code -----------------------------------------------------------------------------------


def test_a_kimi_agent_is_put_back_on_the_model_it_was_started_on(
    fleet: Fleet,
    kimi_on_path: Path,  # noqa: F811
) -> None:
    account = _account(K31, K28)
    row = fleet.spawn(agent="kimi", account=str(account.slot))
    assert _models(_command(fleet.tmux)) == [K31], "rlx's own default for it"
    fleet.tick(K28, None, agent="kimi")
    fleet.later()
    _put_back(fleet, row)
    assert _models(_command(fleet.tmux)) == [K31]
    back = fleet.row(row.label).launch_spec
    assert back is not None and back.model is None, "nobody's pick, as before"


def test_kimi_code_starts_on_the_chosen_model_and_is_given_no_effort(
    fleet: Fleet,
    kimi_on_path: Path,  # noqa: F811
) -> None:
    account = _account(K31, K28)
    fleet.tick(K28, None, agent="kimi")
    fleet.spawn(agent="kimi", account=str(account.slot))
    assert _models(_command(fleet.tmux)) == [K28]
    assert "effort" not in " ".join(_command(fleet.tmux))


# --- a start that was cut off --------------------------------------------------------------------


@pytest.mark.parametrize("first_prompt", ["argv", "type"])
@pytest.mark.parametrize("agent", ["codex", "kimi"])
def test_the_window_of_a_start_that_was_cut_off_is_told_by_the_agents_own_session(
    fleet: Fleet,
    codex_on_path: Path,  # noqa: F811
    kimi_on_path: Path,  # noqa: F811
    agent: str,
    first_prompt: Any,
) -> None:
    """rlx was killed between that window and its row. Its command names the session as the agent
    does, which need not be the board's id for it, and the start itself only by the file of a
    first message that is not typed: left open, it ran a second copy of the agent, on no list."""
    config = load_config()
    config.fleet.first_prompt = first_prompt
    save_config(config)
    kimi = agent == "kimi"
    first, chosen = (K31, K28) if kimi else ("gpt-6.2-astra", "gpt-6.2-sol")
    account = _account(first, chosen) if kimi else _codex(first, chosen)
    patch = fleet.monkeypatch  # the panes draw Claude Code's box: the two that read another's
    patch.setattr(fleet_service, "quiet_prompt_refusal", lambda *args, **kwargs: None)
    patch.setattr(fleet_service, "loses_its_mode", lambda *args, **kwargs: None)
    fleet.a_killed_worker_is_gone()
    fleet.tmux.box_at_once = True
    turns = Turns(fleet, account, default=first)
    where: dict[str, Any] = {"agent": agent, "account": str(account.slot)}
    row = turns.turn(fleet.spawn(**where).label, first)
    fleet.spawn(**where)  # tmux's server runs on
    fleet.tick(chosen, None, agent=agent)
    one_model.read_rows([agent])
    fleet.later()

    def dies(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    with patch.context() as patched:
        patched.setattr(fleet_service, "_record", dies)
        patched.setattr(fleet_service, "_unmark_handing_over", lambda session: None)
        with pytest.raises(KeyboardInterrupt):
            fleet.work()
    [stray] = fleet.strays()
    fleet.work()
    assert stray in fleet.tmux.killed and fleet.strays() == []
    back = fleet.row(row.label)
    assert back.id != row.id and back.session_id == row.session_id, "and it is back, once"


# --- a Claude Code account on another company's models -------------------------------------------


@pytest.mark.parametrize(("backed", "runs"), [(_kimi, "k3.1-pro"), (_ergo_marked, GLOBAL_ID)])
def test_a_claude_code_account_on_another_provider_keeps_its_own_model(
    fleet: Fleet,
    bridge: Bridge,  # noqa: F811
    backed: Callable[[ClaudeAccount], ClaudeAccount],
    runs: str,
) -> None:
    """On Kimi, and on Amazon Ergo."""
    account = backed(accounts_core.create_account())
    plain = fleet.spawn(account=str(account.slot))
    before = _command(fleet.tmux)
    fleet.tick("opus", "high")
    fleet.later()
    label = fleet.spawn(account=str(account.slot)).label
    assert "opus" not in _command(fleet.tmux)
    assert ("--model" in _command(fleet.tmux)) == ("--model" in before)
    assert _state(label) == _state(plain.label) == "own"
    fleet.turn(label, runs)
    assert fleet.work() == 0
    name = accounts_core.label(account)
    assert fleet.line() == f"2 agents on {name} keep that account's own model."


# --- an agent rlx learns of later ----------------------------------------------------------------


@pytest.fixture
def later_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Any]:
    """An agent no shared code names, on the PATH: the synthetic one that brings a list."""
    from tests import fakebin

    adapter = next(one for each in SYNTHETIC_AGENTS if (one := each()).model_list is not None)
    monkeypatch.delenv(adapter.home_env, raising=False)
    script = fakebin.executable_fake(
        tmp_path / "later-bin", adapter.binary, windows="set /p line=", posix="read line"
    )
    fakebin.prepend_to_path(script.parent, monkeypatch)
    register(adapter)
    try:
        yield adapter
    finally:
        unregister(adapter.id)


def test_an_agent_with_a_list_joins_with_its_adapter_alone(fleet: Fleet, later_agent: Any) -> None:
    pro, flash = (offer.name for offer in later_agent.model_list.offers(()))
    row = next(one for one in one_model.read_rows([later_agent.id]) if one.agent == later_agent.id)
    assert (row.label, row.on, row.model) == (later_agent.label, False, pro)
    assert [label for _, label in row.models] == ["Pro", "Flash"] and row.efforts == ()

    fleet.tick(flash, None, agent=later_agent.id)
    fleet.later()
    agent = fleet.spawn(agent=later_agent.id)
    assert flash in " ".join(_command(fleet.tmux))
    assert _state(agent.label) == "started", "and no reply has said so yet"
    fleet.tick(pro, None, agent=later_agent.id)
    assert _state(agent.label) == "due"
    (later_agent.config_dir(Path.home(), {})).mkdir(parents=True, exist_ok=True)
    (later_agent.config_dir(Path.home(), {}) / "no-pro").touch()
    assert _state(agent.label) == "cannot"


def test_an_agent_that_takes_no_part_has_no_row_and_no_look(
    fleet: Fleet, later_agent: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(type(later_agent), "model_list", None)
    assert one_model.read_rows([later_agent.id]) == ()
    fleet.tick("opus", "high")
    agent = fleet.spawn(agent=later_agent.id)
    assert "opus" not in _command(fleet.tmux)
    with store_session() as store:
        rows = [row.id for row, _ in one_model._Looking(store, one_model._now()).rows()]
    assert agent.id not in rows


def test_an_account_of_its_own_is_told_from_the_others(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What one account cannot run says nothing of another's."""
    fleet_suite._two_slots_with_usage(monkeypatch, 10, 20)
    here, there = (fleet.spawn(account=slot, model="opus", effort="high") for slot in ("2", "3"))
    for agent in (here, there):
        fleet.turn(agent.label, OPUS)
    fleet.tick("fable", "high")
    fleet.later()
    assert fleet.work() == 2, "each account's first agent is tried"
    fleet.turn(here.label, SONNET)
    fleet.turn(there.label, "claude-fable-5-2")
    assert fleet.work() == 1
    assert fleet.line() == (
        "1 agent runs Fable 5.2 at high effort. account 2 cannot use Fable: its agent stays on "
        "Opus."
    )
