"""Decision 105 (manager, on #854): a Kimi model is served by two agents, Claude Code through
a Kimi-backed slot (Route A, 0.10.3) and the beta Kimi Code CLI, so a bare ``--model k3.1-pro``
never moves to the beta agent by itself.

The rule (``agent_adapters.kimi_routing``), a test for each branch:

- a launch that names a Kimi model and no agent runs Claude Code on an enabled Kimi-backed
  slot, first;
- Kimi Code CLI only with ``--agent kimi``, a role binding or default of it, or where no
  Kimi-backed slot is enabled and a slot of its own is;
- with neither, a plain refusal naming both ways to add one;
- never on an Anthropic or a Codex account, whichever rung named it.

Every other model, and every launch Route A pins on a Kimi-backed slot, is as it was:
byte-identical with the rule knocked out. And each part of the rule knocked out fails its
test: the knock-outs at the end.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.core import agent_adapters, harness, paths
from aisquare.core import claude_accounts as accounts_core
from aisquare.core.agent_adapters import claude_kimi, get_adapter, kimi_routing, model_owner
from aisquare.core.agent_adapters.claude_code import ClaudeCodeAdapter
from aisquare.core.config import RoleLaunchProfile, load_config, save_config
from aisquare.core.store import store_session
from aisquare.models import ClaudeAccount, ProjectInfo
from aisquare.services import agent_launch, agent_tmp
from aisquare.services import claude_accounts as accounts_service
from aisquare.services import fleet as fleet_service
from aisquare.services.fleet import FleetError
from tests.test_a_model_the_spawn_names_keeps_it_on_its_agent import _claude_first_with_room
from tests.test_codex_account_switch import codex_on_path  # noqa: F401 - fixture, by name
from tests.test_fleet_service import (  # noqa: F401 - fixtures, by name
    FakeTmux,
    claude_on_path,
    project,
    repo,
    tmux,
)
from tests.test_kimi_cli_accounts import _sign_in as _kimi_sign_in
from tests.test_kimi_fleet import _kimi, launched  # noqa: F401 - fixture, by name
from tests.test_one_priority_order_across_agents import (  # noqa: F401 - fixture, by name
    _claude,
    _usage,
    machine,
)

KIMI_MODEL = "k3.1-pro"
CLAUDE = "claude-code"
KIMI_CLI = "kimi"
CODEX = "codex"


def _home(monkeypatch: pytest.MonkeyPatch, *, kimi_backed: str = "enabled") -> dict[str, Any]:
    """The tester's home: work (Anthropic, first in the order, with room), spare, codex-a and
    codex-b. ``kimi_backed`` makes spare a Kimi-backed slot, ``enabled`` (opted in to
    automatic selection, ``accounts enable``), ``held out`` (not opted in) or ``disabled``;
    ``none`` leaves it Anthropic's."""
    home = _claude_first_with_room(monkeypatch)
    if kimi_backed == "none":
        return home
    home["spare"] = _kimi(home["spare"])
    if kimi_backed in ("enabled", "disabled"):
        assert claude_kimi.set_auto(home["spare"], True)
    if kimi_backed == "disabled":
        accounts_service.set_disabled(str(home["spare"].slot), True)
    return home


def _a_kimi_cli_slot(*, opted_in: bool = True, disabled: bool = False) -> ClaudeAccount:
    """A Kimi Code CLI slot of its own, signed in, as ``accounts add --agent kimi`` leaves one:
    out of automatic selection until the owner opts it in (decision 100), which ``accounts
    enable`` does here unless ``opted_in`` is false; ``disabled``, ``accounts disable`` after."""
    account = accounts_core.create_account(KIMI_CLI)
    _kimi_sign_in(account.config_dir)
    ref = accounts_service.ref_for(account)
    if opted_in:
        accounts_service.set_disabled(ref, False)
    if disabled:
        accounts_service.set_disabled(ref, True)
    return account


def _bind(**profile: Any) -> None:
    config = load_config()
    config.team.profiles["coder"] = RoleLaunchProfile(**profile)
    save_config(config)


def _nothing_spawned(tmux: FakeTmux, before: int) -> None:  # noqa: F811
    assert len(tmux.spawned) == before
    with store_session() as store:
        assert store.live_fleet_agents() == []


def _knock_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole rule out: no Kimi rung, no account kept to Kimi, no agent refused."""
    monkeypatch.setattr(agent_adapters, "model_runner", lambda model, **_: None)
    monkeypatch.setattr(kimi_routing, "runs_on", lambda account, model: True)
    monkeypatch.setattr(kimi_routing, "home_runs", lambda agent, model: True)
    monkeypatch.setattr(kimi_routing, "model_refusal", lambda adapter, model: None)


# --- whose model it is --------------------------------------------------------------------


def test_a_kimi_model_is_both_agents_and_neither_owns_it_as_on_route_a() -> None:
    """Both Kimi-capable agents claim a Kimi model, so ``model_owner`` names neither, as it
    named no agent before Kimi Code CLI came (Route A, 0.10.3); Codex claims none. Every
    other model keeps its owner and is no concern of the Kimi rung (``model_runner``)."""
    for model in (KIMI_MODEL, "kimi-code/k3.1-pro", "k3.1-pro[1m]", "kimi-for-coding"):
        assert get_adapter(CLAUDE).claims_model(model), model
        assert get_adapter(KIMI_CLI).claims_model(model), model
        assert not get_adapter(CODEX).claims_model(model), model
        assert model_owner(model) is None, model
    for model, owner in (("opus", CLAUDE), ("claude-opus-5-5", CLAUDE), ("gpt-5.4", CODEX)):
        assert model_owner(model) == owner, model
        assert agent_adapters.model_runner(model, default=KIMI_CLI, accounts=[]) is None
    assert agent_adapters.model_runner(None, default=KIMI_CLI, accounts=[]) is None


# --- 1. Claude Code on an enabled Kimi-backed slot, first ------------------------------------


@pytest.mark.parametrize(
    "named",
    [{"model": KIMI_MODEL}, {"agent_args": ["--model", KIMI_MODEL]}],
    ids=["model", "extra-args"],
)
def test_a_bare_kimi_model_runs_claude_code_on_the_enabled_kimi_slot_not_the_beta_agent(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    named: dict[str, Any],
) -> None:
    """Work, Anthropic's, is first in the order with the most room; spare is Kimi-backed and
    enabled. The spawn runs Claude Code on spare: not the beta agent, not work. The Spawn
    dialog's Account field (``launch_default``) names the account the spawn runs on. A Kimi
    Code CLI slot enabled beside it changes nothing: the Kimi-backed slot comes first."""
    home = _home(monkeypatch)
    picked = fleet_service.role_agent(project, "coder", **named)
    assert (picked.adapter.id, picked.source) == (CLAUDE, "model")
    shown = fleet_service.launch_default(project, "coder", **named).choice
    assert shown.account is not None and shown.account.slot == home["spare"].slot

    receipt = fleet_service.spawn(project, "coder", worktree=False, **named)
    assert (receipt.agent.agent, receipt.agent.account_slot) == (CLAUDE, home["spare"].slot)

    _a_kimi_cli_slot()
    assert fleet_service.role_agent(project, "coder", **named).adapter.id == CLAUDE


# --- 2. the beta agent where it is named -------------------------------------------------------


@pytest.mark.parametrize(
    ("how", "source"),
    [("flag", "flag"), ("role binding", "role"), ("default", "model")],
)
def test_the_beta_agent_runs_a_kimi_model_where_it_is_named(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    how: str,
    source: str,
) -> None:
    """``--agent kimi``, a role binding of it and the default agent being it each run Kimi
    Code CLI, though an enabled Kimi-backed slot would have taken a bare Kimi model."""
    _home(monkeypatch)
    asked: dict[str, Any] = {}
    if how == "flag":
        asked["agent"] = KIMI_CLI
    elif how == "role binding":
        _bind(agent=KIMI_CLI)
    else:
        agent_launch.use(KIMI_CLI)

    picked = fleet_service.role_agent(project, "coder", model=KIMI_MODEL, **asked)

    assert (picked.adapter.id, picked.source) == (KIMI_CLI, source)


# --- 3. the beta agent where only a slot of its own is enabled -----------------------------------


@pytest.mark.parametrize("kimi_backed", ["none", "held out", "disabled"])
def test_the_beta_agent_runs_a_kimi_model_where_only_a_slot_of_its_own_is_enabled(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    kimi_backed: str,
) -> None:
    """No Kimi-backed slot enabled (none, one held out of automatic selection, one disabled)
    and a Kimi Code CLI slot enabled: the beta agent runs it, chosen by the model."""
    _home(monkeypatch, kimi_backed=kimi_backed)
    _a_kimi_cli_slot()

    picked = fleet_service.role_agent(project, "coder", model=KIMI_MODEL)

    assert (picked.adapter.id, picked.source) == (KIMI_CLI, "model")


def test_a_kimi_cli_slot_never_opted_in_takes_no_bare_kimi_model_until_enabled(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ "Enabled" is one thing on rungs 2 and 3: in automatic selection (``auto_selectable``).
    A Kimi Code CLI slot as ``accounts add --agent kimi`` leaves it, held out until the owner
    opts in (decision 100), is not taken by a bare Kimi model: the refusal names it with its
    fix. Once ``accounts enable`` opts it in, Kimi Code CLI runs the model on it."""
    _home(monkeypatch, kimi_backed="none")
    cli = _a_kimi_cli_slot(opted_in=False)
    assert accounts_core.needs_opt_in(cli) and not accounts_core.auto_selectable(cli)
    with pytest.raises(ValueError) as refused:
        fleet_service.role_agent(project, "coder", model=KIMI_MODEL)
    said = str(refused.value)
    assert f"slot {cli.slot} runs Kimi models but is out of automatic selection — " in said
    assert said.endswith(f"accounts enable {cli.slot}, or name it with --account {cli.slot}")

    enabled = CliRunner().invoke(app, ["accounts", "enable", str(cli.slot)])
    assert enabled.exit_code == 0, enabled.output
    picked = fleet_service.role_agent(project, "coder", model=KIMI_MODEL)
    assert (picked.adapter.id, picked.source) == (KIMI_CLI, "model")


def test_knocked_out_the_opt_in_a_kimi_cli_slot_never_opted_in_takes_a_bare_kimi_model(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rung 3 asking only "not disabled", as before: the slot the owner never opted in runs
    the model, against decision 100."""
    _home(monkeypatch, kimi_backed="none")
    _a_kimi_cli_slot(opted_in=False)
    monkeypatch.setattr(kimi_routing, "auto_selectable", lambda account: True)
    picked = fleet_service.role_agent(project, "coder", model=KIMI_MODEL)
    assert (picked.adapter.id, picked.source) == (KIMI_CLI, "model")


# --- 4. neither: a plain refusal, naming the fix ----------------------------------------------


def _refused(project: ProjectInfo, tmux: FakeTmux) -> str:  # noqa: F811
    """The refusal of a bare Kimi model, by ``role_agent`` and by a spawn, which opens no
    window and writes no row."""
    before = len(tmux.spawned)
    with pytest.raises(ValueError) as refused:
        fleet_service.role_agent(project, "coder", model=KIMI_MODEL)
    said = str(refused.value)
    with pytest.raises(FleetError) as spawned:
        fleet_service.spawn(project, "coder", worktree=False, model=KIMI_MODEL)
    assert said in str(spawned.value)
    _nothing_spawned(tmux, before)
    return said


def test_with_no_kimi_account_a_kimi_model_is_refused_naming_both_ways_to_add_one(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Kimi account at all: refused before a window opens, naming both ways to add one
    (and the opt-in a new Kimi-backed slot needs), rather than run the model on work, an
    Anthropic account, or on the beta agent."""
    _home(monkeypatch, kimi_backed="none")
    said = _refused(project, tmux)
    assert said.startswith(
        "'k3.1-pro' is a Kimi model, and no enabled account here runs one: Claude Code runs it "
        "on a Kimi-backed slot, Kimi Code CLI (experimental) on a slot of its own — add one ("
    ), said
    for way in ("accounts add --kimi", "accounts enable <slot>", "accounts add --agent kimi"):
        assert way in said, way


@pytest.mark.parametrize(
    ("kimi_backed", "kimi_cli"),
    [("held out", "none"), ("disabled", "none"), ("none", "disabled"), ("held out", "disabled")],
)
def test_with_its_kimi_accounts_out_of_selection_the_refusal_names_them_and_the_fix(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    kimi_backed: str,
    kimi_cli: str,
) -> None:
    """A Kimi account the owner has, out of automatic selection (never opted in, or
    disabled): the refusal names it and the one command that puts it back
    (``accounts enable <slot>``, which does both), or ``--account``; never "add one", which
    told the owner to add an account they already have (the tester's should-fix 1)."""
    home = _home(monkeypatch, kimi_backed=kimi_backed)
    off = [home["spare"].slot] if kimi_backed != "none" else []
    if kimi_cli == "disabled":
        off.append(_a_kimi_cli_slot(disabled=True).slot)
    said = _refused(project, tmux)
    head = "'k3.1-pro' is a Kimi model, and no enabled account here runs one: "
    if len(off) == 1:
        assert said.startswith(
            f"{head}slot {off[0]} runs Kimi models but is out of automatic selection — "
        ), said
        assert said.endswith(f"accounts enable {off[0]}, or name it with --account {off[0]}")
    else:
        assert said.startswith(
            f"{head}slots {off[0]} and {off[1]} run Kimi models but are out of automatic "
            "selection — "
        ), said
        assert said.endswith(
            f"accounts enable {off[0]} (or another of them), or name one with --account"
        )
    assert "add one" not in said


# --- never on an Anthropic or a Codex account ----------------------------------------------------


@pytest.mark.parametrize("rung", ["flag", "role binding", "project default"])
def test_a_kimi_model_never_runs_on_an_anthropic_account_whichever_rung_names_it(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    rung: str,
) -> None:
    """An Anthropic account a flag, a role binding or a project default names is refused for a
    Kimi model, naming the slot and the model, before a window opens; the chooser itself
    refuses it as ``launch`` and the Spawn dialog ask it."""
    home = _home(monkeypatch)
    work = home["work"]
    flag: str | None = None
    if rung == "flag":
        flag = str(work.slot)
    elif rung == "role binding":
        _bind(account=str(work.slot))
    else:
        accounts_service.set_default(str(work.slot), project=project)
    before = len(tmux.spawned)

    with pytest.raises(FleetError) as refused:
        fleet_service.spawn(project, "coder", worktree=False, model=KIMI_MODEL, account=flag)

    assert (
        f"slot {work.slot} is not a Kimi account, and 'k3.1-pro' is a Kimi model: it runs on a "
        "Kimi-backed Claude Code slot or a Kimi Code CLI one, never on another provider's account"
    ) in str(refused.value)
    _nothing_spawned(tmux, before)
    with pytest.raises(accounts_service.ModelElsewhere):
        accounts_service.choose(flag, role="coder", project=project, model=KIMI_MODEL)


@pytest.mark.parametrize("runs", ["work", "codex-a"])
def test_a_restart_onto_a_kimi_model_is_refused_before_the_agent_is_stopped(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    runs: str,
) -> None:
    """An agent on an Anthropic or a Codex account: it was stopped first, and its replacement
    refused then."""
    on = _home(monkeypatch)[runs]
    tmux.draws_box = tmux.box_at_once = True
    agent = fleet_service.spawn(project, "coder", worktree=False, account=str(on.slot)).agent
    before, typed = len(tmux.spawned), list(tmux.typed)

    with pytest.raises(FleetError) as refused:
        fleet_service.restart(project, agent.label, model=KIMI_MODEL)

    said = str(refused.value)
    assert said.startswith(f"cannot restart {agent.label!r}: slot {on.slot} is not a Kimi "), said
    assert said.endswith(" — nothing was stopped"), said
    assert len(tmux.spawned) == before and tmux.killed == [] and tmux.typed == typed
    with store_session() as store:
        assert [row.id for row in store.live_fleet_agents()] == [agent.id]


@pytest.mark.parametrize("rung", ["flag", "codex account", "project default"])
def test_a_kimi_model_never_runs_on_codex_whichever_rung_names_it(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    rung: str,
) -> None:
    """Codex named by ``--agent``, by a Codex account or by the project's default agent is
    refused for a Kimi model, naming both agents that run one, before a window opens."""
    home = _home(monkeypatch)
    asked: dict[str, Any] = {}
    if rung == "flag":
        asked["agent"] = CODEX
    elif rung == "codex account":
        asked["account"] = str(home["codex-a"].slot)
    else:
        agent_launch.use(CODEX, project=True, cwd=project.root)
    before = len(tmux.spawned)

    with pytest.raises(ValueError) as refused:
        fleet_service.role_agent(project, "coder", model=KIMI_MODEL, **asked)
    said = str(refused.value)
    assert said.startswith(
        "Codex does not run Kimi models ('k3.1-pro'): Claude Code runs one on a Kimi-backed "
        "slot, Kimi Code CLI (experimental) on its own"
    ), said
    with pytest.raises(FleetError) as spawned:
        fleet_service.spawn(project, "coder", worktree=False, model=KIMI_MODEL, **asked)
    assert said in str(spawned.value)
    _nothing_spawned(tmux, before)


def test_the_last_resort_is_no_kimi_account_either(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no account of Claude Code's that runs a Kimi model, the chooser refuses rather
    than leave the launch on this shell's own login, which is no Kimi account; a Kimi-backed
    slot held out of automatic selection is named with its opt-in (``HeldOut``)."""
    _home(monkeypatch, kimi_backed="none")
    with pytest.raises(accounts_service.ModelElsewhere) as refused:
        accounts_service.choose(None, role="coder", project=project, model=KIMI_MODEL)
    assert str(refused.value) == kimi_routing.no_account(KIMI_MODEL)
    assert accounts_service.choose(None, role="coder", project=project).account is not None


def test_a_held_out_kimi_slot_is_named_with_its_opt_in(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _home(monkeypatch, kimi_backed="held out")
    with pytest.raises(accounts_service.HeldOut) as held:
        accounts_service.choose(None, role="coder", project=project, model=KIMI_MODEL)
    assert [a.slot for a in held.value.held] == [home["spare"].slot]


# --- as before: every other model, and Route A's pinned launches --------------------------------


@pytest.mark.parametrize("model", ["opus", "claude-opus-5-5", "gpt-5.4", None])
def test_every_other_model_chooses_its_agent_and_account_as_before(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    model: str | None,
) -> None:
    """The rule touches a Kimi model alone: for any other, the agent and each agent's account
    are what they are with the rule knocked out."""
    _home(monkeypatch)

    def asked() -> tuple[Any, ...]:
        picked = fleet_service.role_agent(project, "coder", model=model)
        accounts = [
            accounts_service.choose(None, role="coder", project=project, agent=agent, model=model)
            for agent in (CLAUDE, CODEX)
        ]
        slots = [(c.account.slot if c.account else None, c.source) for c in accounts]
        return (picked.adapter.id, picked.source, *slots)

    with_rule = asked()
    _knock_out(monkeypatch)
    assert asked() == with_rule


def _launch_own(name: str, value: str) -> str:
    """``value``, but the launch's own temp folder (``agent_tmp.prepare``: ``TEMP`` and
    ``TMP`` on win32, ``TMPDIR`` elsewhere, a fresh folder under the home's ``tmp`` each launch)
    as one mark. Anything else in those variables, the inherited folder a home too long for a
    socket keeps (``agent_tmp.MAX_BYTES``, as under pytest on POSIX), is compared as it is."""
    folder = Path(value)
    own = folder.parent == paths.agent_tmp_root() and agent_tmp.is_key(folder.name)
    return "<the launch's own temp folder>" if name in agent_tmp.VARS and own else value


def test_route_a_launches_on_a_kimi_slot_are_byte_identical_with_the_rule_knocked_out(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``aisquare launch`` on a Kimi-backed slot (a Kimi model, by either spelling, or none) and
    on an Anthropic one (an Anthropic model, or none): the same binary, argv and environment,
    byte for byte, with the rule and without it, but the launch's own fresh id and temp folder.
    Route A's own refusal, an Anthropic model on a Kimi slot, says what it said."""
    kimi = _kimi(_claude("kimi@example.com"))
    anthropic = _claude("anthropic@example.com")
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})
    cases = [
        (kimi, ["--", "--model", KIMI_MODEL]),
        (kimi, ["--", "--model", "kimi-code/k3.1-pro"]),
        (kimi, []),
        (anthropic, ["--", "--model", "opus"]),
        (anthropic, []),
        (kimi, ["--", "--model", "claude-opus-5-5"]),
    ]

    def run() -> list[Any]:
        seen: list[Any] = []
        for account, extra in cases:
            launched.reset_mock()
            result = CliRunner().invoke(
                app, ["launch", "coder", "--account", str(account.slot), *extra]
            )
            if not launched.called:
                seen.append((result.exit_code, result.output))
                continue
            binary, argv, env = launched.call_args.args
            # A fresh id and temp folder every launch, by design (``agent_launch``,
            # ``agent_tmp``): the values that differ, the folder still checked as the launch's own.
            unique = {k: _launch_own(k, v) for k, v in env.items() if k != "AISQUARE_LAUNCH_ID"}
            seen.append((result.exit_code, (binary, argv, unique)))
        return seen

    with_rule = run()
    assert [code for code, _ in with_rule] == [0, 0, 0, 0, 0, 1], with_rule
    _knock_out(monkeypatch)
    assert run() == with_rule


def test_a_launch_by_hand_keeps_a_kimi_model_to_a_kimi_account(
    launched: Mock,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``aisquare launch coder -- --model k3.1-pro`` with an Anthropic slot first in the order
    runs Claude Code on the enabled Kimi slot; refused with the Anthropic slot named."""
    anthropic = _claude("anthropic@example.com")
    kimi = _kimi(_claude("kimi@example.com"))
    assert claude_kimi.set_auto(kimi, True)
    _usage(monkeypatch, {kimi.slot: 10.0, anthropic.slot: 10.0})

    result = CliRunner().invoke(app, ["launch", "coder", "--", "--model", KIMI_MODEL])
    assert result.exit_code == 0, result.output
    assert launched.call_args.args[2]["CLAUDE_CONFIG_DIR"] == str(kimi.config_dir)

    named = CliRunner().invoke(
        app, ["launch", "coder", "--account", str(anthropic.slot), "--", "--model", KIMI_MODEL]
    )
    assert named.exit_code != 0
    assert f"slot {anthropic.slot} is not a Kimi account" in named.output


# --- knock-outs: each part of the rule out, its test fails ---------------------------------------


def test_knocked_out_claude_codes_claim_moves_a_bare_kimi_model_to_the_beta_agent(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Claude Code's claim of a Kimi model out (as #854 had it before decision 105): Kimi Code
    CLI alone claims it, ``model_owner`` names it, and a bare ``--model k3.1-pro`` silently
    moves to the beta agent though an enabled Kimi-backed slot would run it."""
    _home(monkeypatch)
    claims = ClaudeCodeAdapter.claims_model
    monkeypatch.setattr(
        ClaudeCodeAdapter,
        "claims_model",
        lambda self, model: not claude_kimi.is_kimi_model(model) and claims(self, model),
    )

    assert model_owner(KIMI_MODEL) == KIMI_CLI
    assert fleet_service.role_agent(project, "coder", model=KIMI_MODEL).adapter.id == KIMI_CLI


def test_knocked_out_the_account_rule_runs_a_kimi_model_on_an_anthropic_account(
    tmux: FakeTmux,  # noqa: F811
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``runs_on`` out: the bare Kimi model's spawn lands on work, the Anthropic account first
    in the order, and work named by the flag is taken; ``home_runs`` out, the chooser leaves
    it on this shell's login."""
    home = _home(monkeypatch)
    monkeypatch.setattr(kimi_routing, "runs_on", lambda account, model: True)

    receipt = fleet_service.spawn(project, "coder", worktree=False, model=KIMI_MODEL)
    assert receipt.agent.account_slot == home["work"].slot
    flagged = accounts_service.choose(
        str(home["work"].slot), role="coder", project=project, model=KIMI_MODEL
    )
    assert flagged.account is not None and flagged.account.slot == home["work"].slot


def test_knocked_out_the_last_resort_leaves_a_kimi_model_on_this_shells_login(
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _home(monkeypatch, kimi_backed="none")
    monkeypatch.setattr(kimi_routing, "home_runs", lambda agent, model: True)
    left = accounts_service.choose(None, role="coder", project=project, model=KIMI_MODEL)
    assert (left.account, left.source) == (None, None)


def test_knocked_out_the_agent_rule_runs_a_kimi_model_on_codex_or_refuses_nothing(
    claude_on_path: Path,  # noqa: F811
    codex_on_path: Path,  # noqa: F811
    project: ProjectInfo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``model_refusal`` out: Codex named takes a Kimi model. ``model_runner`` out: with no
    enabled Kimi account, the order's agent takes it, refused by no one. Both binaries are
    the test's own: on win32 conftest puts no stand-in ``claude`` on PATH, and an account
    whose agent is not installed is no account's rung's pick."""
    _home(monkeypatch, kimi_backed="none")
    monkeypatch.setattr(kimi_routing, "model_refusal", lambda adapter, model: None)
    assert (
        fleet_service.role_agent(project, "coder", model=KIMI_MODEL, agent=CODEX).adapter.id
        == CODEX
    )
    monkeypatch.setattr(agent_adapters, "model_runner", lambda model, **_: None)
    picked = fleet_service.role_agent(project, "coder", model=KIMI_MODEL)
    assert picked.source == "accounts"


def test_the_kimi_rung_is_asked_only_of_a_model_two_agents_claim() -> None:
    """``harness.model_arg`` reads the model a launch names, and the rung asks of none else."""
    assert harness.model_arg(["--model", KIMI_MODEL]) == KIMI_MODEL
    assert agent_launch._shared_model_agent("opus", KIMI_CLI) is None
    assert agent_launch._shared_model_agent(None, KIMI_CLI) is None
    assert agent_launch._shared_model_agent(KIMI_MODEL, KIMI_CLI) == KIMI_CLI
